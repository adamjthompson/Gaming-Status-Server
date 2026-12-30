import json

import pytest
from aiohttp import WSMsgType

from gss.public_app import create_public_app
from gss.ratelimit import FailureLimiter
from gss.relay import CLOSE_PENDING_APPROVAL, CLOSE_PROTOCOL, CLOSE_REPLACED, CLOSE_REVOKED, CLOSE_UNAUTHORIZED

from .conftest import eventually

STATE_TOPIC = "homeassistant/sensor/gsa_bob/state"
OFFLINE = json.dumps({"Game Title": "Offline"})
HELLO = {
    "type": "hello",
    "protocol": 1,
    "agent": "windows",
    "version": "2026.12.1",
    "will": {"topic": STATE_TOPIC, "payload": OFFLINE, "retain": True},
}


@pytest.fixture
async def client(aiohttp_client, store, relay, clock):
    app = create_public_app(store, relay, FailureLimiter(3, 100, 900), clock)
    return await aiohttp_client(app)


async def pair(client, store, clock, profile="bob", needs_approval=False):
    _, code = store.create_invite("Bob's laptop", 24, clock(), needs_approval=needs_approval)
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"name": "Bob", "profile": profile}})
    assert resp.status == 200, await resp.text()
    return await resp.json()


async def connect(client, token, hello=None):
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_json({**HELLO, **(hello or {}), "token": token})
    return ws, await ws.receive_json()


async def test_pair_and_report(client, store, broker, clock):
    paired = await pair(client, store, clock)
    assert paired["device"]["profile"] == "bob"
    assert paired["token"].startswith("gss_")

    ws, welcome = await connect(client, paired["token"])
    assert welcome["type"] == "welcome"
    assert welcome["device"]["profile"] == "bob"
    assert welcome["server"]["version"]
    # The Agent paces its Ubisoft icons a little under these.
    assert welcome["limits"] == {
        "messages_per_second": 20,
        "message_burst": 500,
        "bytes_per_second": 512 * 1024,
        "byte_burst": 16 * 1024 * 1024,
    }

    await ws.send_json({"type": "publish", "id": 1, "topic": STATE_TOPIC, "payload": '{"Game Title": "Hades"}', "retain": True})
    assert await ws.receive_json() == {"type": "ack", "id": 1}
    assert broker.published[-1] == (STATE_TOPIC, b'{"Game Title": "Hades"}', True)

    await ws.send_json({"type": "publish", "id": 2, "topic": "homeassistant/sensor/gsa_alice/state", "payload": "x"})
    error = await ws.receive_json()
    assert error["type"] == "error" and error["code"] == "forbidden" and error["id"] == 2

    icon = "iVBORw0KGgo="  # binary payloads travel as base64
    await ws.send_json({"type": "publish", "id": 3, "topic": "gaming_status_agent/bob/ubisoft/icon/g/a", "payload": icon, "encoding": "base64"})
    assert (await ws.receive_json())["type"] == "ack"
    assert broker.published[-1][1] == b"\x89PNG\r\n\x1a\n"

    await ws.send_json({"type": "ping"})
    assert await ws.receive_json() == {"type": "pong"}
    await ws.close()


async def test_commands_reach_the_device(client, store, broker, clock):
    paired = await pair(client, store, clock)
    ws, _ = await connect(client, paired["token"])
    topic = "homeassistant/update/gsa_bob/install"
    await ws.send_json({"type": "subscribe", "id": 1, "topic": topic})
    assert (await ws.receive_json())["type"] == "ack"
    session = broker.sessions[-1]
    assert topic in session.subscriptions

    await session.inbox.put((topic, b"install", False))
    assert await ws.receive_json() == {"type": "message", "topic": topic, "payload": "install", "encoding": "utf-8", "retain": False}
    await session.inbox.put((topic, b"install", True))
    assert (await ws.receive_json())["retain"] is True

    await ws.send_json({"type": "subscribe", "id": 2, "topic": "homeassistant/#"})
    assert (await ws.receive_json())["code"] == "forbidden"
    await ws.close()


async def test_dropped_connection_publishes_offline(client, store, broker, relay, clock):
    paired = await pair(client, store, clock)
    ws, _ = await connect(client, paired["token"])
    device_id = paired["device"]["id"]
    assert relay.online(device_id)
    await ws.close()
    await eventually(lambda: not relay.online(device_id))
    await eventually(lambda: broker.sessions[-1].closed_with is not None)
    assert broker.sessions[-1].closed_with is True
    assert broker.published[-1] == (STATE_TOPIC, OFFLINE.encode(), True)


