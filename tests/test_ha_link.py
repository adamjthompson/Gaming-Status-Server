"""The Server's messages to Gaming Status: approvals and player assignments."""

import asyncio
import json

import pytest

from gss.admin_app import create_admin_app
from gss.ha_link import (
    ASSIGN_PREFIX,
    AVAILABILITY_TOPIC,
    DISCOVERY_TOPIC,
    PLAYERS_TOPIC,
    STATE_TOPIC,
    HomeAssistantLink,
    parse_players,
)
from gss.public_app import create_public_app
from gss.store import Store

from .conftest import eventually, make_settings


def published(broker, topic):
    return [json.loads(p) if p else p for t, p, _ in broker.published if t == topic]


async def no_sleep(_seconds):
    await asyncio.sleep(0)


@pytest.fixture
async def link(broker, store):
    link = HomeAssistantLink(broker, store, sleep=no_sleep)
    link.start()
    await eventually(lambda: link.connected)
    yield link
    await link.close()


def pair(store, clock, label, profile, approve_required=False, player="", new_player=False):
    _, code = store.create_invite(label, 24, clock(), player=player, new_player=new_player)
    device, _ = store.redeem(code, {"name": label, "profile": profile}, approve_required, clock())
    return device


async def test_announces_itself(link, broker):
    config = published(broker, DISCOVERY_TOPIC)[0]
    assert config["unique_id"] == "gaming_status_server_waiting_for_approval"
    assert config["state_topic"] == STATE_TOPIC
    assert config["availability_topic"] == AVAILABILITY_TOPIC
    assert (AVAILABILITY_TOPIC, b"online", True) in broker.published
    assert published(broker, STATE_TOPIC)[-1]["waiting"] == []
    assert PLAYERS_TOPIC in broker.sessions[-1].subscriptions
    assert broker.sessions[-1].will.topic == AVAILABILITY_TOPIC


async def test_lists_devices_waiting_for_approval(link, broker, store, clock):
    device = pair(store, clock, "Sam's laptop", "sam_laptop", approve_required=True)
    link.changed()
    await eventually(lambda: published(broker, STATE_TOPIC)[-1]["waiting"])
    waiting = published(broker, STATE_TOPIC)[-1]["waiting"]
    assert waiting == [{"id": device.id, "label": "Sam's laptop", "profile": "sam_laptop", "takes_over": False}]
    count = len(published(broker, STATE_TOPIC))
    store.approve(device.id)
    link.changed()
    await eventually(lambda: published(broker, STATE_TOPIC)[-1]["waiting"] == [])
    # Only published when it changes.
    link.changed()
    await asyncio.sleep(0.05)
    assert len(published(broker, STATE_TOPIC)) == count + 1


async def test_assignment_waits_for_approval_and_is_sent_once(link, broker, store, clock):
    device = pair(store, clock, "Sam's laptop", "sam_laptop", approve_required=True, player="Sam")
    link.changed()
    await asyncio.sleep(0.05)
    assert published(broker, ASSIGN_PREFIX + "sam_laptop") == []
    store.approve(device.id)
    link.changed()
    await eventually(lambda: published(broker, ASSIGN_PREFIX + "sam_laptop"))
    assert published(broker, ASSIGN_PREFIX + "sam_laptop") == [{
        "sensor_unique_id": "gsa_sam_laptop", "sensor": "sensor.gsa_sam_laptop",
        "player": "Sam", "new_player": False,
    }]
    assert store.pending_assignments() == []
    link.changed()
    await asyncio.sleep(0.05)
    assert len(published(broker, ASSIGN_PREFIX + "sam_laptop")) == 1


async def test_new_player_assignment(link, broker, store, clock):
    pair(store, clock, "Jo's PC", "jo_pc", player="Jo", new_player=True)
    link.changed()
    await eventually(lambda: published(broker, ASSIGN_PREFIX + "jo_pc"))
    assert published(broker, ASSIGN_PREFIX + "jo_pc")[0]["new_player"] is True


async def test_revoked_before_approval_is_never_assigned(link, broker, store, clock):
    device = pair(store, clock, "Someone", "someone", approve_required=True, player="Sam")
    store.revoke(device.id, clock())
    store.approve(device.id)
    link.changed()
    await asyncio.sleep(0.05)
    assert published(broker, ASSIGN_PREFIX + "someone") == []


