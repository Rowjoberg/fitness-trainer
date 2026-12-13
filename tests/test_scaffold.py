def test_package_imports():
    import fitness_trainer

    assert fitness_trainer.__version__ == "0.1.0"


def test_settings_from_env(monkeypatch):
    from fitness_trainer.config import Settings

    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.test/hook")
    monkeypatch.setenv("TIMEZONE", "UTC")
    monkeypatch.setenv("PROGRAM_PROFILE", "test-profile")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    settings = Settings()
    assert settings.discord_webhook_url == "https://example.test/hook"
    assert settings.timezone == "UTC"
    assert settings.program_profile == "test-profile"
    assert settings.log_level == "DEBUG"


def test_configure_logging_sets_level():
    import logging

    from fitness_trainer.log import configure_logging

    configure_logging("WARNING")
    root = logging.getLogger()
    assert root.level == logging.WARNING
    assert len(root.handlers) == 1
