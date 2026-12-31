"""Unit tests verifying enforced pagination and max page sizes across API routes."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.dependencies import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, PaginationParams
from app.main import app


def test_pagination_params_enforces_bounds() -> None:
    default = PaginationParams()
    assert default.skip == 0
    assert default.offset == 0
    assert default.limit == DEFAULT_PAGE_SIZE

    clamped_high = PaginationParams(skip=-10, limit=50_000)
    assert clamped_high.skip == 0
    assert clamped_high.limit == MAX_PAGE_SIZE

    clamped_low = PaginationParams(skip=5, limit=0)
    assert clamped_low.skip == 5
    assert clamped_low.offset == 5
    assert clamped_low.limit == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "too_large"),
    [
        ("/api/v1/market/universe?limit=201", True),
        ("/api/v1/market/universe?limit=0", True),
        ("/api/v1/market/universe?offset=-1", True),
        ("/api/v1/blog/posts?limit=101", True),
        ("/api/v1/blog/posts?limit=0", True),
        ("/api/v1/blog/posts?offset=-5", True),
        ("/api/v1/news/RELIANCE?limit=101", True),
        ("/api/v1/news/RELIANCE?limit=0", True),
    ],
)
async def test_public_list_endpoints_reject_out_of_bounds_pagination(
    path: str, too_large: bool
) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)
    assert (response.status_code in (400, 422)) is too_large


@pytest.mark.asyncio
async def test_admin_and_journal_and_alerts_openapi_schemas_expose_pagination_bounds() -> None:
    schema = app.openapi()
    expected = {
        "/api/v1/admin/users": (100, True),
        "/api/v1/admin/content": (100, True),
        "/api/v1/alerts": (100, True),
        "/api/v1/alerts/history": (100, True),
        "/api/v1/journal": (100, True),
        "/api/v1/payments/history": (100, True),
        "/api/v1/trading/audit-log": (100, True),
        "/api/v1/notifications": (100, True),
        "/api/v1/news/{symbol}": (100, True),
        "/api/v1/blog/posts": (100, True),
        "/api/v1/market/universe": (100, True),
        "/api/v1/organizations": (100, True),
        "/api/v1/organizations/{org_id}/members": (100, True),
        "/api/v1/organizations/{org_id}/invitations": (100, True),
        "/api/v1/organizations/{org_id}/api-keys": (100, True),
    }
    for route, (max_limit, needs_offset) in expected.items():
        params = schema["paths"][route]["get"]["parameters"]
        by_name = {p["name"]: p["schema"] for p in params}
        assert "limit" in by_name, f"{route} missing limit param"
        assert by_name["limit"].get("minimum") == 1, f"{route} limit missing minimum=1"
        assert by_name["limit"].get("maximum") == max_limit, f"{route} limit max mismatch"
        if needs_offset:
            assert "offset" in by_name, f"{route} missing offset param"
            assert by_name["offset"].get("minimum") == 0, f"{route} offset missing minimum=0"
