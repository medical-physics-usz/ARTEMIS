from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path

import numpy as np
import pydicom
import pytest
import SimpleITK as sitk
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.sequence import Sequence
from pydicom.uid import (
    CTImageStorage,
    ExplicitVRLittleEndian,
    JPEGBaseline8Bit,
    MRImageStorage,
    RTStructureSetStorage,
    generate_uid,
)

from artemis_preprocessing.dicom import copy_structures, crop_series
from artemis_preprocessing.dicom.crop_series import crop_registered_series
from artemis_preprocessing.registration import deformable


def _file_dataset(path: Path, sop_class_uid: str, sop_instance_uid: str) -> FileDataset:
    file_meta = FileMetaDataset()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.MediaStorageSOPClassUID = sop_class_uid
    file_meta.MediaStorageSOPInstanceUID = sop_instance_uid
    ds = FileDataset(str(path), {}, file_meta=file_meta, preamble=b"\0" * 128)
    ds.SOPClassUID = sop_class_uid
    ds.SOPInstanceUID = sop_instance_uid
    return ds


def _write_image_series(
    directory: Path,
    *,
    count: int = 10,
    series_uid: str | None = None,
    prefix: str = "MR",
    iop=(1, 0, 0, 0, 1, 0),
    spacing: float = 1.0,
    reverse_instances: bool = False,
    rows: int = 256,
    columns: int = 256,
    pixel_spacing=(1.0, 1.0),
    signed: bool = True,
    modality: str = "MR",
    series_description: str = "sCT_sp_Pel_T2",
) -> tuple[str, list[tuple[Path, str, np.ndarray]]]:
    series_uid = series_uid or generate_uid()
    row = np.asarray(iop[:3], dtype=float)
    column = np.asarray(iop[3:], dtype=float)
    normal = np.cross(row, column)
    records = []
    for index in range(count):
        path = directory / f"{prefix}_{index:03d}.dcm"
        sop_uid = generate_uid()
        sop_class_uid = MRImageStorage if modality == "MR" else CTImageStorage
        ds = _file_dataset(path, sop_class_uid, sop_uid)
        ds.Modality = modality
        ds.SeriesDescription = series_description
        ds.SeriesInstanceUID = series_uid
        ds.StudyInstanceUID = generate_uid()
        ds.FrameOfReferenceUID = generate_uid()
        ds.ImageOrientationPatient = [f"{value:.10g}" for value in iop]
        position = (
            normal * spacing * index
            - row * pixel_spacing[1] * columns / 2
            - column * pixel_spacing[0] * rows / 2
        )
        ds.ImagePositionPatient = [f"{value:.10g}" for value in position]
        ds.PixelSpacing = [f"{value:.10g}" for value in pixel_spacing]
        ds.Rows = rows
        ds.Columns = columns
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated = 16
        ds.BitsStored = 16
        ds.HighBit = 15
        ds.PixelRepresentation = int(signed)
        dtype = np.int16 if signed else np.uint16
        pixels = np.arange(rows * columns, dtype=dtype).reshape(rows, columns)
        pixels = pixels + index
        ds.PixelData = pixels.tobytes()
        ds.InstanceNumber = count - index if reverse_instances else index + 1
        pydicom.dcmwrite(path, ds, enforce_file_format=True)
        records.append((path, sop_uid, position))
    return series_uid, records


def _contour(
    position: float,
    *,
    normal=(0, 0, 1),
    row=(1, 0, 0),
    column=(0, 1, 0),
    offset=(0, 0, 0),
) -> Dataset:
    normal = np.asarray(normal, dtype=float)
    row = np.asarray(row, dtype=float)
    column = np.asarray(column, dtype=float)
    center = normal * position + np.asarray(offset, dtype=float)
    points = [
        center - row - column,
        center + row - column,
        center + row + column,
        center - row + column,
    ]
    item = Dataset()
    item.ContourGeometricType = "CLOSED_PLANAR"
    item.NumberOfContourPoints = len(points)
    item.ContourData = [f"{value:.10g}" for point in points for value in point]
    return item


def _write_rtstruct(
    path: Path,
    *,
    series_uid: str,
    image_records,
    rois: list[tuple[str, list[Dataset]]],
) -> Path:
    ds = _file_dataset(path, RTStructureSetStorage, generate_uid())
    ds.Modality = "RTSTRUCT"
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyInstanceUID = generate_uid()
    ds.StructureSetLabel = "TEST"

    frame = Dataset()
    frame.FrameOfReferenceUID = generate_uid()
    study = Dataset()
    referenced_series = Dataset()
    referenced_series.SeriesInstanceUID = series_uid
    referenced_series.ContourImageSequence = Sequence()
    for image_path, sop_uid, _ in image_records:
        ref = Dataset()
        image_header = pydicom.dcmread(image_path, stop_before_pixels=True)
        ref.ReferencedSOPClassUID = image_header.SOPClassUID
        ref.ReferencedSOPInstanceUID = sop_uid
        referenced_series.ContourImageSequence.append(ref)
    study.RTReferencedSeriesSequence = Sequence([referenced_series])
    frame.RTReferencedStudySequence = Sequence([study])
    ds.ReferencedFrameOfReferenceSequence = Sequence([frame])

    ds.StructureSetROISequence = Sequence()
    ds.ROIContourSequence = Sequence()
    ds.RTROIObservationsSequence = Sequence()
    for number, (name, contours) in enumerate(rois, 1):
        roi = Dataset()
        roi.ROINumber = number
        roi.ROIName = name
        roi.ReferencedFrameOfReferenceUID = frame.FrameOfReferenceUID
        ds.StructureSetROISequence.append(roi)

        roi_contour = Dataset()
        roi_contour.ReferencedROINumber = number
        roi_contour.ContourSequence = Sequence(contours)
        ds.ROIContourSequence.append(roi_contour)

        observation = Dataset()
        observation.ObservationNumber = number
        observation.ReferencedROINumber = number
        observation.RTROIInterpretedType = "ORGAN"
        ds.RTROIObservationsSequence.append(observation)

    pydicom.dcmwrite(path, ds, enforce_file_format=True)
    return path


