import multiprocessing
import sys

from artemis_preprocessing.registration.elastix_worker import ELASTIX_WORKER_FLAG


def main() -> None:
    multiprocessing.freeze_support()
    if len(sys.argv) >= 2 and sys.argv[1] == ELASTIX_WORKER_FLAG:
        # Worker processes started by registration.deformable; no GUI.
        from artemis_preprocessing.registration.elastix_worker import main as run_worker

        raise SystemExit(run_worker(sys.argv[2:]))

    from artemis_preprocessing.gui.app import main as run_pipeline

    run_pipeline()


if __name__ == "__main__":
    main()
