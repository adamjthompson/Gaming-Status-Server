"""0.3.0: Pause and Resume a device without a new invite, and the automatic
removal of devices revoked more than 30 days ago."""

import pytest
from aiohttp import WSMsgType

from gss.admin_app import create_admin_app
from gss.public_app import create_public_app
from gss.ratelimit import FailureLimiter
from gss.relay import CLOSE_PAUSED
from gss.store import REVOKED_KEEP_SECONDS, Store

from .conftest import eventually, make_settings
from .test_public_app import connect, pair


@pytest.fixture
async def client(aiohttp_client, store, relay, clock):
    return await aiohttp_client(create_public_app(store, relay, lambda: False, FailureLimiter(), clock))


@pytest.fixture
async def admin(aiohttp_client, tmp_path, store, relay, clock):
    return await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, clock))


def device_id(store, profile="bob"):
    return [d for d in store.devices() if d.profile == profile][0].id


async def test_pause_disconnects_and_resume_lets_it_back(client, admin, store, broker, clock):
    paired = await pair(client, store, clock)
    ws, welcome = await connect(client, paired["token"])
    assert welcome["type"] == "welcome"

    status = await (await admin.post(f"/api/devices/{device_id(store)}/pause", json={})).json()
    assert status["devices"][0]["paused"] is True
    closing = await ws.receive()
    assert closing.type in (WSMsgType.CLOSE, WSMsgType.CLOSED) and ws.close_code == CLOSE_PAUSED
    # Paused counts as gone: the will (Offline) is published.
    await eventually(lambda: broker.sessions[0].closed_with is True)

    ws, reply = await connect(client, paired["token"])
    assert reply["type"] == "error" and reply["code"] == "paused" and "resume" in reply["message"]
    await ws.receive()
    assert ws.close_code == CLOSE_PAUSED

    status = await (await admin.post(f"/api/devices/{device_id(store)}/resume", json={})).json()
    assert status["devices"][0]["paused"] is False
    ws, welcome = await connect(client, paired["token"])      # same key, no new invite
    assert welcome["type"] == "welcome"
    await ws.close()


async def test_pause_keeps_the_name(client, store, clock):
    await pair(client, store, clock)
    assert store.pause(device_id(store), clock())
    _, code = store.create_invite("Another", 24, clock())
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
    assert resp.status == 409 and (await resp.json())["error"] == "profile_in_use"


async def test_only_approved_devices_pause(admin, store, clock):
    _, code = store.create_invite("Bob", 24, clock())
    device, _ = store.redeem(code, {"profile": "bob"}, True, clock())     # waiting for approval
    resp = await admin.post(f"/api/devices/{device.id}/pause", json={})
    assert resp.status == 400
    store.approve(device.id)
    assert store.pause(device.id, clock())
    assert not store.pause(device.id, clock())                          # already paused
    store.revoke(device.id, clock())
    assert not store.resume(device.id)                                  # revoked stays revoked
    assert store.devices()[0].revoked


async def test_status_lists_paused_and_revoked_time(admin, store, clock):
    _, code = store.create_invite("Bob", 24, clock())
    device, _ = store.redeem(code, {"profile": "bob"}, False, clock())
    status = await (await admin.get("/api/status")).json()
    assert status["devices"][0]["paused"] is False and status["devices"][0]["revoked_at"] is None
    store.revoke(device.id, clock())
    status = await (await admin.get("/api/status")).json()
    assert status["devices"][0]["revoked_at"] == clock()


def test_old_revoked_devices_are_removed(store, clock):
    now = clock()
    ids = {}
    for name in ("old", "recent", "active"):
        _, code = store.create_invite(name, 24, now)
        device, _ = store.redeem(code, {"profile": name}, False, now)
        ids[name] = device.id
    store.revoke(ids["old"], now - REVOKED_KEEP_SECONDS - 60)
    store.revoke(ids["recent"], now - REVOKED_KEEP_SECONDS + 60)
    store.record_retained(ids["old"], "gaming_status_agent/old/x", 10)

    assert store.remove_old_revoked(now) == 1
    assert sorted(d.profile for d in store.devices()) == ["active", "recent"]
    assert store.retained_usage(ids["old"]) == (0, 0)
    assert store.remove_old_revoked(now) == 0


def test_upgrade_adds_paused(tmp_path, clock):
    import sqlite3
    path = tmp_path / "server.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE devices (id TEXT PRIMARY KEY, label TEXT NOT NULL, profile TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, agent TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, last_seen REAL, approved INTEGER NOT NULL, revoked_at REAL, invite_id TEXT,
            takes_over INTEGER NOT NULL DEFAULT 0);
        INSERT INTO devices (id, label, profile, token_hash, created_at, approved) VALUES ('d1', 'Old', 'old', 'h', 1, 1);
    """)
    db.commit()
    db.close()
    s = Store(path)
    try:
        assert s.devices()[0].paused is False
        assert s.pause("d1", clock()) and s.devices()[0].paused
    finally:
        s.close()