def _write_reg(path: Path, *, series_uid: str, image_records) -> Path:
    ds = _file_dataset(path, "1.2.840.10008.5.1.4.1.1.66.1", generate_uid())
    ds.Modality = "REG"
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyInstanceUID = generate_uid()

    referenced_series = Dataset()
    referenced_series.SeriesInstanceUID = series_uid
    referenced_series.ReferencedInstanceSequence = Sequence()
    for image_path, sop_uid, _ in image_records:
        reference = Dataset()
        image_header = pydicom.dcmread(image_path, stop_before_pixels=True)
        reference.ReferencedSOPClassUID = image_header.SOPClassUID
        reference.ReferencedSOPInstanceUID = sop_uid
        referenced_series.ReferencedInstanceSequence.append(reference)
    ds.ReferencedSeriesSequence = Sequence([referenced_series])

    registration = Dataset()
    registration.ReferencedImageSequence = Sequence()
    for image_path, sop_uid, _ in image_records:
        reference = Dataset()
        image_header = pydicom.dcmread(image_path, stop_before_pixels=True)
        reference.ReferencedSOPClassUID = image_header.SOPClassUID
        reference.ReferencedSOPInstanceUID = sop_uid
        registration.ReferencedImageSequence.append(reference)
    ds.RegistrationSequence = Sequence([registration])
    pydicom.dcmwrite(path, ds, enforce_file_format=True)
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(directory: Path) -> dict[str, str]:
    return {
        path.name: _sha256(path)
        for path in directory.glob("*.dcm")
    }


def _series_files(directory: Path, series_uid: str) -> list[Path]:
    result = []
    for path in directory.glob("*.dcm"):
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        if str(getattr(ds, "SeriesInstanceUID", "")) == series_uid:
            result.append(path)
    return result


@pytest.mark.parametrize("reverse_instances", [False, True])
def test_crop_keeps_roi_extent_padding_and_updates_references(
    tmp_path: Path, reverse_instances: bool
):
    series_uid, images = _write_image_series(
        tmp_path,
        reverse_instances=reverse_instances,
        series_description="sCT_sp_Pel_T2 Resampled",
    )
    other_uid, other_images = _write_image_series(
        tmp_path, count=3, prefix="OTHER"
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_test.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            ("PTV_TARGET+2CM_pH", [_contour(3), _contour(6)]),
            ("Organ", [_contour(0), _contour(4), _contour(9)]),
        ],
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    assert result.roi_name == "PTV_TARGET+2CM_pH"
    assert result.retained_count == 8
    assert result.deleted_count == 2
    assert (result.original_rows, result.original_columns) == (256, 256)
    assert (result.cropped_rows, result.cropped_columns) == (64, 64)
    assert result.source_series_uid == series_uid
    assert result.derived_series_uid
    assert result.derived_series_uid != series_uid
    assert len(_series_files(tmp_path, series_uid)) == 0
    assert len(_series_files(tmp_path, result.derived_series_uid)) == 8
    assert len(_series_files(tmp_path, other_uid)) == len(other_images) == 3

    updated = pydicom.dcmread(rtstruct_path)
    ref_series = (
        updated.ReferencedFrameOfReferenceSequence[0]
        .RTReferencedStudySequence[0]
        .RTReferencedSeriesSequence[0]
    )
    retained_uids = {
        str(item.ReferencedSOPInstanceUID)
        for item in ref_series.ContourImageSequence
    }
    original_retained_uids = {images[index][1] for index in range(1, 9)}
    assert retained_uids.isdisjoint(original_retained_uids)
    assert len(retained_uids) == 8
    assert str(ref_series.SeriesInstanceUID) == result.derived_series_uid

    retained_image = pydicom.dcmread(images[4][0])
    original_pixels = (
        np.arange(256 * 256, dtype=np.int16).reshape(256, 256) + 4
    )
    assert retained_image.pixel_array.shape == (64, 64)
    np.testing.assert_array_equal(
        retained_image.pixel_array,
        original_pixels[96:-96, 96:-96],
    )
    np.testing.assert_allclose(
        [float(value) for value in retained_image.ImagePositionPatient],
        [-32.0, -32.0, 4.0],
    )
    assert str(retained_image.SOPInstanceUID) != images[4][1]
    assert (
        str(retained_image.file_meta.MediaStorageSOPInstanceUID)
        == str(retained_image.SOPInstanceUID)
    )
    assert str(retained_image.SeriesInstanceUID) == result.derived_series_uid
    assert retained_image.ImageType[0] == "DERIVED"

    organ_contours = updated.ROIContourSequence[1].ContourSequence
    assert len(organ_contours) == 1
    for roi_contour in updated.ROIContourSequence:
        for contour in roi_contour.ContourSequence:
            assert len(contour.ContourImageSequence) == 1
            assert (
                str(contour.ContourImageSequence[0].ReferencedSOPInstanceUID)
                in retained_uids
            )


