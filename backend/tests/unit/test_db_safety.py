"""The test suite must never connect to a non-local database."""

from __future__ import annotations

from tests.db_safety import force_local_databases, is_local_db_url

REMOTE = "postgresql+asyncpg://u:p@db.abcdefgh.supabase.co:5432/postgres"


def test_local_urls_are_local():
    for url in (
        "",
        "sqlite+aiosqlite:///./x.db",
        "postgresql+asyncpg://u:p@localhost:5432/neuroquant",
        "postgresql://u:p@127.0.0.1/db",
        "postgresql://u:p@postgres:5432/db",
    ):
        assert is_local_db_url(url), url


def test_remote_urls_are_not_local():
    assert not is_local_db_url(REMOTE)
    assert not is_local_db_url("postgresql://u:p@aws-0-ap-south-1.pooler.supabase.com:6543/postgres")


def test_remote_url_from_env_file_is_replaced(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"DATABASE_URL={REMOTE}\r\nINGEST_DATABASE_URL='{REMOTE}'\r\n", encoding="utf-8")
    environ: dict[str, str] = {}
    replaced = force_local_databases(env_file, environ)
    assert replaced == ["DATABASE_URL", "INGEST_DATABASE_URL"]
    assert all(environ[v].startswith("sqlite+aiosqlite:///") for v in replaced)
    assert "MIGRATIONS_DATABASE_URL" not in environ


def test_environment_overrides_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"DATABASE_URL={REMOTE}\n", encoding="utf-8")
    environ = {"DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/ci"}
    assert force_local_databases(env_file, environ) == []
    assert environ["DATABASE_URL"].endswith("localhost:5432/ci")

    environ = {"DATABASE_URL": REMOTE}
    assert force_local_databases(tmp_path / "missing.env", environ) == ["DATABASE_URL"]
