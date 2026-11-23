import os
import runpy
import subprocess
import sys

import pytest


@pytest.mark.parametrize("engine", [None, "sqlite", "postgressql"])
def test_production_rejects_non_postgresql_database(monkeypatch, engine):
    monkeypatch.setenv("DJANGO_SECRET_KEY", "test-secret")
    if engine is None:
        monkeypatch.delenv("DB_ENGINE", raising=False)
    else:
        monkeypatch.setenv("DB_ENGINE", engine)

    with pytest.raises(RuntimeError, match="DB_ENGINE must be postgresql"):
        runpy.run_module("config.settings.production")


def test_unknown_database_engine_does_not_fall_back_to_sqlite(monkeypatch):
    env = os.environ.copy()
    env["DB_ENGINE"] = "postgressql"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from config.settings.base import DATABASES",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Unsupported DB_ENGINE" in result.stderr


@pytest.mark.parametrize(
    "secret",
    [
        "",
        "dev-only-secret-key-not-for-production",
        "replace-with-a-random-local-development-secret",
    ],
)
def test_production_rejects_missing_or_example_secret(monkeypatch, secret):
    monkeypatch.setenv("DJANGO_SECRET_KEY", secret)
    monkeypatch.setenv("DB_ENGINE", "postgresql")
    with pytest.raises(RuntimeError, match="non-example secret"):
        runpy.run_module("config.settings.production")


def test_production_configures_postgresql_in_fresh_process():
    env = os.environ.copy()
    env.update(DB_ENGINE="postgresql", DJANGO_SECRET_KEY="test-secret")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from config.settings.production import DATABASES; "
            "print(DATABASES['default']['ENGINE'])",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "django.db.backends.postgresql"