@pytest.mark.parametrize(
    ("modality", "series_description"),
    [
        ("CT", "sCT_sp_Pel_T2"),
        ("MR", "t2_tse_tra"),
        ("MR", "SCT_sp_Pel_T2"),
        ("MR", ""),
    ],
)
def test_crop_skips_ineligible_series_without_mutation(
    tmp_path: Path,
    modality: str,
    series_description: str,
):
    series_uid, images = _write_image_series(
        tmp_path,
        modality=modality,
        series_description=series_description,
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_ineligible.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(6)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "ineligible_series_for_crop"
    assert "sCT_sp_Pel_T2" in result.warning
    assert result.source_series_uid == series_uid
    assert _snapshot(tmp_path) == before


def test_ineligible_series_skips_before_crop_geometry_validation(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path,
        modality="CT",
        series_description="sCT_sp_Pel_T2",
    )
    invalid_slice = pydicom.dcmread(images[-1][0])
    invalid_slice.PixelSpacing = ["0", "0"]
    pydicom.dcmwrite(images[-1][0], invalid_slice, enforce_file_format=True)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_ineligible_geometry.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(6)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "ineligible_series_for_crop"
    assert _snapshot(tmp_path) == before


def test_uncroppable_mr_still_checks_longitudinal_coverage(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path,
        series_description="t2_tse_tra",
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_uncropped_short_coverage.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(-2), _contour(6)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_longitudinal_coverage"
    assert result.caudal_missing_mm == pytest.approx(1.5)
    assert result.cranial_missing_mm == pytest.approx(0.0)
    assert result.caudal_available_mm == pytest.approx(0.0)
    assert result.cranial_available_mm == pytest.approx(3.5)
    assert _snapshot(tmp_path) == before


def test_uncroppable_mr_still_checks_acquired_in_plane_coverage(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path,
        series_description="t2_tse_tra",
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_uncropped_outside_fov.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [
                    _contour(3, offset=(-140, 0, 0)),
                    _contour(6, offset=(-140, 0, 0)),
                ],
            )
        ],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_in_plane_coverage"
    assert _snapshot(tmp_path) == before


def test_uncroppable_mr_does_not_apply_proposed_crop_margin(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path,
        series_description="t2_tse_tra",
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_uncropped_inside_acquired_fov.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [
                    _contour(3, offset=(-100, 0, 0)),
                    _contour(6, offset=(-100, 0, 0)),
                ],
            )
        ],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "ineligible_series_for_crop"
    assert _snapshot(tmp_path) == before


def test_uncroppable_mr_coverage_check_does_not_require_decodable_pixels(
    tmp_path: Path,
):
    series_uid, images = _write_image_series(
        tmp_path,
        series_description="t2_tse_tra",
    )
    changed = pydicom.dcmread(images[-1][0])
    changed.file_meta.TransferSyntaxUID = JPEGBaseline8Bit
    changed.PixelData = encapsulate([changed.PixelData])
    changed["PixelData"].is_undefined_length = True
    pydicom.dcmwrite(images[-1][0], changed, enforce_file_format=True)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_uncropped_compressed.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(-2), _contour(6)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_longitudinal_coverage"
    assert _snapshot(tmp_path) == before


