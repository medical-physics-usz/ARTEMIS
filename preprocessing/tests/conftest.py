import pytest

from artemis_preprocessing.registration import deformable


@pytest.fixture(autouse=True)
def _deformable_propagation_off_by_default(monkeypatch):
    """Keep a local .env from switching deformable propagation on in tests."""
    monkeypatch.delenv(deformable.ENABLE_ENV_VAR, raising=False)
