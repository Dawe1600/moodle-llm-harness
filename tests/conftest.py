from __future__ import annotations

import pytest

TEST_MOODLE_URL = "https://moodle.test/login/index.php"


@pytest.fixture(autouse=True)
def _moodle_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide MOODLE_URL for tests that load config from the real environment."""
    monkeypatch.setenv("MOODLE_URL", TEST_MOODLE_URL)


@pytest.fixture(autouse=True)
def _isolated_app_cache(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Never let tests touch the real app cache directory (state.json, agy home, ...)."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("app-cache")))
