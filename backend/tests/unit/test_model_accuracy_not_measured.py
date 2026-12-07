"""/monitor/model-accuracy must not report a fabricated 0.0 ensemble accuracy.

Production 2026-12-07: with no completed ensemble backtest the API returned
benchmark_ensemble_accuracy=0.0 and the Model Monitor showed "Ensemble 21D
accuracy 0.000", "P50 RMSE 0.000", "Winkler coverage 0.000" - numbers that
were never measured.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.v1 import models as models_api


@pytest.mark.asyncio
async def test_no_backtest_means_null_not_zero():
    db = MagicMock()
    no_job = MagicMock()
    no_job.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=no_job)

    with (
        patch.object(models_api, "_load_backtest_metrics", AsyncMock(return_value={})),
        patch.object(models_api, "_query_model_metrics", AsyncMock(return_value=None)),
    ):
        res = await models_api.get_model_accuracy(db=db)

    assert res.models == []
    assert res.benchmark_ensemble_accuracy is None
    assert res.model_dump(mode="json")["benchmark_ensemble_accuracy"] is None