def test_crop_updates_every_rtstruct_and_reg_reference(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_target.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(6)])],
    )
    other_rtstruct_path = _write_rtstruct(
        tmp_path / "RS_other.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("Organ", [_contour(0), _contour(4)])],
    )
    other_rtstruct = pydicom.dcmread(other_rtstruct_path)
    for contour, image_index in zip(
        other_rtstruct.ROIContourSequence[0].ContourSequence, [0, 4]
    ):
        reference = Dataset()
        reference.ReferencedSOPClassUID = pydicom.dcmread(
            images[image_index][0], stop_before_pixels=True
        ).SOPClassUID
        reference.ReferencedSOPInstanceUID = images[image_index][1]
        contour.ContourImageSequence = Sequence([reference])
    pydicom.dcmwrite(other_rtstruct_path, other_rtstruct, enforce_file_format=True)
    reg_path = _write_reg(
        tmp_path / "REG_test.dcm",
        series_uid=series_uid,
        image_records=images,
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    derived_image_uids = {
        str(pydicom.dcmread(path, stop_before_pixels=True).SOPInstanceUID)
        for path in _series_files(tmp_path, result.derived_series_uid)
    }
    original_image_uids = {record[1] for record in images}
    assert len(derived_image_uids) == 8
    assert derived_image_uids.isdisjoint(original_image_uids)

    for path in [rtstruct_path, other_rtstruct_path]:
        updated_rtstruct = pydicom.dcmread(path)
        referenced_series = (
            updated_rtstruct.ReferencedFrameOfReferenceSequence[0]
            .RTReferencedStudySequence[0]
            .RTReferencedSeriesSequence[0]
        )
        assert str(referenced_series.SeriesInstanceUID) == result.derived_series_uid
        assert {
            str(item.ReferencedSOPInstanceUID)
            for item in referenced_series.ContourImageSequence
        } == derived_image_uids

    updated_other = pydicom.dcmread(other_rtstruct_path)
    remaining_contours = updated_other.ROIContourSequence[0].ContourSequence
    assert len(remaining_contours) == 1
    assert (
        str(remaining_contours[0].ContourImageSequence[0].ReferencedSOPInstanceUID)
        in derived_image_uids
    )

    updated_reg = pydicom.dcmread(reg_path)
    assert (
        str(updated_reg.ReferencedSeriesSequence[0].SeriesInstanceUID)
        == result.derived_series_uid
    )
    for sequence in [
        updated_reg.ReferencedSeriesSequence[0].ReferencedInstanceSequence,
        updated_reg.RegistrationSequence[0].ReferencedImageSequence,
    ]:
        assert {str(item.ReferencedSOPInstanceUID) for item in sequence} == (
            derived_image_uids
        )


def test_crop_rebinds_primary_base_series_contour_references_only(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path)
    _, base_images = _write_image_series(tmp_path, prefix="BASE")
    primary_path = _write_rtstruct(
        tmp_path / "RS_primary.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(6)])],
    )
    secondary_path = _write_rtstruct(
        tmp_path / "RS_secondary.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("Organ", [_contour(4)])],
    )

    for path, image_indices in [(primary_path, [3, 6]), (secondary_path, [4])]:
        rtstruct = pydicom.dcmread(path)
        for contour, image_index in zip(
            rtstruct.ROIContourSequence[0].ContourSequence, image_indices
        ):
            reference = Dataset()
            reference.ReferencedSOPClassUID = pydicom.dcmread(
                base_images[image_index][0], stop_before_pixels=True
            ).SOPClassUID
            reference.ReferencedSOPInstanceUID = base_images[image_index][1]
            contour.ContourImageSequence = Sequence([reference])
        pydicom.dcmwrite(path, rtstruct, enforce_file_format=True)

    result = crop_registered_series(str(tmp_path), series_uid, str(primary_path))

    assert result.status == "cropped"
    expected_primary_references = [
        str(
            pydicom.dcmread(
                images[index][0], stop_before_pixels=True
            ).SOPInstanceUID
        )
        for index in [3, 6]
    ]
    updated_primary = pydicom.dcmread(primary_path)
    assert [
        str(contour.ContourImageSequence[0].ReferencedSOPInstanceUID)
        for contour in updated_primary.ROIContourSequence[0].ContourSequence
    ] == expected_primary_references

    updated_secondary = pydicom.dcmread(secondary_path)
    secondary_reference = (
        updated_secondary.ROIContourSequence[0]
        .ContourSequence[0]
        .ContourImageSequence[0]
        .ReferencedSOPInstanceUID
    )
    assert str(secondary_reference) == base_images[4][1]


def test_crop_uses_oblique_slice_geometry(tmp_path: Path):
    angle = math.radians(30)
    iop = (1, 0, 0, 0, math.cos(angle), math.sin(angle))
    row = np.asarray(iop[:3])
    column = np.asarray(iop[3:])
    normal = np.cross(row, column)
    series_uid, images = _write_image_series(
        tmp_path, count=9, iop=iop, spacing=2.5
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_oblique.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [
                    _contour(2.5 * 3, normal=normal, row=row, column=column),
                    _contour(2.5 * 4, normal=normal, row=row, column=column),
                ],
            )
        ],
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    assert result.retained_count == 6
    assert result.deleted_count == 3
    assert not _series_files(tmp_path, series_uid)
    assert {
        path.name for path in _series_files(tmp_path, result.derived_series_uid)
    } == {
        images[index][0].name for index in range(1, 7)
    }
    cropped_header = pydicom.dcmread(images[3][0], stop_before_pixels=True)
    original_position = images[3][2]
    expected_position = original_position + 96 * row + 96 * column
    np.testing.assert_allclose(
        [float(value) for value in cropped_header.ImagePositionPatient],
        expected_position,
        atol=1e-7,
    )


@pytest.mark.parametrize(
    "rois, expected_count",
    [
        ([("Other", [_contour(3)])], 0),
        ([("PTV+2cm_Ph", [])], 0),
        (
            [
                ("PTV_A+2cm_Ph", [_contour(3)]),
                ("PTV_B+2cm_Ph", [_contour(5)]),
            ],
            2,
        ),
    ],
)
def test_ambiguous_or_missing_contour_skips_without_changes(
    tmp_path: Path, rois, expected_count: int
):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_skip.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=rois,
    )
    original_hash = _sha256(rtstruct_path)
    original_files = {path for path, _, _ in images}

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert f"found {expected_count}" in result.warning
    assert _sha256(rtstruct_path) == original_hash
    assert set(_series_files(tmp_path, series_uid)) == original_files


def test_padding_clamps_to_series_boundary(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path, count=6)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_boundary.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(0), _contour(1)])],
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    assert result.retained_count == 4
    assert result.deleted_count == 2


