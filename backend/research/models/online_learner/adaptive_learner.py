"""Online Adaptive Learner — Incremental model updates using River."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import river
from river import compose, linear_model, preprocessing

logger = logging.getLogger(__name__)


class OnlineAdaptiveLearner:
    """Incremental learner using a River pipeline of StandardScaler and Logistic Regression."""

    def __init__(self) -> None:
        self.model = compose.Pipeline(
            preprocessing.StandardScaler(),
            linear_model.LogisticRegression(optimizer=river.optim.SGD(0.01)),
        )
        self.features = [
            "ret_1d",
            "ret_5d",
            "ret_21d",
            "momentum_63d",
            "RSI_14",
            "MACDh_12_26_9",
            "BBP_20_2.0",
            "ATRr_14",
            "ADX_14",
            "realized_vol_21d",
            "yang_zhang_vol_21d",
            "dist_52w_high",
            "dist_52w_low",
            "drawdown",
            "range_pct",
            "close_to_open",
        ]

    def update(self, x_dict: dict[str, float], y: int) -> None:
        """Update the model with a single observation incrementally."""
        x_clean = {f: float(x_dict.get(f, 0.0)) for f in self.features}
        # River classification target is expected to be boolean
        self.model.learn_one(x_clean, bool(y))

    def predict_proba(self, x_dict: dict[str, float]) -> float:
        """Predict the probability of upward movement (Class 1)."""
        x_clean = {f: float(x_dict.get(f, 0.0)) for f in self.features}
        res = self.model.predict_proba_one(x_clean)
        # res behaves like a dictionary/Counter of {True: p_true, False: p_false}
        return float(res.get(True, 0.5))

    def save(self, path: Path | str) -> None:
        """Save the online learner to disk with SHA-256 manifest."""
        from app.core.artifact_integrity import safe_pickle_dump

        os.makedirs(os.path.dirname(path), exist_ok=True)
        safe_pickle_dump(self, path)

    @classmethod
    def load(cls, path: Path | str) -> OnlineAdaptiveLearner:
        """Load the online learner from disk after SHA-256 verification."""
        from app.core.artifact_integrity import safe_pickle_load

        if not os.path.exists(path):
            return cls()
        try:
            return safe_pickle_load(path)
        except ValueError:
            raise
        except Exception as e:
            logger.error(f"Failed to load OnlineAdaptiveLearner from {path}: {e}")
            return cls()

    def to_bytes_with_sha256(self) -> tuple[bytes, str]:
        """Serialize learner state and return ``(payload_bytes, sha256_hex)``."""
        import pickle

        from app.core.artifact_integrity import compute_bytes_sha256

        payload = pickle.dumps(self)
        return payload, compute_bytes_sha256(payload)

    @classmethod
    def from_bytes_verified(
        cls,
        payload: bytes,
        expected_sha256: str | None,
        *,
        label: str = "online_learner_blob",
    ) -> OnlineAdaptiveLearner:
        """Deserialize learner state only after SHA-256 integrity verification."""
        import pickle

        from app.core.artifact_integrity import verify_bytes_sha256

        verify_bytes_sha256(payload, expected_sha256, label=label)
        obj = pickle.loads(payload)  # nosec B301 - verified via SHA-256 above
        if not isinstance(obj, cls):
            raise ValueError(f"Unexpected online learner payload type for {label}")
        return obj

    async def save_to_redis(self, symbol: str) -> bool:
        """Persist serialized learner state and its SHA-256 digest to Redis."""
        from app.core.artifact_store import save_online_learner_state

        payload, _digest = self.to_bytes_with_sha256()
        return await save_online_learner_state(symbol, payload)

    @classmethod
    async def load_from_redis(cls, symbol: str) -> OnlineAdaptiveLearner | None:
        """Load and SHA-256 verify learner state from Redis."""
        import pickle

        from app.core.artifact_store import load_online_learner_state

        # load_online_learner_state verifies SHA-256 digest and raises ValueError on tamper.
        payload = await load_online_learner_state(symbol)
        if payload is None:
            return None
        obj = pickle.loads(payload)  # nosec B301 - verified via SHA-256 in load_online_learner_state
        if not isinstance(obj, cls):
            raise ValueError(f"Unexpected online learner payload type for redis:{symbol}")
        return obj
