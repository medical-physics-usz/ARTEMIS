"""Deformable propagation of selected organs from the base plan to the daily image.

The accepted rigid registration is refined with an elastix B-spline
registration (run in a separate worker process, see ``elastix_worker``). The
resulting transform maps daily (fixed) points to base-plan (moving) points, so
it can resample base-plan data onto the daily grid without being inverted.

Contours are never moved point by point: deformed vertices would leave the
daily slice planes, and a B-spline transform has no exact inverse. Instead,
each organ is filled into a mask on a grid built from its own contour planes,
turned into a signed distance map, resampled onto every daily slice through
the composed transform, and re-contoured at the zero level on that slice.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import contourpy
import numpy as np
import pydicom
import SimpleITK as sitk
from matplotlib.path import Path as PolygonPath

from artemis_preprocessing.registration import elastix_worker
from artemis_preprocessing.utils import get_datetime

DEFORMABLE_ROI_NAMES = ("Bladder", "Bowel", "Sigma", "Rectum")
DEFORMABLE_ROI_KEYS = frozenset(name.casefold() for name in DEFORMABLE_ROI_NAMES)
ENABLE_ENV_VAR = "DEFORMABLE_ORGAN_PROPAGATION"
ROI_GENERATION_ALGORITHM = "AUTOMATIC"
ROI_GENERATION_DESCRIPTION = "ARTEMIS elastix B-spline deformable propagation"

# Daily-frame margin around the rigidly mapped organs that is registered.
REGISTRATION_MARGIN_MM = 30.0
REGISTRATION_SPACING_MM = (1.5, 1.5, 1.5)
# In-plane spacing and padding of the organ rasterization grid.
RASTER_SPACING_MM = 1.0
RASTER_MARGIN_MM = 10.0
# Signed distance assigned outside any sampled region.
OUTSIDE_DISTANCE_MM = 1000.0
PLANE_TOLERANCE_MM = 0.1
MIN_LOOP_AREA_MM2 = 1.0
WORKER_TIMEOUT_S = 900

# Weight of the bending-energy penalty relative to mutual information. This
# controls how smooth the B-spline is and must be tuned on retrospective data.
BENDING_ENERGY_WEIGHT = 50.0

ELASTIX_PARAMETERS = {
    "Registration": ["MultiMetricMultiResolutionRegistration"],
    "Metric": ["AdvancedMattesMutualInformation", "TransformBendingEnergyPenalty"],
    "Metric0Weight": [1.0],
    "Metric1Weight": [BENDING_ENERGY_WEIGHT],
    "NumberOfHistogramBins": [32],
    "Transform": ["BSplineTransform"],
    "FinalGridSpacingInPhysicalUnits": [10.0],
    "GridSpacingSchedule": [4, 2, 1],
    "NumberOfResolutions": [3],
    "FixedImagePyramid": ["FixedSmoothingImagePyramid"],
    "MovingImagePyramid": ["MovingSmoothingImagePyramid"],
    "ImagePyramidSchedule": [4, 4, 4, 2, 2, 2, 1, 1, 1],
    "Optimizer": ["AdaptiveStochasticGradientDescent"],
    "AutomaticParameterEstimation": ["true"],
    "MaximumNumberOfIterations": [500],
    "ImageSampler": ["RandomCoordinate"],
    "NumberOfSpatialSamples": [4096],
    "NewSamplesEveryIteration": ["true"],
    "MaximumNumberOfSamplingAttempts": [8],
    "CheckNumberOfSamples": ["true"],
    "ErodeMask": ["false"],
    "Interpolator": ["LinearInterpolator"],
    "ResampleInterpolator": ["FinalLinearInterpolator"],
    "Resampler": ["DefaultResampler"],
    "DefaultPixelValue": [0],
    "WriteResultImage": ["false"],
    "HowToCombineTransforms": ["Compose"],
    "UseDirectionCosines": ["true"],
    "FixedInternalImagePixelType": ["float"],
    "MovingInternalImagePixelType": ["float"],
}


class DeformablePropagationError(RuntimeError):
    """Raised when deformable propagation cannot produce a trustworthy result."""


@dataclass(frozen=True)
class DailySlice:
    """Geometry of one daily image slice, read from its DICOM header."""

    position: np.ndarray  # ImagePositionPatient
    row_direction: np.ndarray  # direction of increasing column index
    column_direction: np.ndarray  # direction of increasing row index
    column_spacing: float  # mm between columns
    row_spacing: float  # mm between rows
    rows: int
    columns: int


@dataclass
class DeformablePropagation:
    """Propagated contours (Nx3 point arrays) per ROI name, on daily slices."""

    contours: dict[str, list[np.ndarray]]
    slice_normal: np.ndarray
    summary: list[str] = field(default_factory=list)


def deformable_propagation_enabled(environ=None) -> bool:
    """Return whether ``DEFORMABLE_ORGAN_PROPAGATION`` switches the feature on."""
    environ = os.environ if environ is None else environ
    value = str(environ.get(ENABLE_ENV_VAR, "")).strip().casefold()
    if value in {"", "0", "false", "no", "off"}:
        return False
    if value in {"1", "true", "yes", "on"}:
        return True
    raise ValueError(f"{ENABLE_ENV_VAR} must be true or false, not {value!r}")


def is_deformable_roi(name: str) -> bool:
    return str(name or "").casefold() in DEFORMABLE_ROI_KEYS


# --------------------------------------------------------------------
# Contours -> signed distance map on the organ's own grid
# --------------------------------------------------------------------
def _plane_axes(points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return in-plane axes ``u``, ``v`` and normal ``n`` (right-handed)."""
    _, singular_values, vh = np.linalg.svd(points - points.mean(axis=0))
    if len(singular_values) < 2 or singular_values[1] < 1e-6:
        raise DeformablePropagationError("A contour cannot define a slice plane")
    normal = vh[-1] / np.linalg.norm(vh[-1])
    if normal[int(np.argmax(np.abs(normal)))] < 0:
        normal = -normal
    reference = np.eye(3)[int(np.argmin(np.abs(normal)))]
    u = reference - (reference @ normal) * normal
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)
    return u, v, normal


