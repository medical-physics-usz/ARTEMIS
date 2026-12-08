# ARTEMIS Preprocessing

Python GUI and preprocessing pipeline for the ARTEMIS workflow.

## Layout

- `src/artemis_preprocessing/`: application code.
- `src/artemis_preprocessing/cli.py`: console entry point.
- `src/artemis_preprocessing/__main__.py`: module entry point for `python -m artemis_preprocessing`.
- `configs/`: example configuration files.
- `packaging/pyinstaller/`: executable build files.
- `eclipse_launcher/`: single manually deployed Eclipse launcher script.
- `tests/`: automated smoke and regression tests.

## Local Setup

```bash
cd preprocessing
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -c constraints-dev.txt -e '.[dev]'
python -m pytest
```

Python 3.13 is the shared development baseline and the version used for the
production Windows executable on the work PC.
`constraints-dev.txt` keeps the resolved development packages consistent across
the Mac and Windows environments.

Runtime configuration is still loaded from `.env`. Start from `configs/env.example` and keep real clinical paths, registration log locations, and credentials out of Git.

### Imaging quiet period

Before "Get imaging" renames, resamples, or lists files, it waits until nothing
in the patient input folder has been written for `IMAGING_QUIET_WINDOW_SECONDS`
(default 15). Ages are measured against a short-lived probe file
(`.artemis_clock_probe_*.tmp`) created in the same folder, so on a network share
both timestamps come from the file server's clock rather than the workstation's.
The folder must therefore be writable. Invalid values stop startup.

The quiet period lowers, but does not remove, the risk of processing a series
that is still arriving: a transfer that stalls for longer than the window still
looks finished. On SMB shares without directory leasing, the Windows client can
cache directory listings and file metadata for about 10 s, so keep the window
above that.

### Deformable organ propagation (prototype)

With `DEFORMABLE_ORGAN_PROPAGATION=true`, Bladder, Bowel, Sigma and Rectum are
propagated from the base plan with an elastix B-spline registration that
refines the accepted rigid registration; all other structures stay rigid. The
organs are converted to signed distance maps, resampled onto each daily slice,
and re-contoured, so the new contours lie on the daily slice planes. The
propagation stops with an error, and leaves the daily RTSTRUCT unchanged, if
elastix fails, the deformation folds (Jacobian determinant <= 0), or an organ
produces no contours. Propagated ROIs are marked `ROIGenerationAlgorithm`
`AUTOMATIC`, and the log reports the deformation range and each organ's
volume change. The default is off.

elastix runs in a separate worker process started through the normal entry
point (`--elastix-worker`), because loading its ITK wrappers takes tens of
seconds and would otherwise freeze the GUI. The registration parameters,
including the bending-energy weight, are in
`src/artemis_preprocessing/registration/deformable.py` and still need tuning
on retrospective cases.

## Run

```bash
python -m artemis_preprocessing <patient_id> <rtplan_label> <rtplan_uid>
```

The Eclipse launcher passes those values when the executable is started from Eclipse.

## Build Executable

```bash
cd preprocessing
python packaging/pyinstaller/generate_exe.py
```

The generated executable is named `artemis_preprocessing.exe` on Windows.
