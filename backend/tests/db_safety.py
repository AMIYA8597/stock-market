"""Keep the test suite off any non-local database.

``backend/.env`` may hold a real (production) database URL for running the
app by hand. Settings read that file, so a bare ``pytest`` used to connect
tests to it. This module runs from conftest before ``app`` is imported and
replaces any non-local database URL with a throwaway SQLite file. Local
Postgres (docker-compose, the CI service container) is left alone.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

DB_URL_VARS = ("DATABASE_URL", "MIGRATIONS_DATABASE_URL", "INGEST_DATABASE_URL")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres", "db", "host.docker.internal"}


def is_local_db_url(url: str) -> bool:
    url = url.strip()
    if not url:
        return True  # unset: settings fall back to their own local default
    scheme = url.split(":", 1)[0].lower()
    if scheme.startswith("sqlite"):
        return True
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()  # also drops a Windows \r
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        values[key] = value.strip().strip('"').strip("'")
    return values


def force_local_databases(env_file: Path, environ: os._Environ[str] | dict[str, str] = os.environ) -> list[str]:
    """Point every non-local DB URL at a temp SQLite file. Returns the vars replaced."""
    file_values = read_env_file(env_file)
    replaced: list[str] = []
    sqlite_url = "sqlite+aiosqlite:///" + str(
        Path(tempfile.gettempdir()) / f"neuroquant-pytest-{os.getpid()}.db"
    ).replace("\\", "/")
    for var in DB_URL_VARS:
        effective = environ.get(var, file_values.get(var, ""))
        if not is_local_db_url(effective):
            environ[var] = sqlite_url
            replaced.append(var)
    return replaced
