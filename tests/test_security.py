"""The 0.2.0 protections: exact IDs, no links or pictures, size limits, a
stored-message quota, slowing a flooding device, fixed device names on
invites, and approval for a device taking over an existing sensor."""

import dataclasses
import json
import sqlite3

import aiohttp

import pytest

from gss import relay as relay_module
from gss import store as store_module
from gss.public_app import create_public_app
from gss.ratelimit import FailureLimiter
from gss.relay import Relay
from gss.store import PairingError, Store
from gss.throttle import Throttle
from gss.topics import MAX_ICON, MAX_STATE, check_publish

from .test_public_app import HELLO, connect

SENSOR_CONFIG = "homeassistant/sensor/gsa_steam/config"
UPDATE_CONFIG = "homeassistant/update/gsa_steam/config"
UPDATE_STATE = "homeassistant/update/gsa_steam/state"
SENSOR_STATE = "homeassistant/sensor/gsa_steam/state"


def agent_sensor_config(profile="steam", **changes):
    """What the Windows and Linux agents publish (gsa_tracker.py, gsa_linux.py)."""
    config = {
        "name": None, "has_entity_name": True, "default_entity_id": f"sensor.gsa_{profile}",
        "state_topic": f"homeassistant/sensor/gsa_{profile}/state",
        "value_template": "{{ value_json['Game Title'] }}",
        "json_attributes_topic": f"homeassistant/sensor/gsa_{profile}/state",
        "unique_id": f"gsa_{profile}",
        "device": {"identifiers": [f"gsa_client_{profile}"], "name": "Gaming Status Agent (Steam)",
                   "manufacturer": "Gaming Status Agent"},
        "icon": "mdi:controller",
    }
    config.update(changes)
    return json.dumps(config).encode()


def agent_update_config(profile="steam", **changes):
    config = {
        "name": None, "has_entity_name": True, "default_entity_id": f"update.gsa_{profile}",
        "state_topic": f"homeassistant/update/gsa_{profile}/state",
        "command_topic": f"homeassistant/update/gsa_{profile}/install", "payload_install": "install",
        "unique_id": f"gsa_{profile}_update",
        "device": {"identifiers": [f"gsa_client_{profile}"], "name": "Gaming Status Agent (Steam)",
                   "manufacturer": "Gaming Status Agent"},
    }
    config.update(changes)
    return json.dumps(config).encode()


# --- exact IDs ---------------------------------------------------------------

def test_agent_configs_still_accepted():
    assert check_publish("steam", SENSOR_CONFIG, agent_sensor_config()) is None
    assert check_publish("steam", UPDATE_CONFIG, agent_update_config()) is None


@pytest.mark.parametrize("changes", [
    {"unique_id": "gsa_steam_deck"},
    {"default_entity_id": "sensor.gsa_steam_deck"},
    {"default_entity_id": "update.gsa_steam"},
    {"object_id": "gsa_steam_deck"},
    {"unique_id": "gsa_steam_update"},          # the update entity's ID, on the sensor
    {"device": {"identifiers": ["gsa_client_steam_deck"]}},
    {"device": {"identifiers": ["gsa_client_steam", "gsa_client_steam_deck"]}},
])
def test_one_device_cant_claim_anothers_sensor(changes):
    """"steam" can't take over sensor.gsa_steam_deck, which a looser prefix
    check allowed."""
    assert check_publish("steam", SENSOR_CONFIG, agent_sensor_config(**changes))


def test_update_config_needs_its_own_ids():
    assert check_publish("steam", UPDATE_CONFIG, agent_update_config(unique_id="gsa_steam"))
    assert check_publish("steam", UPDATE_CONFIG, agent_update_config(default_entity_id="sensor.gsa_steam"))


# --- links and pictures -------------------------------------------------------

