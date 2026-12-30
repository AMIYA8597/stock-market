"""Integrity-verified artifact persistence helpers (CWE-502 mitigation).

Every saved model artifact writes a sidecar ``<artifact>.sha256`` manifest.
Before loading any legacy pickle/joblib artifact, ``verify_artifact_manifest``
verifies the SHA-256 digest (rejecting tampered or unverified artifacts when a
manifest is present or when ``REQUIRE_ARTIFACT_MANIFEST=1`` / production mode).
"""

from __future__ import annotations

import hashlib
import logging
import os
import pickle
from pathlib import Path
from typing import Any

import joblib

logger = logging.getLogger(__name__)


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
        require_manifest = os.getenv("REQUIRE_ARTIFACT_MANIFEST", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
    if not manifest.is_file():
        if require_manifest:
            raise ValueError(f"Missing required SHA-256 manifest for artifact: {p}")
        logger.warning("artifact_manifest_missing path=%s (unverified legacy artifact)", p)
        return
    expected = manifest.read_text(encoding="utf-8").strip().split()[0].lower()
    actual = compute_file_sha256(p).lower()
    if actual != expected:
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
