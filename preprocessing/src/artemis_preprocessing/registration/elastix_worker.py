"""Run one elastix B-spline registration in a separate process.

Loading the ITK wrappers that elastix needs takes tens of seconds and holds
the GIL, so the GUI never imports ``itk`` itself. The parent process writes
the prepared images and a parameter map into a job directory and starts this
worker through the normal entry point with ``--elastix-worker <job_dir>``.

Job directory contents
----------------------
Inputs: ``fixed.mha``, ``moving.mha``, ``fixed_mask.mha``, ``parameters.json``.
Output: ``displacement.mha``, a vector image on the fixed grid whose value
``u(x)`` maps a fixed point ``x`` to the moving point ``x + u(x)``.
The elastix log is written to ``elastix.log`` in the same directory.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ELASTIX_WORKER_FLAG = "--elastix-worker"

FIXED_IMAGE_NAME = "fixed.mha"
MOVING_IMAGE_NAME = "moving.mha"
FIXED_MASK_NAME = "fixed_mask.mha"
PARAMETERS_NAME = "parameters.json"
DISPLACEMENT_NAME = "displacement.mha"
LOG_NAME = "elastix.log"


def run_job(job_dir: Path) -> None:
    """Register ``moving`` to ``fixed`` and write the displacement field."""
    import itk  # Deliberately local: see the module docstring.

    job_dir = Path(job_dir)
    parameters = json.loads((job_dir / PARAMETERS_NAME).read_text(encoding="utf-8"))
    fixed = itk.imread(str(job_dir / FIXED_IMAGE_NAME), itk.F)
    moving = itk.imread(str(job_dir / MOVING_IMAGE_NAME), itk.F)
    fixed_mask = itk.imread(str(job_dir / FIXED_MASK_NAME), itk.UC)

    parameter_object = itk.ParameterObject.New()
    parameter_object.AddParameterMap(
        {key: [str(value) for value in values] for key, values in parameters.items()}
    )

    _, result_parameters = itk.elastix_registration_method(
        fixed,
        moving,
        parameter_object=parameter_object,
        fixed_mask=fixed_mask,
        log_to_console=False,
        log_to_file=True,
        log_file_name=LOG_NAME,
        output_directory=str(job_dir),
    )
    # transformix writes intermediate files to its output directory, which
    # defaults to the working directory.
    field = itk.transformix_deformation_field(
        moving, result_parameters, output_directory=str(job_dir), log_to_console=False,
    )
    itk.imwrite(field, str(job_dir / DISPLACEMENT_NAME))


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(f"usage: {ELASTIX_WORKER_FLAG} <job_dir>", file=sys.stderr)
        return 2
    run_job(Path(argv[0]))
    return 0