@pytest.mark.parametrize("changes", [
    {"entity_picture": "https://tracker.example/pixel.png"},
    {"ent_pic": "https://tracker.example/pixel.png"},
    {"entity_picture_local": "https://tracker.example/pixel.png"},
    {"release_url": "https://evil.example/"},
    {"device": {"identifiers": ["gsa_client_steam"], "configuration_url": "https://evil.example/"}},
    {"device": {"identifiers": ["gsa_client_steam"], "cu": "https://evil.example/"}},
    {"device": {"identifiers": ["gsa_client_steam"], "via_device": "gsa_client_other"}},
])
def test_configs_cant_add_links_or_pictures(changes):
    assert check_publish("steam", SENSOR_CONFIG, agent_sensor_config(**changes))


def test_agent_update_states_accepted():
    for state in (
        {"installed_version": "1.7.0", "title": "Gaming Status Agent"},
        {"installed_version": "1.7.0", "title": "Gaming Status Agent", "latest_version": "1.8.0",
         "release_url": "https://github.com/adamjthompson/Gaming-Status-Agent/releases/tag/2027.1.1",
         "in_progress": False},
        {"installed_version": "1.4.0", "title": "Gaming Status Agent for Linux", "latest_version": "1.4.1",
         "release_url": "https://github.com/adamjthompson/Gaming-Status-Agent/releases/latest"},
    ):
        assert check_publish("steam", UPDATE_STATE, json.dumps(state).encode()) is None


@pytest.mark.parametrize("state", [
    {"installed_version": "1", "release_url": "https://evil.example/GamingStatusAgent.exe"},
    {"installed_version": "1", "release_url": "https://github.com/someone-else/Gaming-Status-Agent/"},
    {"installed_version": "1", "entity_picture": "https://tracker.example/pixel.png"},
    {"installed_version": "1", "title": "Update now at https://evil.example"},
    {"installed_version": "1", "release_summary": "[Install](https://evil.example)"},
    {"installed_version": "1", "release_summary": "<a href=x>Install</a>"},
    {"installed_version": "1", "something_else": "x"},
])
def test_update_state_cant_link_elsewhere(state):
    assert check_publish("steam", UPDATE_STATE, json.dumps(state).encode())


def test_update_state_must_be_json():
    assert check_publish("steam", UPDATE_STATE, b"1.7.0")
    assert check_publish("steam", UPDATE_STATE, b"") is None  # removing it is fine


@pytest.mark.parametrize("key", ["entity_picture", "entity_picture_local", "Entity_Picture_Local"])
def test_sensor_state_cant_set_a_picture(key):
    good = {"Game Title": "Hades", "Launcher": "Steam", "Profile Name": "steam", "Machine": "PC", "OS": "Windows"}
    assert check_publish("steam", SENSOR_STATE, json.dumps(good).encode()) is None
    bad = {**good, key: "https://tracker.example/pixel.png"}
    assert check_publish("steam", SENSOR_STATE, json.dumps(bad).encode())


# --- size limits --------------------------------------------------------------

def test_size_limits_by_topic():
    big_state = b"x" * (MAX_STATE + 1)
    assert check_publish("steam", SENSOR_STATE, big_state)
    assert check_publish("steam", SENSOR_CONFIG, b" " * (16 * 1024 + 1))
    icon = "gaming_status_agent/steam/ubisoft/icon/1/2"
    assert check_publish("steam", icon, b"\x89" * MAX_ICON) is None
    assert check_publish("steam", icon, b"\x89" * (MAX_ICON + 1))
    assert check_publish("steam", "gaming_status_agent/steam/ubisoft/library", b"{}" * 300_000) is None


# --- stored-message quota -----------------------------------------------------

def test_retained_quota(store, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_RETAINED_TOPICS", 3)
    monkeypatch.setattr(store_module, "MAX_RETAINED_BYTES", 1000)
    assert store.record_retained("d1", "a", 400) is None
    assert store.record_retained("d1", "a", 500) is None        # replacing counts once
    assert store.record_retained("d1", "b", 400) is None
    assert store.record_retained("d1", "c", 200)                  # would pass 1000 bytes
    assert store.record_retained("d1", "c", 100) is None
    assert store.record_retained("d1", "d", 1)                    # a fourth topic
    assert store.record_retained("d1", "a", 0) is None            # removing frees space
    assert store.record_retained("d1", "d", 1) is None
    assert store.retained_usage("d1") == (3, 501)
    assert store.retained_usage("d2") == (0, 0)                   # per device


@pytest.fixture
async def client(aiohttp_client, store, relay, clock):
    app = create_public_app(store, relay, FailureLimiter(3, 100, 900), clock)
    return await aiohttp_client(app)


async def pair_as(client, store, clock, profile, device_name="", needs_approval=False):
    _, code = store.create_invite("Laptop", 24, clock(), device_name, needs_approval=needs_approval)
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"name": profile, "profile": profile}})
    return resp.status, await resp.json(), code