@pytest.mark.parametrize(
    "iop, contours, expected_caudal_missing, expected_cranial_missing, "
    "expected_caudal_available, expected_cranial_available",
    [
        ((1, 0, 0, 0, 1, 0), (-2, 6), 1.5, 0.0, 0.0, 3.5),
        ((-1, 0, 0, 0, 1, 0), (-2, 6), 0.0, 1.5, 3.5, 0.0),
        ((1, 0, 0, 0, 1, 0), (3, 12), 0.0, 2.5, 3.5, 0.0),
        ((-1, 0, 0, 0, 1, 0), (3, 12), 2.5, 0.0, 0.0, 3.5),
        ((1, 0, 0, 0, 1, 0), (-2, 12), 1.5, 2.5, 0.0, 0.0),
        ((-1, 0, 0, 0, 1, 0), (-2, 12), 2.5, 1.5, 0.0, 0.0),
    ],
)
def test_longitudinal_shortfall_skips_crop_and_reports_patient_directions(
    tmp_path: Path,
    iop,
    contours,
    expected_caudal_missing: float,
    expected_cranial_missing: float,
    expected_caudal_available: float,
    expected_cranial_available: float,
):
    series_uid, images = _write_image_series(tmp_path, iop=iop)
    normal = np.cross(np.asarray(iop[:3]), np.asarray(iop[3:]))
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_short_coverage.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [
                    _contour(position, normal=normal)
                    for position in contours
                ],
            )
        ],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_longitudinal_coverage"
    assert result.caudal_missing_mm == pytest.approx(expected_caudal_missing)
    assert result.cranial_missing_mm == pytest.approx(expected_cranial_missing)
    assert result.caudal_available_mm == pytest.approx(expected_caudal_available)
    assert result.cranial_available_mm == pytest.approx(expected_cranial_available)
    assert result.source_series_uid == series_uid
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "signed",
    [True, False],
)
def test_in_plane_crop_preserves_pixel_representation(
    tmp_path: Path, signed: bool
):
    series_uid, images = _write_image_series(
        tmp_path,
        count=6,
        rows=512,
        columns=512,
        pixel_spacing=(1.5, 2.0),
        signed=signed,
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_pixels.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(2), _contour(3)])],
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    assert (result.cropped_rows, result.cropped_columns) == (320, 320)
    ds = pydicom.dcmread(images[2][0])
    dtype = np.int16 if signed else np.uint16
    expected = np.arange(512 * 512, dtype=dtype).reshape(512, 512) + 2
    np.testing.assert_array_equal(ds.pixel_array, expected[96:-96, 96:-96])
    assert int(ds.PixelRepresentation) == int(signed)
    np.testing.assert_allclose(
        [float(value) for value in ds.ImagePositionPatient],
        [-320.0, -240.0, 2.0],
    )


def test_target_roi_outside_reduced_fov_skips_crop_without_mutation(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_outside.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [_contour(3, offset=(-100, 0, 0)), _contour(5, offset=(-100, 0, 0))],
            )
        ],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_in_plane_crop_margin"
    assert "reduced in-plane field of view" in result.warning
    assert result.source_series_uid == series_uid
    assert (result.original_rows, result.original_columns) == (256, 256)
    assert (result.cropped_rows, result.cropped_columns) == (None, None)
    assert _snapshot(tmp_path) == before


def test_target_roi_outside_original_in_plane_fov_skips_with_coverage_warning(
    tmp_path: Path,
):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_outside_original.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            (
                "PTV+2cm_Ph",
                [_contour(3, offset=(-140, 0, 0)), _contour(5, offset=(-140, 0, 0))],
            )
        ],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "skipped"
    assert result.warning_code == "insufficient_in_plane_coverage"
    assert "acquired in-plane field of view" in result.warning
    assert _snapshot(tmp_path) == before


def test_non_target_contour_outside_reduced_fov_is_allowed(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_other_outside.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[
            ("PTV+2cm_Ph", [_contour(3), _contour(5)]),
            ("Organ", [_contour(4, offset=(-100, 0, 0))]),
        ],
    )

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "cropped"
    updated = pydicom.dcmread(rtstruct_path)
    outside_points = np.asarray(
        updated.ROIContourSequence[1].ContourSequence[0].ContourData,
        dtype=float,
    ).reshape((-1, 3))
    assert np.min(outside_points[:, 0]) < -90