def signed_distance_from_contours(contours: list[np.ndarray]) -> sitk.Image:
    """Fill planar contours (XOR per plane) and return a signed distance map.

    Values are negative inside, positive outside, in millimetres. The zero
    level lies halfway between inside and outside voxel centres, so the
    region a contour stack represents is reproduced without shrinking.
    """
    if not contours:
        raise DeformablePropagationError("No contours to rasterize")
    u, v, normal = _plane_axes(contours[0])

    positions = []
    for points in contours:
        projection = points @ normal
        if float(np.ptp(projection)) > PLANE_TOLERANCE_MM:
            raise DeformablePropagationError("Contours do not share parallel planes")
        positions.append(float(projection.mean()))
    planes = np.unique(np.round(positions, 3))
    if len(planes) > 1:
        slice_spacing = float(np.min(np.diff(planes)))
        steps = (planes - planes[0]) / slice_spacing
        if np.max(np.abs(steps - np.round(steps))) * slice_spacing > PLANE_TOLERANCE_MM:
            raise DeformablePropagationError("Contour planes are not evenly spaced")
    else:
        slice_spacing = RASTER_SPACING_MM

    all_points = np.vstack(contours)
    pad_slices = int(np.ceil(RASTER_MARGIN_MM / slice_spacing))
    u0 = float((all_points @ u).min()) - RASTER_MARGIN_MM
    v0 = float((all_points @ v).min()) - RASTER_MARGIN_MM
    w0 = float(planes[0]) - pad_slices * slice_spacing
    size_u = int(np.ceil(((all_points @ u).max() + RASTER_MARGIN_MM - u0) / RASTER_SPACING_MM)) + 1
    size_v = int(np.ceil(((all_points @ v).max() + RASTER_MARGIN_MM - v0) / RASTER_SPACING_MM)) + 1
    size_w = int(round((planes[-1] - planes[0]) / slice_spacing)) + 1 + 2 * pad_slices

    mask = np.zeros((size_w, size_v, size_u), dtype=np.uint8)
    for points, position in zip(contours, positions):
        k = int(round((position - w0) / slice_spacing))
        if abs(w0 + k * slice_spacing - position) > PLANE_TOLERANCE_MM:
            raise DeformablePropagationError("A contour is not on the rasterization grid")
        polygon = np.column_stack(
            [(points @ u - u0) / RASTER_SPACING_MM, (points @ v - v0) / RASTER_SPACING_MM]
        )
        i_min = max(int(np.floor(polygon[:, 0].min())), 0)
        i_max = min(int(np.ceil(polygon[:, 0].max())), size_u - 1)
        j_min = max(int(np.floor(polygon[:, 1].min())), 0)
        j_max = min(int(np.ceil(polygon[:, 1].max())), size_v - 1)
        ii, jj = np.meshgrid(np.arange(i_min, i_max + 1), np.arange(j_min, j_max + 1))
        inside = PolygonPath(polygon).contains_points(
            np.column_stack([ii.ravel(), jj.ravel()])
        ).reshape(ii.shape)
        mask[k, j_min:j_max + 1, i_min:i_max + 1] ^= inside.astype(np.uint8)
    if not mask.any():
        raise DeformablePropagationError("Contours enclose no voxels")

    mask_image = sitk.GetImageFromArray(mask)
    mask_image.SetSpacing((RASTER_SPACING_MM, RASTER_SPACING_MM, slice_spacing))
    mask_image.SetOrigin(tuple(u * u0 + v * v0 + normal * w0))
    mask_image.SetDirection(tuple(np.column_stack([u, v, normal]).ravel()))

    # Distance to the nearest object voxel (outside) minus the distance to the
    # nearest background voxel (inside).
    to_object = sitk.SignedMaurerDistanceMap(
        mask_image, insideIsPositive=False, squaredDistance=False, useImageSpacing=True
    )
    to_background = sitk.SignedMaurerDistanceMap(
        1 - mask_image, insideIsPositive=False, squaredDistance=False, useImageSpacing=True
    )
    distance = sitk.Clamp(to_object, lowerBound=0.0) - sitk.Clamp(to_background, lowerBound=0.0)
    return sitk.Cast(distance, sitk.sitkFloat32)