async def test_bye_skips_offline(client, store, broker, clock):
    paired = await pair(client, store, clock)
    ws, _ = await connect(client, paired["token"])
    await ws.send_json({"type": "bye"})
    await ws.receive()  # the server's close
    await eventually(lambda: broker.sessions[-1].closed_with is not None)
    assert broker.sessions[-1].closed_with is False
    assert broker.published == []


async def test_reconnect_replaces_without_offline_blip(client, store, broker, clock):
    paired = await pair(client, store, clock)
    old, _ = await connect(client, paired["token"])
    new, welcome = await connect(client, paired["token"])
    assert welcome["type"] == "welcome"
    closing = await old.receive()
    assert closing.type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
    assert old.close_code == CLOSE_REPLACED
    await eventually(lambda: broker.sessions[0].closed_with is not None)
    assert broker.sessions[0].closed_with is False
    assert broker.sessions[0].client_id != broker.sessions[1].client_id
    await new.close()
    # Let the Server finish with the session before the test's database closes.
    await eventually(lambda: broker.sessions[1].closed_with is not None)


async def test_revoke_disconnects(client, store, broker, relay, clock):
    paired = await pair(client, store, clock)
    ws, _ = await connect(client, paired["token"])
    store.revoke(paired["device"]["id"], clock())
    await relay.revoke(paired["device"]["id"])
    await ws.receive()
    assert ws.close_code == CLOSE_REVOKED
    await eventually(lambda: broker.sessions[-1].closed_with is True)

    ws, reply = await connect(client, paired["token"])
    assert reply["code"] == "unauthorized"
    await ws.receive()
    assert ws.close_code == CLOSE_UNAUTHORIZED


async def test_waiting_for_approval(client, store, clock):
    paired = await pair(client, store, clock, needs_approval=True)
    assert paired["device"]["approved"] is False
    ws, reply = await connect(client, paired["token"])
    assert reply["code"] == "pending_approval"
    await ws.receive()
    assert ws.close_code == CLOSE_PENDING_APPROVAL

    store.approve(paired["device"]["id"])
    ws, reply = await connect(client, paired["token"])
    assert reply["type"] == "welcome"
    await ws.close()


async def test_broker_down(client, store, broker, clock):
    paired = await pair(client, store, clock)
    broker.down = True
    ws, reply = await connect(client, paired["token"])
    assert reply["code"] == "broker_unavailable"


async def test_will_outside_namespace_refused(client, store, clock):
    paired = await pair(client, store, clock)
    ws, reply = await connect(client, paired["token"], {"will": {"topic": "homeassistant/sensor/gsa_alice/state", "payload": "x"}})
    assert reply["code"] == "forbidden"


async def test_old_protocol_refused(client, store, clock):
    paired = await pair(client, store, clock)
    ws, reply = await connect(client, paired["token"], {"protocol": 99})
    assert reply["code"] == "unsupported_protocol"


async def test_hello_required_first(client):
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_bytes(b"\x00")
    reply = await ws.receive_json()
    assert reply["code"] == "bad_request"
    await ws.receive()
    assert ws.close_code == CLOSE_PROTOCOL

    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_json({"type": "publish", "topic": STATE_TOPIC, "payload": "x"})
    assert (await ws.receive_json())["code"] == "bad_request"


async def test_wrong_codes_are_rate_limited(client, store, clock):
    for _ in range(3):
        resp = await client.post("/api/v1/pair", json={"code": "0000-0000", "device": {"profile": "bob"}})
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_code"
    _, code = store.create_invite("x", 24, clock())
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
    assert resp.status == 429
    assert int(resp.headers["Retry-After"]) > 0

    clock.now += 901
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
    assert resp.status == 200


async def test_profile_clash_doesnt_count_as_a_wrong_code(client, store, clock):
    await pair(client, store, clock)
    for _ in range(4):
        _, code = store.create_invite("x", 24, clock())
        resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
        assert resp.status == 409


async def test_pair_page_escapes_and_reveals_nothing(client):
    resp = await client.get("/pair/<script>")
    text = await resp.text()
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert resp.headers["X-Frame-Options"] == "DENY"


async def test_admin_not_on_public_listener(client):
    assert (await client.get("/api/status")).status == 404
    assert (await client.post("/api/invites", json={})).status == 404


async def test_connecting_ends_reporting_over_mqtt(client, store, clock):
    token = (await pair(client, store, clock))["token"]
    [device] = store.devices()
    store.set_over_mqtt(device.id, True)
    ws, _ = await connect(client, token)
    assert store.get_device(device.id).over_mqtt is False
    await ws.close()
