"""Synthetic tests for deformable organ propagation."""

from __future__ import annotations

import math
import sys

import numpy as np
import pytest
import SimpleITK as sitk

from artemis_preprocessing.registration import deformable


def _circle(z, radius=20.0, center=(0.0, 0.0), points=96):
    angles = np.linspace(0, 2 * np.pi, points, endpoint=False)
    return np.column_stack([
        center[0] + radius * np.cos(angles),
        center[1] + radius * np.sin(angles),
        np.full(points, float(z)),
    ])


def _ellipse(z, rx, ry, points=96):
    angles = np.linspace(0, 2 * np.pi, points, endpoint=False)
    return np.column_stack([rx * np.cos(angles), ry * np.sin(angles), np.full(points, float(z))])


def _axial_slices(positions, *, size=120, spacing=1.0, row=(1, 0, 0), column=(0, 1, 0)):
    row = np.asarray(row, dtype=float)
    column = np.asarray(column, dtype=float)
    normal = np.cross(row, column)
    half = size * spacing / 2
    return [
        deformable.DailySlice(
            position=normal * position - row * half - column * half,
            row_direction=row,
            column_direction=column,
            column_spacing=spacing,
            row_spacing=spacing,
            rows=size,
            columns=size,
        )
        for position in positions
    ]


def _identity():
    return sitk.Transform(3, sitk.sitkIdentity)


def _area(loop, normal=(0, 0, 1)):
    normal = np.asarray(normal, dtype=float)
    # Vector area of a planar polygon, projected on the plane normal.
    cross = np.cross(loop, np.roll(loop, -1, axis=0)).sum(axis=0)
    return abs(float(cross @ normal)) / 2


def _centroid_x(loops):
    return float(np.mean([loop[:, 0].mean() for loop in loops]))


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", False), ("false", False), ("0", False), ("True", True), ("1", True), (" yes ", True)],
)
def test_enable_flag(value, expected):
    assert deformable.deformable_propagation_enabled(
        {deformable.ENABLE_ENV_VAR: value}
    ) is expected


def test_invalid_enable_flag_is_rejected():
    with pytest.raises(ValueError):
        deformable.deformable_propagation_enabled({deformable.ENABLE_ENV_VAR: "maybe"})


def test_only_the_four_organs_are_deformable():
    assert all(deformable.is_deformable_roi(name)
               for name in ("Bladder", "BOWEL", "sigma", "Rectum"))
    assert not any(deformable.is_deformable_roi(name)
                   for name in ("Bladder_1a", "Prostate", "PTV+2cm_Ph", ""))