# --------------------------------------------------------------------
# Signed distance map -> contours on daily slices
# --------------------------------------------------------------------
def read_daily_slices(directory, series_uid) -> list[DailySlice]:
    """Return the image slices of *series_uid*, sorted along the slice normal."""
    slices = []
    for path in Path(directory).iterdir():
        if not path.is_file():
            continue
        try:
            ds = pydicom.dcmread(str(path), stop_before_pixels=True)
        except Exception:
            continue
        if str(getattr(ds, "SeriesInstanceUID", "")) != str(series_uid):
            continue
        if getattr(ds, "Modality", "") in {"RTSTRUCT", "REG", "RTPLAN", "RTDOSE"}:
            continue
        orientation = np.asarray([float(x) for x in ds.ImageOrientationPatient], dtype=float)
        spacing = [float(x) for x in ds.PixelSpacing]
        slices.append(DailySlice(
            position=np.asarray([float(x) for x in ds.ImagePositionPatient], dtype=float),
            row_direction=orientation[:3],
            column_direction=orientation[3:],
            row_spacing=spacing[0],
            column_spacing=spacing[1],
            rows=int(ds.Rows),
            columns=int(ds.Columns),
        ))
    if not slices:
        raise DeformablePropagationError(f"No image slices found for series {series_uid}")
    first = slices[0]
    for item in slices:
        if (not np.allclose(item.row_direction, first.row_direction, atol=1e-4)
                or not np.allclose(item.column_direction, first.column_direction, atol=1e-4)):
            raise DeformablePropagationError("Daily slices do not share one orientation")
    normal = np.cross(first.row_direction, first.column_direction)
    normal /= np.linalg.norm(normal)
    return sorted(slices, key=lambda item: float(item.position @ normal))


def _slice_normal(item: DailySlice) -> np.ndarray:
    normal = np.cross(item.row_direction, item.column_direction)
    return normal / np.linalg.norm(normal)


