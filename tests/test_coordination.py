import json
from unittest.mock import AsyncMock, patch

import pytest

from beads_village.tools import coordination as co


def _status(claims):
    return {"schema_version": "br.coordination.v1", "claims": claims}


def _claim(iid, cls, allowed, assignee="old-agent"):
    return {
        "issue": {"id": iid, "title": "T"},
        "assessment": {
            "assignee": assignee,
            "classification": cls,
            "updated_age_minutes": 600,
            "updated_at": "2026-11-29T04:00:00Z",
            "reservation": {"state": "no_reservation"},
        },
        "reclaim_allowed_by_policy": allowed,
    }


def _patches(fake):
    return [
        patch.object(co, "br", side_effect=fake),
        patch.object(co, "send_msg", new_callable=AsyncMock),
        patch.object(co, "get_registry"),
        patch.object(co, "get_active_reservations", return_value=[]),
    ]


async def _run(args, fake):
    ps = _patches(fake)
    for p in ps:
        p.start()
    try:
        return json.loads(await co.tool_reclaim(args))
    finally:
        for p in ps:
            p.stop()


@pytest.mark.asyncio
async def test_list_reports_reclaimable():
    async def fake(*a, **kw):
        assert a[:2] == ("coordination", "status")
        assert "--reservations" in a and "--agents" in a
        return _status([_claim("x-1", "abandoned_likely", True), _claim("x-2", "fresh", False)])

    r = await _run({}, fake)
    assert r["reclaimable"] == ["x-1"]
    assert len(r["claims"]) == 2


@pytest.mark.asyncio
async def test_reclaim_refuses_fresh_claim():
    calls = []

    async def fake(*a, **kw):
        calls.append(a)
        return _status([_claim("x-2", "fresh", False)])

    r = await _run({"id": "x-2"}, fake)
    assert r["ok"] == 0
    assert not any(c[1] == "reclaim" for c in calls)


@pytest.mark.asyncio
async def test_reclaim_passes_guards():
    calls = []

    async def fake(*a, **kw):
        calls.append(a)
        if a[1] == "status":
            return _status([_claim("x-1", "abandoned_likely", True)])
        return [{"id": "x-1", "assignee": "me"}]

    r = await _run({"id": "x-1"}, fake)
    assert r["ok"] == 1 and r["from"] == "old-agent"
    rc = next(c for c in calls if c[1] == "reclaim")
    assert rc[rc.index("--expected-assignee") + 1] == "old-agent"
    assert rc[rc.index("--if-unchanged") + 1] == "2026-11-29T04:00:00Z"


def test_reservation_snapshot_shape():
    rows = [{"agent": "a1", "path": "src/**", "mode": "exclusive", "reason": "x-1",
             "expires": "2030-01-01T00:00:00"}]
    with patch.object(co, "get_active_reservations", return_value=rows):
        snap = co._reservation_snapshot()
    assert snap[0]["holder"] == "a1"
    assert snap[0]["path_pattern"] == "src/**"
    assert snap[0]["exclusive"] is True
    assert snap[0]["expires_ts"].endswith("+00:00")