def test_dimensions_must_exceed_twice_crop_amount(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path, count=4, rows=192, columns=256
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_small.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(1), _contour(2)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    assert "must both exceed" in result.error
    assert _snapshot(tmp_path) == before


def test_invalid_crop_dimensions_fail_before_coverage_warning(tmp_path: Path):
    series_uid, images = _write_image_series(
        tmp_path,
        count=4,
        rows=192,
        columns=256,
    )
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_small_short_coverage.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(-2), _contour(2)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    assert "must both exceed" in result.error
    assert _snapshot(tmp_path) == before


def test_inconsistent_in_plane_geometry_fails_without_mutation(tmp_path: Path):
    series_uid, images = _write_image_series(tmp_path, count=4)
    changed = pydicom.dcmread(images[-1][0])
    changed.PixelSpacing = ["1.1", "1.0"]
    pydicom.dcmwrite(images[-1][0], changed, enforce_file_format=True)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_inconsistent.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(1), _contour(2)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    assert "pixel spacing" in result.error
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("unsupported_kind", ["compressed", "multiframe", "color"])
def test_unsupported_pixel_encoding_fails_without_mutation(
    tmp_path: Path, unsupported_kind: str
):
    series_uid, images = _write_image_series(tmp_path, count=4)
    changed = pydicom.dcmread(images[-1][0])
    if unsupported_kind == "compressed":
        changed.file_meta.TransferSyntaxUID = JPEGBaseline8Bit
        changed.PixelData = encapsulate([changed.PixelData])
        changed["PixelData"].is_undefined_length = True
    elif unsupported_kind == "multiframe":
        changed.NumberOfFrames = 2
    else:
        changed.SamplesPerPixel = 3
        changed.PhotometricInterpretation = "RGB"
    pydicom.dcmwrite(images[-1][0], changed, enforce_file_format=True)
    rtstruct_path = _write_rtstruct(
        tmp_path / f"RS_{unsupported_kind}.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(1), _contour(2)])],
    )
    before = _snapshot(tmp_path)

    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    expected = {
        "compressed": "Compressed",
        "multiframe": "Multiframe",
        "color": "single-sample",
    }[unsupported_kind]
    assert expected in result.error
    assert _snapshot(tmp_path) == before


def test_rtstruct_write_failure_does_not_delete_images(tmp_path: Path, monkeypatch):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_write_failure.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(5)])],
    )
    original_hash = _sha256(rtstruct_path)

    def fail_write(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(crop_series.pydicom, "dcmwrite", fail_write)
    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    assert "simulated write failure" in result.error
    assert _sha256(rtstruct_path) == original_hash
    assert len(_series_files(tmp_path, series_uid)) == len(images)


def test_replacement_failure_rolls_back_all_files(tmp_path: Path, monkeypatch):
    series_uid, images = _write_image_series(tmp_path)
    rtstruct_path = _write_rtstruct(
        tmp_path / "RS_delete_failure.dcm",
        series_uid=series_uid,
        image_records=images,
        rois=[("PTV+2cm_Ph", [_contour(3), _contour(5)])],
    )
    _write_reg(
        tmp_path / "REG_rollback.dcm",
        series_uid=series_uid,
        image_records=images,
    )
    before = _snapshot(tmp_path)
    real_replace = os.replace
    failed_once = False

    def fail_image_replace(source, destination):
        nonlocal failed_once
        if (
            not failed_once
            and ".crop_staging_" in str(source)
            and Path(destination).name.startswith("MR_")
        ):
            failed_once = True
            raise OSError("simulated replacement failure")
        return real_replace(source, destination)

    monkeypatch.setattr(crop_series.os, "replace", fail_image_replace)
    result = crop_registered_series(str(tmp_path), series_uid, str(rtstruct_path))

    assert result.status == "failed"
    assert "simulated replacement failure" in result.error
    assert _snapshot(tmp_path) == before


def _registered_copy_case(tmp_path: Path, monkeypatch, rois, **image_options):
    base_root = tmp_path / "base"
    base_directory = base_root / "patient" / "plan_1a"
    base_directory.mkdir(parents=True)
    monkeypatch.setenv("BASEPLAN_DIR", str(base_root))
    base_series_uid = generate_uid()
    base_path = _write_rtstruct(
        base_directory / "RS.dcm", series_uid=base_series_uid,
        image_records=[], rois=rois,
    )
    daily_directory = tmp_path / "daily"
    daily_directory.mkdir()
    series_uid, images = _write_image_series(daily_directory, **image_options)
    rtstruct_path = _write_rtstruct(
        daily_directory / "RS.dcm",
        series_uid=series_uid, image_records=images,
        rois=[("DailyPlaceholder", [])],
    )
    reg_path = _write_reg(
        daily_directory / "REG.dcm", series_uid=series_uid, image_records=images
    )
    return rtstruct_path, reg_path, base_path, series_uid, base_series_uid


def _copy_and_crop(rtstruct_path, series_uid, base_series_uid, transform, **options):
    return crop_series.copy_structures_and_crop(
        str(rtstruct_path.parent), "patient", "plan_1a", transform,
        series_uid=series_uid, base_series_uid=base_series_uid,
        progress_callback=lambda *_: None, **options,
    )


def test_copy_and_crop_transforms_ring_then_stages_crop_then_copies_retained_contours(
    tmp_path: Path, monkeypatch
):
    # Rotation sends the third bowel contour beyond the retained daily slices,
    # even though its source plane lies within the ring's source extent.
    rtstruct_path, reg_path, base_path, series_uid, base_series_uid = _registered_copy_case(
        tmp_path, monkeypatch,
        [
            ("Bowel", [
                _contour(5),
                _contour(6, offset=(8.5 * math.sqrt(2) - 6, 0, 0)),
                _contour(6, offset=(7, 0, 0)),
                _contour(9),
            ]),
            ("PTV+2cm_Ph", [_contour(4), _contour(7)]),
            ("PTV_1a", [_contour(5)]),
            ("SacralPlexus", [_contour(6, offset=(7, 0, 0))]),
        ],
        count=16, reverse_instances=True,
    )
    transform = sitk.Euler3DTransform()
    transform.SetRotation(0, math.pi / 4, 0)
    base_hash = _sha256(base_path)
    events = []
    real_transform = copy_structures.transform_contour_points
    real_stage = crop_series._stage_cropped_slices

    def track_transform(transform, data):
        center = np.asarray(data, dtype=float).reshape(-1, 3).mean(axis=0)
        events.append((float(center[0]), float(center[2])))
        return real_transform(transform, data)

    def track_stage(*args, **kwargs):
        events.append("crop")
        return real_stage(*args, **kwargs)

    # Compare the retained contours and slice bindings against full propagation.
    comparison = tmp_path / "full_copy"
    comparison.mkdir()
    for source in rtstruct_path.parent.glob("*.dcm"):
        (comparison / source.name).write_bytes(source.read_bytes())
    full_copy_path = copy_structures.copy_structures(
        str(comparison), "patient", "plan_1a", transform,
        series_uid=series_uid, base_series_uid=base_series_uid,
        progress_callback=lambda *_: None, propagate_ptvs=True,
    )
    full_crop = crop_registered_series(str(comparison), series_uid, full_copy_path)
    assert full_crop.status == "cropped"

    monkeypatch.setattr(copy_structures, "transform_contour_points", track_transform)
    monkeypatch.setattr(crop_series, "_stage_cropped_slices", track_stage)
    result = _copy_and_crop(
        rtstruct_path, series_uid, base_series_uid, transform, propagate_ptvs=True
    )

    assert result.status == "cropped"
    assert result.retained_count == full_crop.retained_count == 9
    assert result.deleted_count == 7
    assert events[:4] == [(0.0, 4.0), (0.0, 7.0), "crop", (0.0, 5.0)]
    assert len(events) == 6
    assert events[4][0] == pytest.approx(8.5 * math.sqrt(2) - 6)
    assert events[4][1] == 6
    assert events[5] == (0.0, 5.0)
    assert _sha256(base_path) == base_hash

    def contour_geometry(directory, path, derived_uid):
        image_positions = {}
        for image_path in _series_files(directory, derived_uid):
            image = pydicom.dcmread(image_path, stop_before_pixels=True)
            assert image.SOPInstanceUID == image.file_meta.MediaStorageSOPInstanceUID
            image_positions[image.SOPInstanceUID] = tuple(image.ImagePositionPatient)
        rtstruct = pydicom.dcmread(path)
        series_ref = (
            rtstruct.ReferencedFrameOfReferenceSequence[0].RTReferencedStudySequence[0]
            .RTReferencedSeriesSequence[0]
        )
        assert series_ref.SeriesInstanceUID == derived_uid
        assert {ref.ReferencedSOPInstanceUID for ref in series_ref.ContourImageSequence} == (
            image_positions.keys()
        )
        return [
            (
                item.ReferencedROINumber,
                [
                    (list(contour.ContourData), image_positions[
                        contour.ContourImageSequence[0].ReferencedSOPInstanceUID
                    ])
                    for contour in item.ContourSequence
                ],
            )
            for item in rtstruct.ROIContourSequence
        ]

    assert contour_geometry(
        rtstruct_path.parent, rtstruct_path, result.derived_series_uid
    ) == contour_geometry(comparison, full_copy_path, full_crop.derived_series_uid)
    output = pydicom.dcmread(rtstruct_path)
    assert [roi.ROIName for roi in output.StructureSetROISequence] == [
        "Bowel", "PTV+2cm_Ph", "PTV_1a", "SacralPlexus"
    ]
    assert len(output.ROIContourSequence[-1].ContourSequence) == 0
    assert pydicom.dcmread(reg_path).ReferencedSeriesSequence[0].SeriesInstanceUID == (
        result.derived_series_uid
    )


@pytest.mark.parametrize(
    ("options", "ring_contours", "warning_code"),
    [
        ({}, [_contour(3, offset=(-100, 0, 0)), _contour(5, offset=(-100, 0, 0))],
         "insufficient_in_plane_crop_margin"),
        ({"series_description": "t2_tse_tra"}, [_contour(-2), _contour(6)],
         "insufficient_longitudinal_coverage"),
    ],
)
def test_copy_and_crop_skip_propagates_to_original_series(
    tmp_path: Path, monkeypatch, options, ring_contours, warning_code
):
    rtstruct_path, reg_path, _, series_uid, base_series_uid = _registered_copy_case(
        tmp_path, monkeypatch,
        [
            ("PTV+2cm_Ph", ring_contours),
            ("Bladder", [_contour(4)]),
            ("PTV_1a", [_contour(4)]),
        ],
        **options,
    )
    before = _snapshot(rtstruct_path.parent)
    result = _copy_and_crop(rtstruct_path, series_uid, base_series_uid, sitk.Euler3DTransform())

    assert result.status == "skipped"
    assert result.warning_code == warning_code
    assert [roi.ROIName for roi in pydicom.dcmread(rtstruct_path).StructureSetROISequence] == [
        "PTV+2cm_Ph", "Bladder"
    ]
    assert _snapshot(rtstruct_path.parent) == {
        **before, rtstruct_path.name: _sha256(rtstruct_path),
    }
    assert pydicom.dcmread(reg_path).ReferencedSeriesSequence[0].SeriesInstanceUID == series_uid


@pytest.mark.parametrize("failure_kind", ["geometry", "copy", "write", "staging", "replacement"])
def test_copy_and_crop_failure_preserves_original_images_and_references(
    tmp_path: Path, monkeypatch, failure_kind: str
):
    options = {"rows": 192} if failure_kind == "geometry" else {}
    rtstruct_path, _, _, series_uid, base_series_uid = _registered_copy_case(
        tmp_path, monkeypatch,
        [("PTV+2cm_Ph", [_contour(3), _contour(5)]), ("Bladder", [_contour(4)])],
        **options,
    )
    directory = rtstruct_path.parent
    before = _snapshot(directory)

    if failure_kind == "copy":
        real_transform = copy_structures.transform_contour_points

        def fail_copy(transform, data):
            if float(data[2]) == 4:
                assert list(directory.glob(".crop_staging_*/image_*.tmp"))
                assert _snapshot(directory) == before
                raise OSError("simulated propagation failure")
            return real_transform(transform, data)

        monkeypatch.setattr(copy_structures, "transform_contour_points", fail_copy)
    elif failure_kind == "write":
        real_dcmwrite = crop_series.pydicom.dcmwrite

        def fail_staged_write(path, dataset, *args, **kwargs):
            if dataset.Modality == "RTSTRUCT":
                raise OSError("simulated staged RTSTRUCT write failure")
            return real_dcmwrite(path, dataset, *args, **kwargs)

        monkeypatch.setattr(crop_series.pydicom, "dcmwrite", fail_staged_write)
    elif failure_kind == "staging":
        def fail_slice_staging(*args, **kwargs):
            raise OSError("simulated slice staging failure")

        monkeypatch.setattr(crop_series, "_stage_cropped_slices", fail_slice_staging)
    elif failure_kind == "replacement":
        real_replace = crop_series.os.replace

        def fail_image_replace(source, destination):
            if ".crop_staging_" in str(source) and Path(destination).name.startswith("MR_"):
                raise OSError("simulated replacement failure")
            return real_replace(source, destination)

        monkeypatch.setattr(crop_series.os, "replace", fail_image_replace)

    match = "must both exceed" if failure_kind == "geometry" else "simulated"
    with pytest.raises(RuntimeError, match=match):
        _copy_and_crop(rtstruct_path, series_uid, base_series_uid, sitk.Euler3DTransform())

    assert _snapshot(directory) == before
    assert set(path.name for path in directory.iterdir()) == before.keys()


def _deformed_square(z: float) -> np.ndarray:
    return np.array([[-2, -2, z], [2, -2, z], [2, 2, z], [-2, 2, z]], dtype=float)


def _deformable_crop_case(tmp_path: Path, monkeypatch, propagate):
    monkeypatch.setenv(deformable.ENABLE_ENV_VAR, "true")
    monkeypatch.setattr(deformable, "propagate_rois", propagate)
    return _registered_copy_case(
        tmp_path, monkeypatch,
        [
            ("PTV+2cm_Ph", [_contour(3), _contour(10)]),
            ("Bladder", [_contour(5)]),
            ("Rectum", [_contour(6)]),
            ("SacralPlexus", [_contour(6)]),
        ],
        count=16,
    )


def test_copy_and_crop_binds_deformed_organs_to_retained_slices(
    tmp_path: Path, monkeypatch
):
    calls = []

    def propagate(**kwargs):
        calls.append(kwargs)
        return deformable.DeformablePropagation(
            contours={
                "Bladder": [_deformed_square(z) for z in (0, 3, 5, 8, 12)],
                "Rectum": [_deformed_square(6)],
            },
            slice_normal=np.array([0.0, 0.0, 1.0]),
        )

    rtstruct_path, _, base_path, series_uid, base_series_uid = _deformable_crop_case(
        tmp_path, monkeypatch, propagate
    )
    base_hash = _sha256(base_path)
    result = _copy_and_crop(rtstruct_path, series_uid, base_series_uid, sitk.Euler3DTransform())

    assert result.status == "cropped"
    assert len(calls) == 1
    assert set(calls[0]["rois"]) == {"Bladder", "Rectum"}
    assert calls[0]["series_uid"] == series_uid
    assert calls[0]["base_series_uid"] == base_series_uid
    assert _sha256(base_path) == base_hash

    image_z = {}
    for image_path in _series_files(rtstruct_path.parent, result.derived_series_uid):
        image = pydicom.dcmread(image_path, stop_before_pixels=True)
        image_z[image.SOPInstanceUID] = float(image.ImagePositionPatient[2])
    output = pydicom.dcmread(rtstruct_path)
    numbers = {roi.ROIName: roi.ROINumber for roi in output.StructureSetROISequence}
    bladder = next(
        item for item in output.ROIContourSequence
        if item.ReferencedROINumber == numbers["Bladder"]
    )
    # Deformed contours outside the daily ring extent (z = 3..10) are dropped;
    # the rest are bound to the derived image at their own slice position.
    assert [float(contour.ContourData[2]) for contour in bladder.ContourSequence] == [3, 5, 8]
    for contour in bladder.ContourSequence:
        reference = contour.ContourImageSequence[0].ReferencedSOPInstanceUID
        assert image_z[reference] == float(contour.ContourData[2])
    generated = {
        roi.ROIName: getattr(roi, "ROIGenerationAlgorithm", None)
        for roi in output.StructureSetROISequence
    }
    assert generated == {
        "PTV+2cm_Ph": None, "Bladder": "AUTOMATIC", "Rectum": "AUTOMATIC",
        "SacralPlexus": None,
    }


def test_copy_and_crop_deformable_failure_preserves_all_files(
    tmp_path: Path, monkeypatch
):
    def propagate(**kwargs):
        raise deformable.DeformablePropagationError("elastix failed")

    rtstruct_path, _, base_path, series_uid, base_series_uid = _deformable_crop_case(
        tmp_path, monkeypatch, propagate
    )
    before = _snapshot(rtstruct_path.parent)
    base_hash = _sha256(base_path)

    with pytest.raises(RuntimeError, match="elastix failed"):
        _copy_and_crop(rtstruct_path, series_uid, base_series_uid, sitk.Euler3DTransform())

    assert _snapshot(rtstruct_path.parent) == before
    assert sorted(path.name for path in rtstruct_path.parent.iterdir()) == sorted(before)
    assert _sha256(base_path) == base_hash