def _loop_area(loop: np.ndarray) -> float:
    x, y = loop[:, 0], loop[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def warp_signed_distance_to_slices(
    distance: sitk.Image,
    transform: sitk.Transform,
    daily_slices: list[DailySlice],
    box: tuple[np.ndarray, np.ndarray] | None = None,
) -> tuple[list[np.ndarray], float]:
    """Resample *distance* onto each daily slice and contour it at zero.

    *transform* maps daily points to the points where *distance* is sampled.
    *box* (min, max corner in daily coordinates) limits the sampled region.
    Returns the contour loops (Nx3, on the slice planes) and the enclosed
    volume in cm^3.
    """
    loops: list[np.ndarray] = []
    voxel_count_mm2 = []
    normal = _slice_normal(daily_slices[0])
    positions = [float(item.position @ normal) for item in daily_slices]
    thickness = float(np.median(np.diff(positions))) if len(positions) > 1 else 1.0

    corners = None
    if box is not None:
        low, high = box
        corners = np.array([[x, y, z] for x in (low[0], high[0])
                            for y in (low[1], high[1]) for z in (low[2], high[2])])

    for item in daily_slices:
        i0, i1, j0, j1 = 0, item.columns - 1, 0, item.rows - 1
        if corners is not None:
            along_normal = (corners - item.position) @ normal
            if along_normal.min() > PLANE_TOLERANCE_MM or along_normal.max() < -PLANE_TOLERANCE_MM:
                continue
            i_coords = (corners - item.position) @ item.row_direction / item.column_spacing
            j_coords = (corners - item.position) @ item.column_direction / item.row_spacing
            i0 = max(i0, int(np.floor(i_coords.min())))
            i1 = min(i1, int(np.ceil(i_coords.max())))
            j0 = max(j0, int(np.floor(j_coords.min())))
            j1 = min(j1, int(np.ceil(j_coords.max())))
            if i0 > i1 or j0 > j1:
                continue

        origin = (item.position + i0 * item.column_spacing * item.row_direction
                  + j0 * item.row_spacing * item.column_direction)
        reference = sitk.Image([i1 - i0 + 1, j1 - j0 + 1, 1], sitk.sitkFloat32)
        reference.SetOrigin(tuple(origin))
        reference.SetSpacing((item.column_spacing, item.row_spacing, 1.0))
        reference.SetDirection(tuple(np.column_stack(
            [item.row_direction, item.column_direction, normal]
        ).ravel()))
        resampled = sitk.Resample(
            distance, reference, transform, sitk.sitkLinear,
            OUTSIDE_DISTANCE_MM, sitk.sitkFloat32,
        )
        values = sitk.GetArrayFromImage(resampled)[0]
        if not np.all(np.isfinite(values)):
            raise DeformablePropagationError("Resampled distance map is not finite")
        inside = int(np.count_nonzero(values < 0))
        if not inside:
            continue
        voxel_count_mm2.append(inside * item.column_spacing * item.row_spacing)

        padded = np.pad(values, 1, constant_values=OUTSIDE_DISTANCE_MM)
        generator = contourpy.contour_generator(
            z=padded, line_type=contourpy.LineType.Separate
        )
        for line in generator.lines(0.0):
            if len(line) < 4 or not np.allclose(line[0], line[-1]):
                continue
            line = line[:-1]
            columns = line[:, 0] - 1
            rows = line[:, 1] - 1
            if _loop_area(np.column_stack([columns * item.column_spacing,
                                           rows * item.row_spacing])) < MIN_LOOP_AREA_MM2:
                continue
            points = (origin[None, :]
                      + np.outer(columns * item.column_spacing, item.row_direction)
                      + np.outer(rows * item.row_spacing, item.column_direction))
            loops.append(points)

    volume_cm3 = sum(voxel_count_mm2) * thickness / 1000.0
    return loops, volume_cm3


# --------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------
def _crop_to_box(image: sitk.Image, box) -> sitk.Image:
    low, high = box
    corners = [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1])
               for z in (low[2], high[2])]
    indices = np.array([image.TransformPhysicalPointToContinuousIndex(c) for c in corners])
    start = np.maximum(np.floor(indices.min(axis=0)).astype(int), 0)
    stop = np.minimum(np.ceil(indices.max(axis=0)).astype(int), np.array(image.GetSize()) - 1)
    if np.any(stop <= start):
        raise DeformablePropagationError("The organs lie outside the daily image")
    return sitk.RegionOfInterest(image, [int(x) for x in stop - start + 1],
                                 [int(x) for x in start])


def _worker_command(job_dir: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, elastix_worker.ELASTIX_WORKER_FLAG, str(job_dir)]
    return [sys.executable, "-m", "artemis_preprocessing",
            elastix_worker.ELASTIX_WORKER_FLAG, str(job_dir)]


