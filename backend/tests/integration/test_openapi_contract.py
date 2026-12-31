"""OpenAPI schema drift detection test.

Fails loudly if the live FastAPI OpenAPI schema diverges from the committed
``backend/openapi.json`` snapshot instead of silently overwriting it.
To intentionally update the snapshot after an approved API change:
    cd backend && python -c "import json; from app.main import app; open('openapi.json','w').write(json.dumps(app.openapi(), indent=2))"
"""

from __future__ import annotations

import json
from pathlib import Path

OPENAPI_PATH = Path(__file__).resolve().parents[2] / "openapi.json"


def _summarize_drift(expected: dict, actual: dict) -> list[str]:
    diffs: list[str] = []
    exp_paths = set(expected.get("paths", {}).keys())
    act_paths = set(actual.get("paths", {}).keys())
    added = sorted(act_paths - exp_paths)
    removed = sorted(exp_paths - act_paths)
    if added:
        diffs.append(f"Added paths ({len(added)}): {added[:10]}")
    if removed:
        diffs.append(f"Removed paths ({len(removed)}): {removed[:10]}")
    for path in sorted(exp_paths & act_paths):
        if expected["paths"][path] != actual["paths"][path]:
            diffs.append(f"Changed path contract: {path}")
            if len(diffs) >= 15:
                break
    exp_schemas = set(expected.get("components", {}).get("schemas", {}).keys())
    act_schemas = set(actual.get("components", {}).get("schemas", {}).keys())
    if exp_schemas != act_schemas:
        diffs.append(
            f"Schema delta: added={sorted(act_schemas - exp_schemas)[:10]}, "
            f"removed={sorted(exp_schemas - act_schemas)[:10]}"
        )
    return diffs


def test_openapi_schema_matches_snapshot() -> None:
    """Assert live FastAPI OpenAPI schema equals committed backend/openapi.json."""
    from app.main import app

    assert OPENAPI_PATH.is_file(), f"Missing committed OpenAPI snapshot: {OPENAPI_PATH}"
    expected = json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))
    actual = app.openapi()

    assert "openapi" in actual
    assert "info" in actual
    assert "paths" in actual

    if expected != actual:
        summary = "\n".join(_summarize_drift(expected, actual))
        raise AssertionError(
            "OpenAPI contract drift detected against backend/openapi.json!\n"
            f"{summary}\n"
            "If this API change is intentional, regenerate backend/openapi.json and commit it."
        )
