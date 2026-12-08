import copy
import os
import re
import tempfile
from pathlib import Path

import numpy as np
import pydicom
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from tqdm import tqdm

from artemis_preprocessing.registration import deformable
from artemis_preprocessing.utils import float_to_ds_string, require_env


ROI_DISPLAY_COLOR_MAP = {
    "bladder": [255, 255, 0],
    "bowel": [0, 178, 47],
    "sigma": [255, 175, 0],
    "rectum": [191, 127, 0],
}

SLICE_PLANE_TOLERANCE_MM = 0.1
CROP_BOUNDARY_TOLERANCE_MM = 1e-6


def _contour_points(contour):
    values = getattr(contour, "ContourData", None)
    if values is None or not values or len(values) % 3:
        raise ValueError("ContourData is missing or is not a sequence of XYZ points")
    try:
        points = np.asarray([float(value) for value in values], dtype=float).reshape(-1, 3)
    except (TypeError, ValueError) as exc:
        raise ValueError("ContourData contains invalid coordinates") from exc
    if not np.all(np.isfinite(points)):
        raise ValueError("ContourData contains non-finite coordinates")
    return points


def _ring_slice_range(rtstruct):
    """Return the helper number, source-frame normal and inclusive extent."""
    helpers = [
        roi for roi in getattr(rtstruct, "StructureSetROISequence", [])
        if str(getattr(roi, "ROIName", "")).casefold().startswith("ptv")
        and str(getattr(roi, "ROIName", "")).casefold().endswith("+2cm_ph")
    ]
    if len(helpers) != 1:
        raise ValueError(f"Expected one PTV +2cm_Ph helper ROI; found {len(helpers)}")
    number = helpers[0].ROINumber
    contours = [
        contour
        for roi_contour in getattr(rtstruct, "ROIContourSequence", [])
        if getattr(roi_contour, "ReferencedROINumber", None) == number
        for contour in getattr(roi_contour, "ContourSequence", [])
    ]
    if not contours:
        raise ValueError("PTV +2cm_Ph helper ROI has no contours")

    first_points = _contour_points(contours[0])
    if len(first_points) < 3:
        raise ValueError("PTV +2cm_Ph helper contour cannot define a slice plane")
    _, singular_values, vh = np.linalg.svd(first_points - first_points.mean(axis=0))
    if len(singular_values) < 2 or singular_values[1] < 1e-6:
        raise ValueError("PTV +2cm_Ph helper contour cannot define a slice plane")
    normal = vh[-1]

    positions = []
    for contour in contours:
        positions.append(_contour_slice_position(_contour_points(contour), normal))
    return number, normal, min(positions), max(positions)


def _contour_slice_position(points, normal):
    projections = points @ normal
    if float(np.ptp(projections)) > SLICE_PLANE_TOLERANCE_MM:
        raise ValueError("Contour does not lie on a single +2cm helper slice plane")
    return float(np.mean(projections))


def transform_contour_points(transform, contour_data, precision: int = 8):
    """
    Given:
      - transform: a SimpleITK transform (with .TransformPoint)
      - contour_data: flat sequence of floats or numeric strings [x1,y1,z1, x2,y2,z2, ...]
    Returns:
      - a list of pydicom.valuerep.DS strings suitable for placing back into ContourData,
        with each coordinate transformed and formatted per DICOM DS VR.
    """
    if len(contour_data) % 3 != 0:
        raise ValueError("contour_data length must be a multiple of 3")

    out_ds = []
    for i in range(0, len(contour_data), 3):
        # build the input point as floats
        x, y, z = (float(contour_data[i]),
                   float(contour_data[i + 1]),
                   float(contour_data[i + 2]))
        # transform
        x_t, y_t, z_t = transform.TransformPoint((x, y, z))
        # convert each to DS
        out_ds.append(float_to_ds_string(x_t, precision))
        out_ds.append(float_to_ds_string(y_t, precision))
        out_ds.append(float_to_ds_string(z_t, precision))

    return out_ds