def test_identity_round_trip_keeps_shape_and_slice_planes():
    base = [_circle(z) for z in np.arange(0, 21, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices(np.arange(-6, 27, 2.0))

    loops, volume = deformable.warp_signed_distance_to_slices(distance, _identity(), slices)

    assert sorted({round(float(loop[0, 2]), 6) for loop in loops}) == list(np.arange(0, 21, 2.0))
    assert max(float(np.ptp(loop[:, 2])) for loop in loops) == 0
    polygon_area = 0.5 * 96 * 20 ** 2 * math.sin(2 * math.pi / 96)
    for loop in loops:
        assert _area(loop) == pytest.approx(polygon_area, rel=0.02)
    assert _centroid_x(loops) == pytest.approx(0, abs=0.5)
    # The stack represents a slab extending half a slice beyond the end planes.
    assert volume == pytest.approx(polygon_area * 22 / 1000, rel=0.02)


def test_transform_maps_daily_points_to_base_points():
    base = [_circle(z) for z in np.arange(0, 11, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices(np.arange(0, 11, 2.0))
    # A daily point x samples the base organ at x + 5 mm, so the organ
    # appears 5 mm towards -x on the daily image.
    shift = sitk.TranslationTransform(3, (5.0, 0.0, 0.0))

    loops, _ = deformable.warp_signed_distance_to_slices(distance, shift, slices)

    assert _centroid_x(loops) == pytest.approx(-5, abs=0.5)


def test_holes_are_preserved():
    base = []
    for z in np.arange(0, 7, 2.0):
        base.extend([_circle(z, 20), _circle(z, 8)])
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices(np.arange(0, 7, 2.0))

    loops, volume = deformable.warp_signed_distance_to_slices(distance, _identity(), slices)

    assert len(loops) == 8
    areas = sorted(_area(loop) for loop in loops)
    assert areas[0] == pytest.approx(math.pi * 64, rel=0.06)
    assert areas[-1] == pytest.approx(math.pi * 400, rel=0.03)
    assert volume == pytest.approx(math.pi * (400 - 64) * 8 / 1000, rel=0.05)


def test_oblique_daily_slices_receive_contours_on_their_planes():
    tilt = math.radians(20)
    row, column = (1, 0, 0), (0, math.cos(tilt), math.sin(tilt))
    normal = np.cross(row, column)
    base = [_circle(z) for z in np.arange(-30, 31, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    positions = np.arange(-10, 11, 2.0)
    slices = _axial_slices(positions, row=row, column=column)

    loops, _ = deformable.warp_signed_distance_to_slices(distance, _identity(), slices)

    assert len(loops) == len(positions)
    for loop, position in zip(loops, positions):
        projection = loop @ normal
        assert float(np.ptp(projection)) < 1e-9
        assert float(projection.mean()) == pytest.approx(position, abs=1e-9)
        assert _area(loop, normal) == pytest.approx(math.pi * 400 / math.cos(tilt), rel=0.03)


def test_box_limits_sampled_slices():
    base = [_circle(z) for z in np.arange(0, 21, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices(np.arange(0, 21, 2.0))
    box = (np.array([-40.0, -40.0, 3.0]), np.array([40.0, 40.0, 9.0]))

    loops, _ = deformable.warp_signed_distance_to_slices(distance, _identity(), slices, box)

    assert sorted(float(loop[0, 2]) for loop in loops) == [4.0, 6.0, 8.0]


def _field(function, *, extent=60.0, spacing=2.0):
    axis = np.arange(-extent, extent + spacing / 2, spacing)
    z, y, x = np.meshgrid(axis, axis, axis, indexing="ij")
    vectors = np.stack(function(x, y, z), axis=-1).astype(np.float64)
    image = sitk.GetImageFromArray(vectors, isVector=True)
    image.SetOrigin((-extent, -extent, -extent))
    image.SetSpacing((spacing, spacing, spacing))
    return image


def test_displacement_field_rescales_the_organ():
    # u(x) = -0.2 x: daily point x samples the base at 0.8 x, so a 16 mm base
    # radius appears as 20 mm on the daily image.
    field = _field(lambda x, y, z: (-0.2 * x, -0.2 * y, -0.2 * z))
    transform = deformable.compose_transforms(sitk.Euler3DTransform(), field)
    base = [_circle(z, 16) for z in np.arange(-8, 9, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices([0.0])

    loops, _ = deformable.warp_signed_distance_to_slices(distance, transform, slices)

    assert len(loops) == 1
    assert _area(loops[0]) == pytest.approx(math.pi * 400, rel=0.03)


def test_composition_applies_displacement_before_rigid():
    field = _field(lambda x, y, z: (np.zeros_like(x), np.ones_like(y), np.zeros_like(z)))
    rigid = sitk.Euler3DTransform((0, 0, 0), 0, 0, math.pi / 2)

    transform = deformable.compose_transforms(rigid, field)

    assert np.allclose(transform.TransformPoint((0.0, 0.0, 0.0)), (-1.0, 0.0, 0.0))


def test_folded_field_is_rejected():
    folded = _field(lambda x, y, z: (-2 * x, np.zeros_like(y), np.zeros_like(z)))
    with pytest.raises(deformable.DeformablePropagationError, match="folds"):
        deformable.check_displacement_field(folded)


def test_smooth_field_statistics():
    field = _field(lambda x, y, z: (0.1 * x, np.zeros_like(y), np.zeros_like(z)))
    stats = deformable.check_displacement_field(field)
    # One-sided differences at the field border halve the gradient there.
    assert stats["jacobian_max"] == pytest.approx(1.1, abs=1e-6)
    assert stats["jacobian_min"] == pytest.approx(1.05, abs=1e-6)
    assert stats["displacement_max_mm"] == pytest.approx(6.0, abs=1e-6)


@pytest.mark.parametrize(
    "contours",
    [
        [_circle(0), _circle(2) + np.array([0, 0, 1e-2]) * np.arange(96)[:, None]],
        [_circle(0), _circle(2), _circle(4.7)],
    ],
)
def test_invalid_contour_geometry_is_rejected(contours):
    with pytest.raises(deformable.DeformablePropagationError):
        deformable.signed_distance_from_contours(contours)


def test_worker_failure_is_reported(monkeypatch):
    monkeypatch.setattr(
        deformable, "_worker_command",
        lambda job_dir: [sys.executable, "-c",
                         "import sys; sys.stderr.write('worker exploded'); sys.exit(3)"],
    )
    image = sitk.Image([8, 8, 8], sitk.sitkFloat32)
    with pytest.raises(deformable.DeformablePropagationError,
                       match=r"(?s)exit code 3.*worker exploded"):
        deformable.run_elastix(image, image, sitk.Cast(image, sitk.sitkUInt8) + 1)


def _phantom(rx, ry, rz):
    size, spacing = 96, 1.5
    axis = (np.arange(size) - (size - 1) / 2) * spacing
    z, y, x = np.meshgrid(axis, axis, axis, indexing="ij")
    values = np.full(x.shape, -1000.0, dtype=np.float32)
    values[(x / 60) ** 2 + (y / 50) ** 2 <= 1] = 0.0
    values[(x / rx) ** 2 + (y / ry) ** 2 + (z / rz) ** 2 <= 1] = 300.0
    image = sitk.GetImageFromArray(values)
    image.SetSpacing((spacing,) * 3)
    image.SetOrigin((float(axis[0]),) * 3)
    return image


@pytest.mark.registration
def test_elastix_recovers_a_synthetic_deformation():
    fixed = _phantom(20, 20, 20)
    moving = _phantom(26, 20, 20)
    box = (np.full(3, -70.0), np.full(3, 70.0))

    transform, stats = deformable.register_deformable(
        fixed, "CT", moving, "CT", sitk.Euler3DTransform(), box
    )

    assert stats["jacobian_min"] > 0
    base = [_ellipse(z, 26 * math.sqrt(1 - (z / 20) ** 2), 20 * math.sqrt(1 - (z / 20) ** 2))
            for z in np.arange(-18, 19, 2.0)]
    distance = deformable.signed_distance_from_contours(base)
    slices = _axial_slices(np.arange(-24, 25, 2.0))
    rigid_loops, rigid_volume = deformable.warp_signed_distance_to_slices(
        distance, _identity(), slices
    )
    loops, volume = deformable.warp_signed_distance_to_slices(distance, transform, slices)

    sphere_volume = 4 / 3 * math.pi * 20 ** 3 / 1000
    assert abs(volume - sphere_volume) < 0.5 * abs(rigid_volume - sphere_volume)
    assert max(float(np.abs(loop[:, 0]).max()) for loop in loops) < (
        max(float(np.abs(loop[:, 0]).max()) for loop in rigid_loops) - 3
    )


def _write_ct_series(directory, volume, *, spacing=2.0, z0=-20.0):
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid
    import pydicom

    directory.mkdir(parents=True)
    series_uid, study_uid, frame_uid = generate_uid(), generate_uid(), generate_uid()
    rows, columns = volume.shape[1:]
    for index, plane in enumerate(volume):
        meta = FileMetaDataset()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        meta.MediaStorageSOPClassUID = CTImageStorage
        meta.MediaStorageSOPInstanceUID = generate_uid()
        ds = FileDataset(str(directory / f"CT_{index:03d}.dcm"), {}, file_meta=meta,
                         preamble=b"\0" * 128)
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
        ds.Modality = "CT"
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
        ds.FrameOfReferenceUID = frame_uid
        ds.SeriesDescription = "Synthetic"
        ds.InstanceNumber = index + 1
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.ImagePositionPatient = [-columns * spacing / 2, -rows * spacing / 2,
                                   z0 + index * spacing]
        ds.PixelSpacing = [spacing, spacing]
        ds.SliceThickness = spacing
        ds.Rows, ds.Columns = rows, columns
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
        ds.PixelRepresentation = 1
        ds.RescaleIntercept, ds.RescaleSlope = 0, 1
        ds.PixelData = plane.astype(np.int16).tobytes()
        pydicom.dcmwrite(directory / f"CT_{index:03d}.dcm", ds, enforce_file_format=True)
    return series_uid


def test_propagate_rois_reads_series_and_contours_daily_slices(tmp_path, monkeypatch):
    shape = (21, 64, 64)
    axis = (np.arange(64) - 31.5) * 2.0
    y, x = np.meshgrid(axis, axis, indexing="ij")
    volume = np.full(shape, -1000, dtype=np.int16)
    volume[:, (x / 50) ** 2 + (y / 40) ** 2 <= 1] = 0
    volume[:, x ** 2 + y ** 2 <= 400] = 300
    daily_uid = _write_ct_series(tmp_path / "daily", volume)
    base_uid = _write_ct_series(tmp_path / "base", volume)
    seen = {}

    def zero_field(fixed, moving, fixed_mask, parameters=None):
        seen["fixed_size"] = fixed.GetSize()
        seen["moving_matches_fixed"] = moving.GetSize() == fixed.GetSize()
        field = sitk.Image(fixed.GetSize(), sitk.sitkVectorFloat64, 3)
        field.CopyInformation(fixed)
        return field

    monkeypatch.setattr(deformable, "run_elastix", zero_field)
    base = [_circle(z) for z in np.arange(-10, 11, 2.0)]
    rigid = sitk.Euler3DTransform()

    result = deformable.propagate_rois(
        current_directory=tmp_path / "daily", series_uid=daily_uid,
        base_directory=tmp_path / "base", base_series_uid=base_uid,
        registration_transform=rigid, rois={"Bladder": base},
    )

    assert seen["moving_matches_fixed"]
    # The registered region is the organ's rigid extent plus the margin,
    # clipped to the daily image (which is only 42 mm long).
    assert seen["fixed_size"][0] == pytest.approx((40 + 2 * 30) / 1.5, abs=2)
    assert seen["fixed_size"][2] == pytest.approx(42 / 1.5, abs=1)
    loops = result.contours["Bladder"]
    assert sorted(float(loop[0, 2]) for loop in loops) == list(np.arange(-10, 11, 2.0))
    for loop in loops:
        assert _area(loop) == pytest.approx(0.5 * 96 * 400 * math.sin(2 * math.pi / 96),
                                            rel=0.03)
    assert np.allclose(result.slice_normal, (0, 0, 1))
    assert result.summary[0].startswith("Deformable registration: Jacobian 1.00-1.00")
    assert result.summary[1].startswith("Bladder:")


def test_propagate_rois_requires_series_uids(tmp_path):
    with pytest.raises(deformable.DeformablePropagationError, match="series UID"):
        deformable.propagate_rois(
            current_directory=tmp_path, series_uid=None, base_directory=tmp_path,
            base_series_uid="1.2", registration_transform=sitk.Euler3DTransform(),
            rois={"Bladder": [_circle(0)]},
        )


@pytest.mark.registration
def test_elastix_worker_writes_only_to_its_job_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setattr(deformable.tempfile, "tempdir", str(jobs))
    image = _phantom(20, 20, 20)
    mask = sitk.Cast(image > -500, sitk.sitkUInt8)
    parameters = {**deformable.ELASTIX_PARAMETERS, "MaximumNumberOfIterations": [5],
                  "NumberOfResolutions": [1], "GridSpacingSchedule": [1],
                  "ImagePyramidSchedule": [1, 1, 1]}

    field = deformable.run_elastix(image, image, mask, parameters)

    assert field.GetSize() == image.GetSize()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["jobs"]
    assert list(jobs.iterdir()) == []
