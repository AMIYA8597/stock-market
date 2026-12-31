"""Unified artifact & online-learner state storage for horizontal scaling.

Eliminates inconsistent local ``MODEL_DIR`` / ``ARTIFACT_DIR`` paths and stops
inference pods from mutating local pickle files on every prediction request:

- ``resolve_backend_data_dir()``: canonical ``backend/data`` root (replaces the
  diverging ``parents[2]`` / ``parents[3]`` / ``parents[4]`` / CWD-relative paths).
- ``ArtifactStore``: uploads/downloads model artifacts via Supabase Storage
  (shared object storage across all replicas) when ``SUPABASE_URL`` and
  ``SUPABASE_SECRET_KEY`` are configured, falling back to local disk only in
  non-production or when object storage is explicitly unavailable.
- ``OnlineStateStore``: persists small online-learner snapshots in Redis
  (base64-encoded bytes with TTL) instead of racing local ``.pkl`` writes.
"""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

from app.core.artifact_integrity import compute_bytes_sha256, verify_bytes_sha256
from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Single canonical local fallback directory: <repo>/backend/data
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parent.parent.parent
CANONICAL_DATA_DIR: Final[Path] = BACKEND_ROOT / "data"


def get_model_dir() -> Path:
    """Return the single canonical model directory, honoring ``settings.MODEL_DIR`` dynamically."""
    try:
        configured = (get_settings().MODEL_DIR or "").strip()
    except Exception:
        configured = ""
    if configured:
        candidate = Path(configured)
        return candidate.resolve() if candidate.is_absolute() else (BACKEND_ROOT / candidate).resolve()
    return CANONICAL_DATA_DIR / "models"


if TYPE_CHECKING:
    MODEL_DIR: Path
    CANONICAL_MODEL_DIR: Path

CANONICAL_ARTIFACT_DIR: Final[Path] = CANONICAL_DATA_DIR / "artifacts"
ARTIFACT_DIR: Final[Path] = CANONICAL_ARTIFACT_DIR


def __getattr__(name: str) -> Path:
    """Resolve ``MODEL_DIR`` / ``CANONICAL_MODEL_DIR`` dynamically on access."""
    if name in ("MODEL_DIR", "CANONICAL_MODEL_DIR"):
        return get_model_dir()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

DEFAULT_ARTIFACT_BUCKET: Final[str] = os.getenv("ARTIFACT_STORAGE_BUCKET", "ml-artifacts")
ONLINE_STATE_TTL_SECONDS: Final[int] = 7 * 86400  # 7 days


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_local_path(base_dir: Path, relative_name: str) -> Path:
    """Resolve *relative_name* strictly inside *base_dir* (blocks traversal)."""
    cleaned = relative_name.replace("\\", "/").lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        raise ValueError(f"Unsafe artifact key: {relative_name!r}")
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / cleaned).resolve()
    if resolved_base != candidate and resolved_base not in candidate.parents:
        raise ValueError(f"Artifact path escapes root: {relative_name!r}")
    return candidate


def _remote_storage_enabled() -> bool:
    settings = get_settings()
    return bool(
        settings.is_production
        and os.getenv("ARTIFACT_STORAGE_BACKEND", "auto").lower() in ("auto", "supabase", "remote")
        and (settings.SUPABASE_URL or "").strip()
        and (settings.SUPABASE_SECRET_KEY or "").strip()
    )


def _storage_object_url(key: str, bucket: str = DEFAULT_ARTIFACT_BUCKET) -> str:
    settings = get_settings()
    base = settings.SUPABASE_URL.rstrip("/")
    clean_key = key.replace("\\", "/").lstrip("/")
    return f"{base}/storage/v1/object/{bucket}/{clean_key}"


def _storage_headers(content_type: str | None = None) -> dict[str, str]:
    settings = get_settings()
    key = settings.SUPABASE_SECRET_KEY
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