def _tail(path: Path, lines: int = 15) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def run_elastix(fixed: sitk.Image, moving: sitk.Image, fixed_mask: sitk.Image,
                parameters: dict | None = None) -> sitk.Image:
    """Run elastix in a worker process; return the displacement field image."""
    job_dir = Path(tempfile.mkdtemp(prefix="artemis_elastix_"))
    try:
        sitk.WriteImage(sitk.Cast(fixed, sitk.sitkFloat32), str(job_dir / elastix_worker.FIXED_IMAGE_NAME))
        sitk.WriteImage(sitk.Cast(moving, sitk.sitkFloat32), str(job_dir / elastix_worker.MOVING_IMAGE_NAME))
        sitk.WriteImage(sitk.Cast(fixed_mask, sitk.sitkUInt8), str(job_dir / elastix_worker.FIXED_MASK_NAME))
        (job_dir / elastix_worker.PARAMETERS_NAME).write_text(
            json.dumps(parameters or ELASTIX_PARAMETERS), encoding="utf-8"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                _worker_command(job_dir), capture_output=True, text=True,
                timeout=WORKER_TIMEOUT_S, creationflags=creationflags, cwd=job_dir,
            )
        except subprocess.TimeoutExpired as exc:
            raise DeformablePropagationError(
                f"elastix did not finish within {WORKER_TIMEOUT_S} s"
            ) from exc
        output = job_dir / elastix_worker.DISPLACEMENT_NAME
        if completed.returncode != 0 or not output.exists():
            details = "\n".join(filter(None, [
                completed.stderr.strip()[-2000:],
                _tail(job_dir / elastix_worker.LOG_NAME),
            ]))
            raise DeformablePropagationError(
                f"elastix failed (exit code {completed.returncode}):\n{details}"
            )
        return sitk.Cast(sitk.ReadImage(str(output)), sitk.sitkVectorFloat64)
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def check_displacement_field(field_image: sitk.Image, mask: sitk.Image | None = None) -> dict:
    """Reject folded or non-finite fields; return QA statistics."""
    vectors = sitk.GetArrayFromImage(field_image)
    if not np.all(np.isfinite(vectors)):
        raise DeformablePropagationError("Displacement field contains non-finite values")
    jacobian = sitk.GetArrayFromImage(sitk.DisplacementFieldJacobianDeterminant(field_image))
    magnitude = np.linalg.norm(vectors, axis=-1)
    region = np.ones(jacobian.shape, dtype=bool)
    if mask is not None:
        region = sitk.GetArrayFromImage(mask).astype(bool)
        if not region.any():
            region = np.ones(jacobian.shape, dtype=bool)
    stats = {
        "jacobian_min": float(jacobian[region].min()),
        "jacobian_max": float(jacobian[region].max()),
        "displacement_max_mm": float(magnitude[region].max()),
        "displacement_mean_mm": float(magnitude[region].mean()),
    }
    if stats["jacobian_min"] <= 0:
        raise DeformablePropagationError(
            "Deformable registration folds tissue "
            f"(minimum Jacobian determinant {stats['jacobian_min']:.3f})"
        )
    return stats


def register_deformable(fixed_image: sitk.Image, fixed_modality: str,
                        moving_image: sitk.Image, moving_modality: str,
                        rigid_transform: sitk.Transform, box) -> tuple[sitk.Transform, dict]:
    """Refine *rigid_transform* (fixed -> moving) with a B-spline in *box*.

    Returns the composed transform ``x -> rigid(x + u(x))`` and QA statistics.
    """
    from artemis_preprocessing.registration.core import (
        make_body_mask,
        resample_to_isotropic,
        winsorize_and_rescale,
    )

    fixed = sitk.Cast(sitk.DICOMOrient(fixed_image, "LPS"), sitk.sitkFloat32)
    moving = sitk.Cast(sitk.DICOMOrient(moving_image, "LPS"), sitk.sitkFloat32)
    fixed = resample_to_isotropic(
        _crop_to_box(fixed, box), fixed_modality, new_spacing=REGISTRATION_SPACING_MM
    )
    moving = sitk.Resample(
        moving, fixed, rigid_transform, sitk.sitkLinear,
        -1024.0 if moving_modality == "CT" else 0.0, sitk.sitkFloat32,
    )
    fixed_mask = make_body_mask(fixed, fixed_modality)
    moving_mask = make_body_mask(moving, moving_modality)
    fixed = winsorize_and_rescale(fixed, fixed_mask)
    moving = winsorize_and_rescale(moving, moving_mask)

    field_image = run_elastix(fixed, moving, fixed_mask)
    if (field_image.GetSize() != fixed.GetSize()
            or not np.allclose(field_image.GetOrigin(), fixed.GetOrigin(), atol=1e-3)
            or not np.allclose(field_image.GetSpacing(), fixed.GetSpacing(), atol=1e-6)):
        raise DeformablePropagationError("elastix returned a field on an unexpected grid")
    stats = check_displacement_field(field_image, fixed_mask)
    return compose_transforms(rigid_transform, field_image), stats