def _apply_roi_display_color(roi_contour, roi_name):
    roi_name_lower = (roi_name or "").lower()
    color = ROI_DISPLAY_COLOR_MAP.get(roi_name_lower)
    if color is None and roi_name_lower.startswith("ctv"):
        color = [255, 255, 128]
    if color is not None:
        roi_contour.ROIDisplayColor = color


def _rtstruct_references_series(ds, series_uid):
    """Return True if *ds* references *series_uid*."""
    try:
        for fr in ds.ReferencedFrameOfReferenceSequence:
            for st in fr.RTReferencedStudySequence:
                for se in st.RTReferencedSeriesSequence:
                    if getattr(se, "SeriesInstanceUID", None) == series_uid:
                        return True
    except Exception:
        pass
    return False


def find_rtstruct(directory, description_prefix=None, series_uid=None):
    """Locate an RTSTRUCT in *directory* optionally filtered by description prefix
    or referenced SeriesInstanceUID."""

    for file_name in os.listdir(directory):
        rtstruct_path = os.path.join(directory, file_name)
        try:
            ds = pydicom.dcmread(rtstruct_path, stop_before_pixels=True)
        except Exception:
            continue
        if ds.Modality != "RTSTRUCT":
            continue

        if series_uid and not _rtstruct_references_series(ds, series_uid):
            continue

        if description_prefix is None:
            return ds, file_name
        elif hasattr(ds, "SeriesDescription"):
            if ds.SeriesDescription.lower().startswith(description_prefix.lower()):
                return ds, file_name
    return None, None


def read_base_rtstruct(patient_id, rtplan_label, series_uid=None):
    base_dir = Path(os.environ.get("BASEPLAN_DIR")) / patient_id / rtplan_label
    rtstruct, _ = find_rtstruct(str(base_dir), series_uid=series_uid)
    return rtstruct


def read_new_rtstruct(current_directory, series_uid=None):
    """Return RTSTRUCT in *current_directory* matching *series_uid* if provided."""

    if series_uid:
        filename = os.path.join(current_directory, f"RS_{series_uid}.dcm")
        if os.path.exists(filename):
            ds = pydicom.dcmread(filename)
            return ds, os.path.basename(filename)
        rtstruct, rtstruct_filename = find_rtstruct(current_directory, series_uid=series_uid)
        if rtstruct is not None:
            return rtstruct, rtstruct_filename

    # Fallback to keyword-based search
    rtstruct, rtstruct_filename = find_rtstruct(current_directory, "syntheticcthu")
    if rtstruct is not None:
        return rtstruct, rtstruct_filename
    rtstruct, rtstruct_filename = find_rtstruct(current_directory, "synthetic ct")
    if rtstruct is not None:
        return rtstruct, rtstruct_filename
    rtstruct, rtstruct_filename = find_rtstruct(current_directory, "t2_tse_tra")
    return rtstruct, rtstruct_filename