async def test_quota_refuses_over_the_limit(client, store, clock, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_RETAINED_TOPICS", 2)
    status, paired, _ = await pair_as(client, store, clock, "bob")
    ws, _ = await connect(client, paired["token"])
    for i, topic in enumerate(("gaming_status_agent/bob/ubisoft/icon/1/1", "gaming_status_agent/bob/ubisoft/icon/1/2",
                               "gaming_status_agent/bob/ubisoft/icon/1/3")):
        await ws.send_json({"type": "publish", "id": i, "topic": topic, "payload": "x", "retain": True})
        reply = await ws.receive_json()
    assert reply["type"] == "error" and reply["code"] == "quota"
    # Not retained, so not counted.
    await ws.send_json({"type": "publish", "id": 9, "topic": "gaming_status_agent/bob/ubisoft/icon/1/3", "payload": "x"})
    assert (await ws.receive_json())["type"] == "ack"
    await ws.close()


# --- slowing down a flooding device ------------------------------------------

def test_throttle_allows_a_burst_then_slows():
    t = Throttle(now=0.0, messages_per_second=10, message_burst=5, bytes_per_second=1000, byte_burst=10_000)
    assert [t.delay(1, 0.0) for _ in range(5)] == [0, 0, 0, 0, 0]
    assert t.delay(1, 0.0) == pytest.approx(0.1)
    assert t.delay(1, 10.0) == 0                                  # refilled
    assert t.delay(15_000, 10.0) == pytest.approx(5.001)          # bytes too (1 byte already used)


async def test_relay_waits_instead_of_disconnecting(aiohttp_client, store, broker, clock):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    relay = Relay(store, broker, clock=clock, monotonic=lambda: 0.0, sleep=sleep)
    app = create_public_app(store, relay, FailureLimiter(), clock)
    client = await aiohttp_client(app)
    status, paired, _ = await pair_as(client, store, clock, "bob")
    ws, welcome = await connect(client, paired["token"])
    assert welcome["type"] == "welcome"
    for i in range(510):
        await ws.send_json({"type": "ping"})
        assert (await ws.receive_json())["type"] == "pong"
    assert len(waits) >= 10 and all(w > 0 for w in waits)       # past the burst of 500
    await ws.close()


# --- fixed device names and taking over a sensor -----------------------------

async def test_new_name_needs_no_approval(client, store, broker, clock):
    status, paired, _ = await pair_as(client, store, clock, "bob")
    assert status == 200 and paired["device"]["approved"] is True


async def test_existing_sensor_needs_approval(client, store, broker, clock):
    """A device using the name of a sensor Home Assistant already has (one of
    the household's computers on MQTT) waits for the owner."""
    broker.existing_sensors.add("sams_pc")
    status, paired, _ = await pair_as(client, store, clock, "sams_pc")
    assert status == 200 and paired["device"]["approved"] is False
    device = store.devices()[0]
    assert device.takes_over and not device.approved
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_json({**HELLO, "token": paired["token"], "will": None})
    assert (await ws.receive_json())["code"] == "pending_approval"


async def test_fixed_name_takes_over_without_approval(client, store, broker, clock):
    broker.existing_sensors.add("sam_s_pc")
    status, paired, _ = await pair_as(client, store, clock, "sam_s_pc", device_name="Sam's PC")
    assert status == 200 and paired["device"]["approved"] is True
    assert store.devices()[0].takes_over


async def test_fixed_name_refuses_another_name_and_keeps_the_invite(client, store, broker, clock):
    _, code = store.create_invite("Sam", 24, clock(), "Sam's PC")
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "someone_else"}})
    body = await resp.json()
    assert resp.status == 409 and body["error"] == "profile_mismatch" and "sensor.gsa_sam_s_pc" in body["message"]
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "sam_s_pc"}})
    assert resp.status == 200                                     # the invite still worked


