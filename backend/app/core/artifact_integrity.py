"""Integrity-verified artifact persistence helpers (CWE-502 mitigation).

Every saved model artifact writes a sidecar ``<artifact>.sha256`` manifest.
Before loading any legacy pickle/joblib artifact, ``verify_artifact_manifest``
verifies the SHA-256 digest (rejecting tampered or unverified artifacts when a
manifest is present or when ``REQUIRE_ARTIFACT_MANIFEST=1`` / production mode).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import pickle
from pathlib import Path
from typing import Any

import joblib

logger = logging.getLogger(__name__)


def compute_bytes_sha256(data: bytes) -> str:
    """Compute hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def verify_bytes_sha256(
    data: bytes,
    expected_digest: str | None,
    *,
    label: str = "blob",
    require_digest: bool | None = None,
) -> None:
    """Verify SHA-256 digest for an in-memory/Redis serialized blob.

    Raises ``ValueError`` if the digest is malformed, missing when required,
    or does not match ``data``.
    """
    if require_digest is None:
        require_digest = _default_require_manifest()
    if not expected_digest or not expected_digest.strip():
        if require_digest:
            raise ValueError(f"Missing required SHA-256 digest for {label}")
        logger.warning("blob_sha256_missing label=%s (unverified legacy blob)", label)
        return
    expected = expected_digest.strip().lower()
    if len(expected) != 64 or not all(c in "0123456789abcdef" for c in expected):
        raise ValueError(f"Malformed SHA-256 digest for {label}")
    actual = compute_bytes_sha256(data).lower()
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"SHA-256 integrity check failed for {label}: expected {expected}, got {actual}"
        )


def _default_require_manifest() -> bool:
    """Determine whether SHA-256 manifests are required by default.

    Defaults to True whenever ``settings.is_production`` is True unless
    explicitly overridden via ``REQUIRE_ARTIFACT_MANIFEST``.
    """
    raw = os.getenv("REQUIRE_ARTIFACT_MANIFEST", "").strip().lower()
    if raw:
        return raw in {"1", "true", "yes"}
    try:
        from app.core.config import get_settings

        return bool(get_settings().is_production)
    except Exception:
        return False


def compute_file_sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_path_for(path: Path | str) -> Path:
    p = Path(path)
    return p.with_name(f"{p.name}.sha256")


def write_artifact_manifest(path: Path | str) -> str:
    """Write a ``<file>.sha256`` sidecar manifest for *path* and return the digest."""
    digest = compute_file_sha256(path)
    manifest = manifest_path_for(path)
    manifest.write_text(f"{digest}  {Path(path).name}\n", encoding="utf-8")
    return digest


def verify_artifact_manifest(path: Path | str, *, require_manifest: bool | None = None) -> None:
    """Verify SHA-256 manifest for *path*.

    - If ``<path>.sha256`` exists, its digest MUST match or ``ValueError`` is raised.
    - If ``<path>.sha256`` is missing and ``require_manifest`` is True (or
      ``REQUIRE_ARTIFACT_MANIFEST=1`` in env), ``ValueError`` is raised.
    """
    p = Path(path)
    manifest = manifest_path_for(p)
    if require_manifest is None:
        require_manifest = _default_require_manifest()
    if not manifest.is_file():
        if require_manifest:
            raise ValueError(f"Missing required SHA-256 manifest for artifact: {p}")
        logger.warning("artifact_manifest_missing path=%s (unverified legacy artifact)", p)
        return
    raw_manifest = manifest.read_text(encoding="utf-8").strip()
    if not raw_manifest:
        raise ValueError(f"Empty SHA-256 manifest for artifact: {p}")
    first_line = raw_manifest.splitlines()[0].strip()
    parts = first_line.split()
    if not parts:
        raise ValueError(f"Malformed SHA-256 manifest for artifact: {p}")
    expected = parts[0].lower()
    if len(expected) != 64 or not all(c in "0123456789abcdef" for c in expected):
        raise ValueError(f"Malformed SHA-256 manifest digest for artifact: {p}")
    actual = compute_file_sha256(p).lower()
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"SHA-256 integrity check failed for artifact {p}: expected {expected}, got {actual}"
        )


def safe_torch_load(path: Path | str, *, map_location: str = "cpu") -> Any:
    """Load PyTorch tensors/state dicts safely with ``weights_only=True``."""
    import torch

    verify_artifact_manifest(path)
    return torch.load(path, map_location=map_location, weights_only=True)


def safe_joblib_load(path: Path | str) -> Any:
    """Load a joblib artifact only after verifying its SHA-256 manifest."""
    verify_artifact_manifest(path)
    return joblib.load(path)


def safe_pickle_load(path: Path | str) -> Any:
    """Load a legacy pickle artifact only after verifying its SHA-256 manifest."""
    verify_artifact_manifest(path)
    with open(path, "rb") as f:
        return pickle.load(f)  # nosec B301


def safe_joblib_dump(obj: Any, path: Path | str) -> str:
    """Persist via joblib and write a matching SHA-256 sidecar manifest."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(obj, p)
    return write_artifact_manifest(p)


def safe_pickle_dump(obj: Any, path: Path | str) -> str:
    """Persist via pickle and write a matching SHA-256 sidecar manifest."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        pickle.dump(obj, f)
    return write_artifact_manifest(p)