def compose_transforms(rigid_transform: sitk.Transform, field_image: sitk.Image) -> sitk.Transform:
    """Return ``x -> rigid(x + u(x))`` for the displacement field ``u``."""
    displacement = sitk.DisplacementFieldTransform(
        sitk.Cast(field_image, sitk.sitkVectorFloat64)
    )
    # SimpleITK applies the last transform of a composite first.
    return sitk.CompositeTransform([rigid_transform, displacement])


# --------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------
def _series_modality(directory, series_uid) -> str:
    for path in Path(directory).iterdir():
        try:
            ds = pydicom.dcmread(str(path), stop_before_pixels=True)
        except Exception:
            continue
        if str(getattr(ds, "SeriesInstanceUID", "")) == str(series_uid):
            return str(getattr(ds, "Modality", "")).upper()
    raise DeformablePropagationError(f"Series {series_uid} not found in {directory}")


def _daily_box(base_points: np.ndarray, base_to_daily) -> tuple[np.ndarray, np.ndarray]:
    low, high = base_points.min(axis=0), base_points.max(axis=0)
    corners = np.array([base_to_daily.TransformPoint((float(x), float(y), float(z)))
                        for x in (low[0], high[0]) for y in (low[1], high[1])
                        for z in (low[2], high[2])])
    return (corners.min(axis=0) - REGISTRATION_MARGIN_MM,
            corners.max(axis=0) + REGISTRATION_MARGIN_MM)


def propagate_rois(*, current_directory, series_uid, base_directory, base_series_uid,
                   registration_transform, rois: dict[str, list[np.ndarray]]
                   ) -> DeformablePropagation:
    """Deformably propagate base-plan *rois* (name -> contour points) to the daily series.

    *registration_transform* is the accepted rigid registration, mapping daily
    points to base-plan points.
    """
    from artemis_preprocessing.registration.core import read_dicom_series

    if not series_uid or not base_series_uid:
        raise DeformablePropagationError(
            "Deformable propagation needs both the daily and the base-plan series UID"
        )
    start = time.time()
    print(f"{get_datetime()} Deformable propagation of {', '.join(rois)}")

    daily_slices = read_daily_slices(current_directory, series_uid)
    fixed_image, _, _ = read_dicom_series(
        str(current_directory), series_uid=series_uid, preserve_source=True
    )
    moving_image, _, _ = read_dicom_series(
        str(base_directory), series_uid=base_series_uid, preserve_source=True
    )
    fixed_modality = _series_modality(current_directory, series_uid)
    moving_modality = _series_modality(base_directory, base_series_uid)

    base_points = np.vstack([points for contours in rois.values() for points in contours])
    box = _daily_box(base_points, registration_transform.GetInverse())
    transform, stats = register_deformable(
        fixed_image, fixed_modality, moving_image, moving_modality,
        registration_transform, box,
    )
    summary = [
        "Deformable registration: "
        f"Jacobian {stats['jacobian_min']:.2f}-{stats['jacobian_max']:.2f}, "
        f"displacement mean {stats['displacement_mean_mm']:.1f} mm, "
        f"max {stats['displacement_max_mm']:.1f} mm"
    ]

    contours = {}
    for name, base_contours in rois.items():
        distance = signed_distance_from_contours(base_contours)
        base_volume = float(np.count_nonzero(sitk.GetArrayViewFromImage(distance) < 0)
                            * np.prod(distance.GetSpacing()) / 1000.0)
        loops, volume = warp_signed_distance_to_slices(distance, transform, daily_slices, box)
        if not loops:
            raise DeformablePropagationError(
                f"Deformable propagation of {name} produced no contours"
            )
        contours[name] = loops
        summary.append(
            f"{name}: {base_volume:.1f} cm3 -> {volume:.1f} cm3 "
            f"({100.0 * volume / base_volume:.0f}%), {len(loops)} contours"
        )

    summary.append(f"Deformable propagation took {time.time() - start:.1f} s")
    for line in summary:
        print(f"{get_datetime()} {line}")
    return DeformablePropagation(
        contours=contours, slice_normal=_slice_normal(daily_slices[0]), summary=summary,
    )
