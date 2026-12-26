"""Expiration and Requires approval, chosen for each invite (0.9.0)."""

import json
import sqlite3
import time

import pytest

from gss import config
from gss.admin_app import create_admin_app
from gss.config import load_settings
from gss.friends import Friends
from gss.public_app import create_public_app
from gss.store import Store

from .conftest import make_settings


@pytest.fixture
async def admin(aiohttp_client, tmp_path, store, relay, clock):
    friends = Friends(store, clock=clock, art_folder=tmp_path / "art")
    return await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, clock, friends=friends))


async def test_defaults(admin, clock):
    invite = (await (await admin.post("/api/invites", json={"label": "Sam"})).json())["invite"]
    assert invite["expires_at"] == clock() + 24 * 3600
    assert invite["needs_approval"] is False


async def test_each_invite_keeps_its_own_choice(aiohttp_client, admin, store, relay, clock):
    codes = {}
    for name, needs_approval in (("ask", True), ("trust", False)):
        body = await (await admin.post("/api/invites", json={
            "label": name, "hours": 2, "needs_approval": needs_approval})).json()
        assert body["invite"]["expires_at"] == clock() + 2 * 3600
        codes[name] = body["code"]
    status = await (await admin.get("/api/status")).json()
    assert {i["label"]: i["needs_approval"] for i in status["invites"]} == {"ask": True, "trust": False}
    assert "invite_hours" not in status["server"] and "approve_new_devices" not in status["server"]

    public = await aiohttp_client(create_public_app(store, relay, clock=clock))
    for name, approved in (("ask", False), ("trust", True)):
        resp = await public.post("/api/v1/pair", json={"code": codes[name], "device": {"profile": name}})
        assert (await resp.json())["device"]["approved"] is approved


async def test_an_expired_invite_is_refused(aiohttp_client, admin, store, relay, clock):
    code = (await (await admin.post("/api/invites", json={"hours": 1})).json())["code"]
    clock.now += 3601
    public = await aiohttp_client(create_public_app(store, relay, clock=clock))
    resp = await public.post("/api/v1/pair", json={"code": code, "device": {"profile": "sam"}})
    assert (await resp.json())["error"] == "invalid_code"


@pytest.mark.parametrize("path", ["/api/invites", "/api/friends/invites"])
async def test_expiration_limits(admin, store, clock, path):
    for hours in (1, 168):
        resp = await admin.post(path, json={"hours": hours})
        assert resp.status == 200
        assert (await resp.json())["invite"]["expires_at"] == clock() + hours * 3600
    before = len(store.active_invites(clock())) + len(store.active_friend_invites(clock()))
    # null is what the web UI sends for an empty field.
    for hours in (0, -1, 169, 1.5, "24", True, None):
        resp = await admin.post(path, json={"hours": hours})
        assert resp.status == 400 and "1 to 168" in (await resp.json())["error"], hours
    assert len(store.active_invites(clock())) + len(store.active_friend_invites(clock())) == before


async def test_open_invites_from_before_the_update_need_approval(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE invites (id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, device_id TEXT, profile TEXT,
            player TEXT, new_player INTEGER NOT NULL DEFAULT 0);
        INSERT INTO invites (id, code_hash, label, created_at, expires_at) VALUES ('i', 'c', 'Old', 1, 9e12);
    """)
    db.commit()
    db.close()
    store = Store(path)
    try:
        store.create_invite("New", 24, time.time())
        assert {i.label: i.needs_approval for i in store.active_invites(time.time())} == {"Old": True, "New": False}
    finally:
        store.close()


async def test_removed_options_are_ignored(tmp_path, monkeypatch):
    """Options saved by 0.8.0 don't stop the Server from starting."""
    async def fake_mqtt(token):
        return config.MqttSettings(host="core-mosquitto")

    monkeypatch.setattr(config, "_supervisor_mqtt", fake_mqtt)
    (tmp_path / "options.json").write_text(json.dumps({"invite_hours": 48, "approve_new_devices": True}))
    assert (await load_settings({"SUPERVISOR_TOKEN": "t", "GSS_DATA_DIR": str(tmp_path)})).mode == "app"
    env = {"MQTT_HOST": "x", "GSS_DATA_DIR": str(tmp_path / "none"), "INVITE_HOURS": "48", "APPROVE_NEW_DEVICES": "true"}
    assert (await load_settings(env)).mode == "standalone"


# --- Requires approval, changed after the invite was created (0.9.1) ---------

async def test_approval_can_be_changed_until_the_invite_is_used(aiohttp_client, admin, store, relay, clock):
    public = await aiohttp_client(create_public_app(store, relay, clock=clock))
    for name, choices in (("ask", [True]), ("trust", [True, False])):
        made = await (await admin.post("/api/invites", json={"label": name})).json()
        path = f"/api/invites/{made['invite']['id']}/approval"
        for choice in choices:
            resp = await admin.post(path, json={"needs_approval": choice})
            assert resp.status == 200
            invites = {i["label"]: i["needs_approval"] for i in (await resp.json())["invites"]}
            assert invites[name] is choice
        resp = await public.post("/api/v1/pair", json={"code": made["code"], "device": {"profile": name}})
        assert (await resp.json())["device"]["approved"] is (not choices[-1])
        # Too late now, and the paired device keeps its approval.
        resp = await admin.post(path, json={"needs_approval": not choices[-1]})
        assert resp.status == 409
    assert {d.profile: d.approved for d in store.devices()} == {"ask": False, "trust": True}


async def test_approval_refusals(admin, store, clock):
    invite, _ = store.create_invite("Sam", 1, clock())
    path = f"/api/invites/{invite.id}/approval"
    for body in ({}, {"needs_approval": "yes"}, {"needs_approval": 1}):
        assert (await admin.post(path, json=body)).status == 400
    assert (await admin.post("/api/invites/nope/approval", json={"needs_approval": True})).status == 409
    clock.now += 3601
    assert (await admin.post(path, json={"needs_approval": True})).status == 409


async def test_approval_selected_while_a_device_is_pairing(aiohttp_client, admin, store, relay, clock, monkeypatch):
    """The Server asks Home Assistant about the sensor before it pairs a
    device. A choice made during that wait counts."""
    made = await (await admin.post("/api/invites", json={"label": "Sam"})).json()

    async def owner_decides(_profile):
        store.set_invite_approval(made["invite"]["id"], True, clock())
        return False

    monkeypatch.setattr(relay, "sensor_exists", owner_decides)
    public = await aiohttp_client(create_public_app(store, relay, clock=clock))
    resp = await public.post("/api/v1/pair", json={"code": made["code"], "device": {"profile": "sam"}})
    assert (await resp.json())["device"]["approved"] is False
