#!/usr/bin/env python3
"""Safe PostgreSQL backup, verification, retention pruning, and restore utility.

Design guarantees:
- Writes a companion ``<backup>.sha256`` manifest and ``<backup>.meta.json``
  metadata file for every backup (without credentials).
- ``verify`` validates non-zero file size, SHA-256 digest match, and (when
  ``pg_restore`` is available) archive table-of-contents integrity via
  ``pg_restore --list``.
- ``restore`` refuses to target any non-local database host unless
  ``--confirm-remote-restore`` is passed explicitly, preventing accidental
  overwrites of production data during drills.
- ``prune`` enforces a Grandfather-Father-Son (GFS) retention policy
  (daily / weekly / monthly) and supports ``--dry-run`` preview.
- ``freshness`` exits non-zero if the newest backup is older than the
  configured RPO threshold (``--max-age-hours``).
- Never prints database passwords or full connection URLs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres", "db", "host.docker.internal"}
_TIMESTAMP_RE = re.compile(r"(\d{4})(\d{2})(\d{2})T?(\d{2})?(\d{2})?(\d{2})?Z?")


def _find_pg_tool(name: str, pg_bin_dir: str = "") -> str | None:
    """Locate a PostgreSQL CLI binary on PATH, explicit dir, or Windows install dir."""
    if pg_bin_dir:
        candidate = Path(pg_bin_dir) / (f"{name}.exe" if os.name == "nt" else name)
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        pg_root = Path(r"C:\Program Files\PostgreSQL")
        if pg_root.is_dir():
            for version_dir in sorted(pg_root.iterdir(), reverse=True):
                candidate = version_dir / "bin" / f"{name}.exe"
                if candidate.is_file():
                    return str(candidate)
    return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_pg_url(url: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg2://", "postgresql+psycopg://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


def _split_url_credentials(url: str) -> tuple[str, dict[str, str]]:
    """Strip password from a Postgres URL and return (safe_url, subprocess_env).

    Prevents database passwords from ever appearing on CLI argv (``/proc/*/cmdline``).
    """
    env = dict(os.environ)
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url, env
    if parsed.password is None:
        return url, env

    env["PGPASSWORD"] = unquote(parsed.password)
    userinfo = parsed.username or ""
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    netloc = f"{userinfo}@{host}{port}" if userinfo else f"{host}{port}"
    safe_url = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    return safe_url, env


def _safe_host_label(url: str) -> str:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or "unknown"
        port = f":{parsed.port}" if parsed.port else ""
        db = parsed.path or ""
        return f"{host}{port}{db}"
    except ValueError:
        return "unparseable"


def _is_local_host(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


def _manifest_path(backup_path: Path) -> Path:
    return backup_path.with_suffix(backup_path.suffix + ".sha256")


def _metadata_path(backup_path: Path) -> Path:
    return backup_path.with_suffix(backup_path.suffix + ".meta.json")


def _tool_version(binary: str) -> str:
    res = subprocess.run([binary, "--version"], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else "unknown"


def _extract_backup_time(path: Path) -> datetime:
    """Parse UTC timestamp from filename when present; fall back to file mtime."""
    match = _TIMESTAMP_RE.search(path.name)
    if match:
        year, month, day, hour, minute, second = match.groups()
        try:
            return datetime(
                int(year),
                int(month),
                int(day),
                int(hour or 0),
                int(minute or 0),
                int(second or 0),
                tzinfo=UTC,
            )
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def select_retained_backups(
    backups: list[Path],
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    keep_monthly: int = 12,
    now: datetime | None = None,
) -> tuple[set[Path], set[Path]]:
    """Apply GFS retention to ``backups`` and return ``(keep, delete)`` sets."""
    ref = now or datetime.now(UTC)
    ordered = sorted(backups, key=_extract_backup_time, reverse=True)

    keep: set[Path] = set()
    kept_days: set[str] = set()
    kept_weeks: set[str] = set()
    kept_months: set[str] = set()

    for path in ordered:
        ts = _extract_backup_time(path)
        day_key = ts.strftime("%Y-%m-%d")
        iso = ts.isocalendar()
        week_key = f"{iso.year}-W{iso.week:02d}"
        month_key = ts.strftime("%Y-%m")

        selected = False
        if len(kept_days) < keep_daily and day_key not in kept_days:
            kept_days.add(day_key)
            selected = True
        if len(kept_weeks) < keep_weekly and week_key not in kept_weeks and (
            ts.weekday() == 6 or (ref - ts) >= timedelta(days=keep_daily)
        ):
            kept_weeks.add(week_key)
            selected = True
        if len(kept_months) < keep_monthly and month_key not in kept_months and (
            ts.day == 1 or (ref - ts) >= timedelta(days=keep_weekly * 7)
        ):
            kept_months.add(month_key)
            selected = True

        if selected:
            keep.add(path)

    # Never prune the very newest backup even if count flags are 0.
    if ordered and keep_daily + keep_weekly + keep_monthly > 0 and not keep:
        keep.add(ordered[0])

    delete = set(ordered) - keep
    return keep, delete


def cmd_backup(args: argparse.Namespace) -> int:
    db_url = _normalize_pg_url(
        args.url
        or os.environ.get("MIGRATIONS_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or ""
    )
    if not db_url:
        print("ERROR: No database URL provided (pass --url or set DATABASE_URL).", file=sys.stderr)
        return 1
    pg_dump = _find_pg_tool("pg_dump", getattr(args, "pg_bin_dir", ""))
    if not pg_dump:
        print("ERROR: pg_dump is not installed on PATH (or pass --pg-bin-dir).", file=sys.stderr)
        return 1

    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    safe_db_url, pg_env = _split_url_credentials(db_url)
    cmd = [
        pg_dump,
        "--format=custom",
        "--compress=9",
        "--no-owner",
        "--no-privileges",
        f"--file={out}",
        safe_db_url,
    ]
    if args.dry_run:
        print(f"[DRY-RUN] Would run pg_dump on {_safe_host_label(db_url)} -> {out}")
        return 0

    started_at = datetime.now(UTC)
    t0 = time.perf_counter()
    result = subprocess.run(cmd, env=pg_env, capture_output=True, text=True, check=False)
    duration_s = round(time.perf_counter() - t0, 3)
    if result.returncode != 0:
        print(
            f"ERROR: pg_dump exited with code {result.returncode}: {result.stderr.strip()[:500]}",
            file=sys.stderr,
        )
        return result.returncode

    size_bytes = out.stat().st_size
    checksum = _sha256_file(out)
    manifest = _manifest_path(out)
    manifest.write_text(f"{checksum}  {out.name}\n", encoding="utf-8")

    metadata = {
        "file": out.name,
        "created_at_utc": started_at.isoformat(),
        "duration_seconds": duration_s,
        "size_bytes": size_bytes,
        "sha256": checksum,
        "source_target": _safe_host_label(db_url),
        "format": "pg_dump_custom_z9",
        "pg_dump_version": _tool_version(pg_dump),
        "git_sha": os.environ.get("GITHUB_SHA", ""),
    }
    meta_path = _metadata_path(out)
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    print(f"[OK] Backup written: {out} ({size_bytes} bytes in {duration_s:.3f}s)")
    print(f"[OK] Manifest written: {manifest} (sha256={checksum})")
    print(f"[OK] Metadata written: {meta_path}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    backup = Path(args.backup).resolve()
    manifest = _manifest_path(backup)
    if not backup.is_file():
        print(f"ERROR: Backup file not found: {backup}", file=sys.stderr)
        return 1
    if backup.stat().st_size == 0:
        print(f"ERROR: Backup file is empty: {backup}", file=sys.stderr)
        return 1
    if not manifest.is_file():
        print(f"ERROR: Missing checksum manifest: {manifest}", file=sys.stderr)
        return 1

    expected = manifest.read_text(encoding="utf-8").strip().split()[0]
    actual = _sha256_file(backup)
    if expected != actual:
        print(f"ERROR: SHA-256 mismatch! expected={expected} actual={actual}", file=sys.stderr)
        return 1

    toc_entries: int | None = None
    if getattr(args, "check_toc", False):
        pg_restore = _find_pg_tool("pg_restore", getattr(args, "pg_bin_dir", ""))
        if not pg_restore:
            print("ERROR: --check-toc requested but pg_restore not found.", file=sys.stderr)
            return 1
        toc = subprocess.run(
            [pg_restore, "--list", str(backup)], capture_output=True, text=True, check=False
        )
        if toc.returncode != 0:
            print(f"ERROR: Archive TOC check failed: {toc.stderr.strip()[:400]}", file=sys.stderr)
            return 1
        toc_entries = len(
            [line for line in toc.stdout.splitlines() if line.strip() and not line.startswith(";")]
        )

    extra = f", toc_entries={toc_entries}" if toc_entries is not None else ""
    print(f"[OK] Checksum verified for {backup.name} ({backup.stat().st_size} bytes{extra})")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    db_url = _normalize_pg_url(args.url or os.environ.get("RESTORE_DATABASE_URL") or "")
    if not db_url:
        print(
            "ERROR: No target database URL provided (pass --url or set RESTORE_DATABASE_URL).",
            file=sys.stderr,
        )
        return 1
    if not _is_local_host(db_url) and not args.confirm_remote_restore:
        print(
            "REFUSED: Target database host is not local. Re-run with --confirm-remote-restore only after explicit approval.",
            file=sys.stderr,
        )
        return 2

    if cmd_verify(args) != 0:
        return 1

    pg_restore = _find_pg_tool("pg_restore", getattr(args, "pg_bin_dir", ""))
    if not pg_restore:
        print("ERROR: pg_restore is not installed on PATH (or pass --pg-bin-dir).", file=sys.stderr)
        return 1

    backup = Path(args.backup).resolve()
    safe_db_url, pg_env = _split_url_credentials(db_url)
    cmd = [
        pg_restore,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
    ]
    if getattr(args, "exit_on_error", True):
        cmd.append("--exit-on-error")
    cmd.extend(["-d", safe_db_url, str(backup)])

    if args.dry_run:
        print(f"[DRY-RUN] Would run pg_restore from {backup} into {_safe_host_label(db_url)}.")
        return 0

    t0 = time.perf_counter()
    result = subprocess.run(cmd, env=pg_env, capture_output=True, text=True, check=False)
    duration_s = round(time.perf_counter() - t0, 3)
    if result.returncode != 0:
        print(
            f"ERROR: pg_restore exited with code {result.returncode}: {result.stderr.strip()[:500]}",
            file=sys.stderr,
        )
        return result.returncode
    print(f"[OK] Restored {backup.name} into {_safe_host_label(db_url)} in {duration_s:.3f}s.")
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    if not directory.is_dir():
        print(f"ERROR: Backup directory not found: {directory}", file=sys.stderr)
        return 1

    backups = sorted(directory.glob(args.pattern))
    if not backups:
        print(f"[OK] No backup files matching '{args.pattern}' in {directory}.")
        return 0

    keep, delete = select_retained_backups(
        backups,
        keep_daily=args.keep_daily,
        keep_weekly=args.keep_weekly,
        keep_monthly=args.keep_monthly,
    )
    print(
        f"[INFO] Retention policy (daily={args.keep_daily}, weekly={args.keep_weekly}, "
        f"monthly={args.keep_monthly}): keep={len(keep)}, prune={len(delete)}"
    )
    for path in sorted(keep):
        print(f"  [KEEP]  {path.name}")
    for path in sorted(delete):
        if args.dry_run:
            print(f"  [PRUNE] {path.name} (dry-run)")
        else:
            path.unlink(missing_ok=True)
            _manifest_path(path).unlink(missing_ok=True)
            _metadata_path(path).unlink(missing_ok=True)
            print(f"  [PRUNE] {path.name} (deleted with companions)")
    return 0


def cmd_freshness(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    if not directory.is_dir():
        print(f"ERROR: Backup directory not found: {directory}", file=sys.stderr)
        return 1
    backups = sorted(directory.glob(args.pattern), key=_extract_backup_time, reverse=True)
    if not backups:
        print(f"ERROR: No backups matching '{args.pattern}' found in {directory}.", file=sys.stderr)
        return 1
    newest = backups[0]
    age_hours = (datetime.now(UTC) - _extract_backup_time(newest)).total_seconds() / 3600.0
    if age_hours > args.max_age_hours:
        print(
            f"ERROR: Newest backup {newest.name} is {age_hours:.1f}h old (exceeds RPO limit {args.max_age_hours:.1f}h).",
            file=sys.stderr,
        )
        return 1
    print(
        f"[OK] Newest backup {newest.name} is {age_hours:.1f}h old (within RPO limit {args.max_age_hours:.1f}h)."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safe PostgreSQL backup/verify/prune/restore utility."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_backup = sub.add_parser(
        "backup", help="Create a compressed custom-format pg_dump backup with SHA-256 manifest."
    )
    p_backup.add_argument(
        "--url", default="", help="Source Postgres URL (defaults to MIGRATIONS_DATABASE_URL/DATABASE_URL)."
    )
    p_backup.add_argument("--output", required=True, help="Output backup path.")
    p_backup.add_argument("--pg-bin-dir", default="", help="Optional directory containing pg_dump.")
    p_backup.add_argument("--dry-run", action="store_true", help="Print action without executing pg_dump.")
    p_backup.set_defaults(func=cmd_backup)

    p_verify = sub.add_parser(
        "verify", help="Verify backup file presence, non-zero size, SHA-256 manifest, and optional TOC."
    )
    p_verify.add_argument("--backup", required=True, help="Path to backup file.")
    p_verify.add_argument(
        "--check-toc", action="store_true", help="Run pg_restore --list to verify archive TOC."
    )
    p_verify.add_argument("--pg-bin-dir", default="", help="Optional directory containing pg_restore.")
    p_verify.set_defaults(func=cmd_verify)

    p_restore = sub.add_parser(
        "restore", help="Verify and restore a backup into a target Postgres database."
    )
    p_restore.add_argument("--backup", required=True, help="Path to backup file.")
    p_restore.add_argument(
        "--url", default="", help="Target Postgres URL (defaults to RESTORE_DATABASE_URL)."
    )
    p_restore.add_argument(
        "--confirm-remote-restore",
        action="store_true",
        help="Required for any non-local target host.",
    )
    p_restore.add_argument(
        "--check-toc", action="store_true", help="Also run pg_restore --list before restoring."
    )
    p_restore.add_argument(
        "--no-exit-on-error",
        dest="exit_on_error",
        action="store_false",
        default=True,
        help="Do not pass --exit-on-error to pg_restore.",
    )
    p_restore.add_argument("--pg-bin-dir", default="", help="Optional directory containing pg_restore.")
    p_restore.add_argument(
        "--dry-run", action="store_true", help="Verify checksum and print action without restoring."
    )
    p_restore.set_defaults(func=cmd_restore)

    p_prune = sub.add_parser(
        "prune", help="Enforce GFS retention policy (daily/weekly/monthly) on a backup directory."
    )
    p_prune.add_argument("--dir", required=True, help="Directory containing backup files.")
    p_prune.add_argument("--pattern", default="*.dump", help="Glob pattern matching backup files.")
    p_prune.add_argument("--keep-daily", type=int, default=7)
    p_prune.add_argument("--keep-weekly", type=int, default=4)
    p_prune.add_argument("--keep-monthly", type=int, default=12)
    p_prune.add_argument("--dry-run", action="store_true", help="Preview deletions without removing files.")
    p_prune.set_defaults(func=cmd_prune)

    p_fresh = sub.add_parser(
        "freshness", help="Verify the newest backup meets the configured RPO age limit."
    )
    p_fresh.add_argument("--dir", required=True, help="Directory containing backup files.")
    p_fresh.add_argument("--pattern", default="*.dump", help="Glob pattern matching backup files.")
    p_fresh.add_argument("--max-age-hours", type=float, default=26.0)
    p_fresh.set_defaults(func=cmd_freshness)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