async def test_reads_gaming_status_players(link, broker):
    session = broker.sessions[-1]
    assert link.players is None
    await session.inbox.put((PLAYERS_TOPIC, json.dumps({"players": ["sam", "Adam", "Adam", " "]}).encode(), True))
    await eventually(lambda: link.players == ["Adam", "sam"])
    # Something that isn't a player list is ignored.
    await session.inbox.put((PLAYERS_TOPIC, b"", True))
    await session.inbox.put((PLAYERS_TOPIC, b"nonsense", True))
    await asyncio.sleep(0.05)
    assert link.players == ["Adam", "sam"]


def test_parse_players():
    assert parse_players(b'{"players": ["B", "a"]}') == ["a", "B"]
    assert parse_players(b'{"players": []}') == []
    assert parse_players(b'["a"]') is None
    assert parse_players(b"\xff") is None
    assert parse_players(json.dumps({"players": ["x" * 100]}).encode()) == ["x" * 60]


async def test_reconnects_and_republishes(broker, store, clock):
    broker.down = True
    link = HomeAssistantLink(broker, store, sleep=no_sleep)
    link.start()
    await asyncio.sleep(0.05)
    assert not link.connected
    pair(store, clock, "Sam's laptop", "sam_laptop", player="Sam")
    broker.down = False
    await eventually(lambda: link.connected)
    await eventually(lambda: published(broker, ASSIGN_PREFIX + "sam_laptop"))
    await link.close()
    # Closing says offline.
    assert broker.published[-1] == (AVAILABILITY_TOPIC, b"offline", True)


async def test_invites_carry_the_player(aiohttp_client, tmp_path, store, relay, link, broker):
    admin = await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, link=link))
    status = await (await admin.get("/api/status")).json()
    assert status["players"] is None
    link.players = ["Adam", "Sam"]
    status = await (await admin.get("/api/status")).json()
    assert status["players"] == ["Adam", "Sam"]
    body = await (await admin.post("/api/invites", json={"label": "Sam's laptop", "player": "Sam"})).json()
    assert body["invite"]["player"] == "Sam" and body["invite"]["new_player"] is False
    body = await (await admin.post("/api/invites", json={"label": "Jo's PC", "player": "Jo", "new_player": True})).json()
    assert body["invite"]["new_player"] is True
    # new_player without a player means nothing.
    body = await (await admin.post("/api/invites", json={"label": "X", "new_player": True})).json()
    assert body["invite"]["player"] is None and body["invite"]["new_player"] is False
    invites = (await (await admin.get("/api/status")).json())["invites"]
    assert {i["label"]: (i["player"], i["new_player"]) for i in invites} == {
        "Sam's laptop": ("Sam", False), "Jo's PC": ("Jo", True), "X": (None, False),
    }


async def test_pairing_tells_the_link(aiohttp_client, store, relay, clock):
    calls = []
    client = await aiohttp_client(create_public_app(store, relay, lambda: False, clock=clock,
                                                    on_paired=lambda: calls.append(1)))
    _, code = store.create_invite("Bob", 24, clock())
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"name": "Bob", "profile": "bob"}})
    assert resp.status == 200
    assert calls == [1]
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"name": "Bob", "profile": "bob"}})
    assert calls == [1]


def test_older_database_gains_player_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE invites (id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, device_id TEXT, profile TEXT);
        CREATE TABLE devices (id TEXT PRIMARY KEY, label TEXT NOT NULL, profile TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, agent TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, last_seen REAL, approved INTEGER NOT NULL, revoked_at REAL, invite_id TEXT,
            takes_over INTEGER NOT NULL DEFAULT 0, paused_at REAL);
        INSERT INTO devices (id, label, profile, token_hash, created_at, approved) VALUES ('d', 'Old', 'old', 'h', 1, 1);
    """)
    db.close()
    store = Store(path)
    assert store.devices()[0].player is None
    assert store.pending_assignments() == []
    store.close()


async def test_close_doesnt_wait_for_a_silent_broker(broker, store, monkeypatch):
    import gss.ha_link as ha_link

    monkeypatch.setattr(ha_link, "CLOSE_TIMEOUT", 0.1)
    link = HomeAssistantLink(broker, store, sleep=no_sleep)
    link.start()
    await eventually(lambda: link.connected)

    async def hang(publish_will):
        await asyncio.sleep(60)

    link._session.close = hang
    started = asyncio.get_running_loop().time()
    await link.close()
    assert asyncio.get_running_loop().time() - started < 1