def _prepare_structure_copy(current_directory, patient_id, rtplan_label, rigid_transform,
                            series_uid=None, base_series_uid=None, progress_callback=None,
                            propagate_ptvs=False):
    """Load the inputs and provide an in-memory builder for staged propagation."""

    # Read the base and new RTSTRUCT files referencing the chosen series.
    rtstruct_base = read_base_rtstruct(patient_id, rtplan_label, series_uid=base_series_uid)
    rtstruct_new, rtstruct_new_filename = read_new_rtstruct(current_directory, series_uid)
    if rtstruct_base is None or rtstruct_new is None or not rtstruct_new_filename:
        raise ValueError("Base or daily RTSTRUCT could not be found")
    ring_number, slice_normal, lowest_ring_slice, highest_ring_slice = _ring_slice_range(
        rtstruct_base
    )
    rtstruct_new = copy.deepcopy(rtstruct_new)

    # Extract plan suffix (e.g. "_1a") from the plan label if present
    match = re.search(r"_(\d[a-z])$", rtplan_label.lower())
    plan_suffix = match.group(0) if match else None

    # Keep the registration (daily -> base) for deformable refinement and use
    # its inverse (base -> daily) to move contour points rigidly.
    registration_transform = rigid_transform
    rigid_transform = rigid_transform.GetInverse()

    target_for_uid = None
    try:
        fr_seq = getattr(rtstruct_new, "ReferencedFrameOfReferenceSequence", None)
        if fr_seq and len(fr_seq):
            target_for_uid = getattr(fr_seq[0], "FrameOfReferenceUID", None)
    except Exception:
        target_for_uid = None

    # Determine which ROI numbers contain contour data
    roi_number_has_contour = set()
    if hasattr(rtstruct_base, "ROIContourSequence"):
        for roi_contour in rtstruct_base.ROIContourSequence:
            num = getattr(roi_contour, "ReferencedROINumber", None)
            if num is None:
                continue
            has_data = False
            if hasattr(roi_contour, "ContourSequence"):
                for contour in roi_contour.ContourSequence:
                    data = getattr(contour, "ContourData", [])
                    if data:
                        has_data = True
                        break
            if has_data:
                roi_number_has_contour.add(num)

    # Helper function: determine if an ROI name should be skipped.
    def skip_roi(name, number):
        name_lower = name.lower()

        # Skip if there are no contours associated with this ROI
        if number not in roi_number_has_contour:
            print(f"Skipping ROI {number} ({name}) because it has no contour data")
            return True

        # Check for ROI names ending with pattern like "_1a" and ensure it matches the plan label
        if plan_suffix:
            match_suffix = re.search(r"_(\d[a-z])$", name_lower)
            if match_suffix and match_suffix.group(0) != plan_suffix:
                print(f"Skipping ROI {number} ({name}) because it does not match the plan suffix")
                return True

        # The +2cm_ph helper is needed by the image crop; other _ph ROIs stay excluded.
        if name_lower.startswith("ptv") and name_lower.endswith("+2cm_ph"):
            pass  # allowed
        else:
            if (
                (name_lower.startswith("ptv") and not propagate_ptvs)
                or name_lower.startswith("zzz")
                or name_lower.endswith("_ph")
            ):
                print(f"Skipping ROI {number} ({name})")
                return True

        if name_lower in {"couchsurface", "couchinterior"}:
            print(f"Skipping ROI {number} ({name})")
            return True
        if "ring" in name_lower or "body" in name_lower or "skin" in name_lower:
            print(f"Skipping ROI {number} ({name})")
            return True

        return False

    candidate_numbers = {
        roi.ROINumber
        for roi in rtstruct_base.StructureSetROISequence
        if not skip_roi(getattr(roi, "ROIName", ""), getattr(roi, "ROINumber", None))
    }

    roi_lookup = {
        roi.ROINumber: getattr(roi, "ROIName", "")
        for roi in rtstruct_base.StructureSetROISequence
        if getattr(roi, "ROINumber", None) in candidate_numbers
    }
    copied_ring = {}

    # Organs that are propagated through a deformable registration instead of
    # the rigid transform. The registration runs once, on first use.
    deformable_numbers = set()
    if deformable.deformable_propagation_enabled():
        deformable_numbers = {
            number for number, name in roi_lookup.items() if deformable.is_deformable_roi(name)
        }
        names = [roi_lookup[number].casefold() for number in deformable_numbers]
        if len(set(names)) != len(names):
            raise ValueError("Base RTSTRUCT has duplicate deformably propagated ROI names")
    deformable_state = {}

    def deformable_result():
        if "result" in deformable_state:
            return deformable_state["result"]
        rois = {}
        ring_positions = []
        for roi_contour in rtstruct_base.ROIContourSequence:
            number = getattr(roi_contour, "ReferencedROINumber", None)
            contours = getattr(roi_contour, "ContourSequence", [])
            if number in deformable_numbers:
                points = [
                    _contour_points(contour) for contour in contours
                    if getattr(contour, "ContourData", None)
                ]
                # Organs entirely outside the ring are not copied; leave them
                # out of the registration region as well.
                if any(
                    lowest_ring_slice - SLICE_PLANE_TOLERANCE_MM
                    <= _contour_slice_position(item, slice_normal)
                    <= highest_ring_slice + SLICE_PLANE_TOLERANCE_MM
                    for item in points
                ):
                    rois[roi_lookup[number]] = points
            elif number == ring_number:
                ring_positions.extend(
                    rigid_transform.TransformPoint(tuple(point))
                    for contour in contours for point in _contour_points(contour)
                )
        result = deformable.propagate_rois(
            current_directory=current_directory,
            series_uid=series_uid,
            base_directory=Path(require_env("BASEPLAN_DIR")) / patient_id / rtplan_label,
            base_series_uid=base_series_uid,
            registration_transform=registration_transform,
            rois=rois,
        )
        # Keep deformed organs within the daily extent of the rigidly copied ring.
        ring_projection = np.asarray(ring_positions, dtype=float) @ result.slice_normal
        ring_range = (
            float(ring_projection.min()) - SLICE_PLANE_TOLERANCE_MM,
            float(ring_projection.max()) + SLICE_PLANE_TOLERANCE_MM,
        )
        deformable_state["result"] = (result, ring_range)
        return deformable_state["result"]

    def deformed_contours(roi_name, target_slice_range):
        result, (ring_lower, ring_upper) = deformable_result()
        contours = Sequence()
        for points in result.contours[roi_name]:
            center = points.mean(axis=0)
            if not ring_lower <= float(result.slice_normal @ center) <= ring_upper:
                continue
            if target_slice_range is not None:
                target_normal, lower, upper = target_slice_range
                position = float(np.asarray(target_normal, dtype=float) @ center)
                if not (lower - CROP_BOUNDARY_TOLERANCE_MM <= position
                        <= upper + CROP_BOUNDARY_TOLERANCE_MM):
                    continue
            contour = Dataset()
            contour.ContourGeometricType = "CLOSED_PLANAR"
            contour.NumberOfContourPoints = len(points)
            contour.ContourData = [float_to_ds_string(value) for value in points.ravel()]
            contours.append(contour)
        return contours

    def build_rtstruct(*, ring_only=False, target_slice_range=None):
        # For linear registrations, transforming the centroid gives the same
        # slice position as averaging transformed vertices. Leave contours near
        # a slice boundary to the exact check after DICOM coordinate formatting.
        filter_to_target = (
            target_slice_range is not None
            and getattr(rigid_transform, "IsLinear", lambda: False)()
        )
        if filter_to_target:
            target_normal, lower, upper = target_slice_range
            lower -= CROP_BOUNDARY_TOLERANCE_MM
            upper += CROP_BOUNDARY_TOLERANCE_MM

        approved_numbers = set()
        copied_items = []
        sequence = rtstruct_base.ROIContourSequence
        iterator = sequence
        if not ring_only and progress_callback is None:
            iterator = tqdm(sequence, desc="ROIContourSequence")
        for index, roi_contour in enumerate(iterator, 1):
            number = getattr(roi_contour, "ReferencedROINumber", None)
            if number not in candidate_numbers or (ring_only and number != ring_number):
                continue
            new_item = copied_ring.get(index)
            if new_item is None:
                selected = []
                inside_ring = False
                for contour in getattr(roi_contour, "ContourSequence", []):
                    points = _contour_points(contour)
                    position = _contour_slice_position(points, slice_normal)
                    if not (lowest_ring_slice - SLICE_PLANE_TOLERANCE_MM <= position
                            <= highest_ring_slice + SLICE_PLANE_TOLERANCE_MM):
                        continue
                    inside_ring = True
                    if filter_to_target:
                        center = rigid_transform.TransformPoint(tuple(points.mean(axis=0)))
                        target_position = float(target_normal @ center)
                        if np.isfinite(target_position) and not lower <= target_position <= upper:
                            continue
                    selected.append(contour)
                if not inside_ring:
                    continue

                # Copy the ROI attributes and only the contours that need transformation.
                new_item = Dataset({
                    element.tag: copy.deepcopy(element)
                    for element in roi_contour
                    if element.keyword != "ContourSequence"
                })
                new_item.ContourSequence = Sequence()
                roi_name = roi_lookup[number]
                _apply_roi_display_color(new_item, roi_name)
                if number in deformable_numbers and not ring_only:
                    print(f"Propagating ROI {number} ({roi_name}) deformably")
                    new_item.ContourSequence = deformed_contours(roi_name, target_slice_range)
                    selected = []
                else:
                    print(f"Copying ROI {number} ({roi_name})")
                for contour in selected:
                    new_contour = copy.deepcopy(contour)
                    new_contour.ContourData = transform_contour_points(
                        rigid_transform, contour.ContourData
                    )
                    new_item.ContourSequence.append(new_contour)
                if ring_only:
                    copied_ring[index] = new_item
            approved_numbers.add(number)
            copied_items.append(new_item)
            if not ring_only and progress_callback:
                progress_callback(index, len(sequence))

        copied_rois = Sequence()
        for roi in rtstruct_base.StructureSetROISequence:
            if getattr(roi, "ROINumber", None) not in approved_numbers:
                continue
            new_roi = copy.deepcopy(roi)
            if target_for_uid:
                new_roi.ReferencedFrameOfReferenceUID = target_for_uid
            if getattr(roi, "ROINumber", None) in deformable_numbers:
                new_roi.ROIGenerationAlgorithm = deformable.ROI_GENERATION_ALGORITHM
                new_roi.ROIGenerationDescription = deformable.ROI_GENERATION_DESCRIPTION
            copied_rois.append(new_roi)

        rtstruct_new.StructureSetROISequence = copied_rois
        rtstruct_new.ROIContourSequence = Sequence(copied_items)
        rtstruct_new.RTROIObservationsSequence = Sequence(
            copy.deepcopy(obs)
            for obs in getattr(rtstruct_base, "RTROIObservationsSequence", [])
            if getattr(obs, "ReferencedROINumber", None) in approved_numbers
        )
        return rtstruct_new

    return Path(current_directory) / rtstruct_new_filename, build_rtstruct