async def test_cant_check_broker_means_approval(client, store, broker, clock):
    broker.down = True
    status, paired, _ = await pair_as(client, store, clock, "bob")
    assert status == 200 and paired["device"]["approved"] is False


async def test_requires_approval_applies_to_a_fixed_name_too(client, store, broker, clock):
    broker.existing_sensors.add("bob")
    status, paired, _ = await pair_as(client, store, clock, "bob", device_name="bob", needs_approval=True)
    assert paired["device"]["approved"] is False


def test_fixed_name_is_shown_sanitized(store, clock):
    invite, _ = store.create_invite("Sam", 24, clock(), "  Sam's PC ")
    assert invite.profile == "sam_s_pc"
    assert store.active_invites(clock())[0].profile == "sam_s_pc"
    invite, _ = store.create_invite("Anyone", 24, clock(), "   ")
    assert invite.profile is None


def test_wrong_code_still_looks_the_same(store, clock):
    with pytest.raises(PairingError) as err:
        store.check_invite("ZZZZ-ZZZZ", {"profile": "x"}, clock())
    assert err.value.code == "invalid_code"


def test_upgrade_from_0_1_database(tmp_path, clock):
    """A database made by 0.1.x gains the new columns and keeps its devices."""
    path = tmp_path / "server.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE invites (id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, device_id TEXT);
        CREATE TABLE devices (id TEXT PRIMARY KEY, label TEXT NOT NULL, profile TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, agent TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, last_seen REAL, approved INTEGER NOT NULL, revoked_at REAL, invite_id TEXT);
        INSERT INTO devices (id, label, profile, token_hash, created_at, approved) VALUES ('d1', 'Old', 'old', 'h', 1, 1);
        INSERT INTO invites (id, code_hash, label, created_at, expires_at) VALUES ('i1', 'c', 'Old invite', 1, 9e12);
    """)
    db.commit()
    db.close()
    s = Store(path)
    try:
        device = s.devices()[0]
        assert device.label == "Old" and device.takes_over is False
        assert s.active_invites(clock())[0].profile is None
        assert s.record_retained("d1", "t", 5) is None
    finally:
        s.close()


# --- 0.6.4 ---------------------------------------------------------------------
async def test_will_only_on_the_sensor_state(client, store, clock):
    status, paired, _ = await pair_as(client, store, clock, "bob")
    ws, reply = await connect(client, paired["token"],
                              {"will": {"topic": "gaming_status_agent/bob/junk", "payload": "x" * 1000}})
    assert reply["code"] == "forbidden"
    await ws.close()
    ws, reply = await connect(client, paired["token"],
                              {"will": {"topic": "homeassistant/sensor/gsa_bob/state", "payload": "{}"}})
    assert reply["type"] == "welcome"
    await ws.close()


async def test_oversized_device_hello_is_refused_before_parsing(client, store, clock):
    status, paired, _ = await pair_as(client, store, clock, "bob")
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_str(json.dumps({**HELLO, "token": paired["token"], "pad": "x" * (200 * 1024)}))
    reply = await ws.receive_json()
    assert reply["code"] == "bad_request" and "too large" in reply["message"]


async def test_revoked_while_replacing_is_disconnected(client, store, clock, monkeypatch):
    status, paired, _ = await pair_as(client, store, clock, "bob")
    first, reply = await connect(client, paired["token"], {"will": None})
    assert reply["type"] == "welcome"
    # Revoked while the new connection waited for the old one to close.
    real = store.get_device
    monkeypatch.setattr(store, "get_device",
                        lambda device_id: dataclasses.replace(real(device_id), revoked=True))
    second = await client.ws_connect("/api/v1/agent")
    await second.send_json({**HELLO, "token": paired["token"], "will": None})
    msg = await second.receive(timeout=5)
    while msg.type == aiohttp.WSMsgType.TEXT:
        msg = await second.receive(timeout=5)
    assert second.close_code == relay_module.CLOSE_REVOKED
    await first.close()
