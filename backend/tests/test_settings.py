import pytest

from gitnexus.config.settings import get_settings


def test_settings_use_safe_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITNEXUS_ENV", raising=False)
    monkeypatch.delenv("GITNEXUS_LOG_LEVEL", raising=False)
    get_settings.cache_clear()

    settings = get_settings()

    assert settings.environment == "development"
    assert settings.log_level == "INFO"
    get_settings.cache_clear()


def test_settings_reject_unknown_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITNEXUS_ENV", "unexpected")
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="GITNEXUS_ENV"):
        get_settings()

    get_settings.cache_clear()