def _write_staged_rtstruct(path, rtstruct):
    pydicom.dcmwrite(path, rtstruct, write_like_original=False)
    written = pydicom.dcmread(path)
    if (len(written.StructureSetROISequence) != len(rtstruct.StructureSetROISequence)
            or len(written.ROIContourSequence) != len(rtstruct.ROIContourSequence)
            or len(written.RTROIObservationsSequence) != len(rtstruct.RTROIObservationsSequence)
            or [len(item.ContourSequence) for item in written.ROIContourSequence]
            != [len(item.ContourSequence) for item in rtstruct.ROIContourSequence]):
        raise ValueError("Staged RTSTRUCT did not retain the copied contours")


def _save_structure_copy(output_path, rtstruct):
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
    )
    os.close(descriptor)
    try:
        _write_staged_rtstruct(temporary_name, rtstruct)
        os.replace(temporary_name, output_path)
    finally:
        Path(temporary_name).unlink(missing_ok=True)


def copy_structures(current_directory, patient_id, rtplan_label, rigid_transform,
                    series_uid=None, base_series_uid=None, progress_callback=None,
                    propagate_ptvs=False):
    """Copy structures from the base plan RTSTRUCT to the daily RTSTRUCT."""
    output_path, build_rtstruct = _prepare_structure_copy(
        current_directory, patient_id, rtplan_label, rigid_transform,
        series_uid=series_uid, base_series_uid=base_series_uid,
        progress_callback=progress_callback, propagate_ptvs=propagate_ptvs,
    )
    _save_structure_copy(output_path, build_rtstruct())
    return str(output_path)