class ArtifactStore:
    """Shared artifact store backed by Supabase Storage in prod, local disk in dev."""

    def __init__(
        self,
        *,
        bucket: str = DEFAULT_ARTIFACT_BUCKET,
        local_root: Path = CANONICAL_ARTIFACT_DIR,
    ) -> None:
        self.bucket = bucket
        self.local_root = local_root

    def _uri(self, key: str) -> str:
        clean_key = key.replace("\\", "/").lstrip("/")
        return f"supabase://{self.bucket}/{clean_key}"

    @staticmethod
    def parse_uri(uri_or_path: str) -> tuple[str, str] | None:
        """Return ``(bucket, key)`` if *uri_or_path* is a ``supabase://`` URI."""
        if uri_or_path.startswith("supabase://"):
            rest = uri_or_path[len("supabase://") :]
            if "/" in rest:
                bucket, key = rest.split("/", 1)
                return bucket, key
        return None

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> dict[str, str]:
        """Upload artifact bytes and return canonical URI/path + SHA-256 digest."""
        digest = sha256_hex(data)
        clean_key = key.replace("\\", "/").lstrip("/")

        if _remote_storage_enabled():
            from app.core.http_client import get_http_client

            client = get_http_client(timeout_seconds=30.0)
            headers = _storage_headers(content_type)
            headers["x-upsert"] = "true"
            resp = await client.post(
                _storage_object_url(clean_key, self.bucket),
                headers=headers,
                content=data,
            )
            resp.raise_for_status()
            return {"uri": self._uri(clean_key), "sha256": digest, "backend": "supabase"}

        target = _safe_local_path(self.local_root, clean_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"uri": str(target), "sha256": digest, "backend": "local"}

    async def get_bytes(self, uri_or_key: str) -> bytes | None:
        """Fetch artifact bytes from Supabase Storage URI or safe local fallback."""
        parsed = self.parse_uri(uri_or_key)
        if parsed is not None:
            bucket, key = parsed
            from app.core.http_client import get_http_client

            client = get_http_client(timeout_seconds=30.0)
            resp = await client.get(
                _storage_object_url(key, bucket),
                headers=_storage_headers(),
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.content

        candidate_path = Path(uri_or_key)
        if candidate_path.is_absolute():
            resolved = candidate_path.resolve()
            allowed_roots = (self.local_root.resolve(), CANONICAL_DATA_DIR.resolve())
            if not any(root == resolved or root in resolved.parents for root in allowed_roots):
                logger.warning("artifact_path_rejected path=%s", uri_or_key)
                return None
            target = resolved
        else:
            try:
                target = _safe_local_path(CANONICAL_DATA_DIR, uri_or_key)
            except ValueError:
                return None

        if not target.is_file():
            return None
        return target.read_bytes()

    async def exists(self, key: str) -> bool:
        data = await self.get_bytes(key)
        return data is not None


async def save_online_learner_state(symbol: str, payload: bytes) -> bool:
    """Persist online learner state and its SHA-256 digest in Redis."""
    from app.database.redis_client import get_redis_client

    try:
        redis = await get_redis_client()
        encoded = base64.b64encode(payload).decode("ascii")
        digest = compute_bytes_sha256(payload)
        key = f"nq:v1:online_learner:{symbol.upper().strip()}"
        await redis.setex(key, ONLINE_STATE_TTL_SECONDS, encoded)
        await redis.setex(f"{key}:sha256", ONLINE_STATE_TTL_SECONDS, digest)
        return True
    except Exception as exc:
        logger.debug("online_learner_redis_save_failed symbol=%s err=%s", symbol, str(exc))
        return False


async def load_online_learner_state(symbol: str) -> bytes | None:
    """Load and SHA-256 verify online learner state bytes from Redis if available.

    Raises ``ValueError`` if the SHA-256 digest check fails (or is missing when
    required in production).
    """
    from app.database.redis_client import get_redis_client

    key = f"nq:v1:online_learner:{symbol.upper().strip()}"
    try:
        redis = await get_redis_client()
        raw = await redis.get(key)
        if not raw:
            return None
        digest_raw = await redis.get(f"{key}:sha256")
    except Exception as exc:
        logger.debug("online_learner_redis_load_failed symbol=%s err=%s", symbol, str(exc))
        return None

    if isinstance(raw, bytes):
        raw = raw.decode("ascii")
    if isinstance(digest_raw, bytes):
        digest_raw = digest_raw.decode("ascii")

    try:
        payload = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise ValueError(f"Corrupt base64 online learner state in Redis for {key}") from exc

    verify_bytes_sha256(
        payload,
        digest_raw if isinstance(digest_raw, str) else None,
        label=f"redis:{key}",
    )
    return payload


def validate_artifact_path(raw_path: str | Path) -> Path | None:
    """Verify a DB-sourced local artifact path stays within canonical data dirs."""
    try:
        resolved = Path(raw_path).resolve()
    except Exception:
        return None
    allowed_roots = (CANONICAL_DATA_DIR.resolve(), get_model_dir().resolve())
    for root in allowed_roots:
        if resolved == root or root in resolved.parents:
            return resolved
    return None


def get_artifact_store(kind: str = "artifacts") -> ArtifactStore:
    root = get_model_dir() if kind == "models" else CANONICAL_ARTIFACT_DIR
    return ArtifactStore(local_root=root)


def resolve_local_artifact_dirs() -> tuple[Path, Path]:
    """Return canonical ``(MODEL_DIR, ARTIFACT_DIR)`` paths resolved dynamically."""
    return get_model_dir(), CANONICAL_ARTIFACT_DIR
