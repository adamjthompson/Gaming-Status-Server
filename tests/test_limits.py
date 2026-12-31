"""0.2.1: limits on connections that aren't identified yet, and which header
gives a visitor's address behind a tunnel or proxy. Later: how many messages
can wait for a device."""

import aiohttp
import paho.mqtt.client as paho
import pytest
from aiohttp.test_utils import make_mocked_request

from gss.broker import MAX_WAITING, MqttSession
from gss.config import ConfigError, MqttSettings, load_settings
from gss.public_app import client_address, create_public_app
from gss.ratelimit import FailureLimiter, PendingLimiter
from gss.relay import Relay

from .test_public_app import HELLO


def test_pending_limiter():
    limiter = PendingLimiter(per_address=2, overall=3)
    assert limiter.acquire("a") and limiter.acquire("a")
    assert not limiter.acquire("a")                 # per address
    assert limiter.acquire("b")
    assert not limiter.acquire("c")                 # overall
    limiter.release("a")
    assert limiter.acquire("c")
    for address in ("a", "b", "c"):
        limiter.release(address)
    assert limiter.total == 0 and limiter.acquire("a")


@pytest.fixture
async def limited(aiohttp_client, store, broker, clock):
    relay = Relay(store, broker, clock=clock, pending=PendingLimiter(per_address=2, overall=10))
    app = create_public_app(store, relay, FailureLimiter(), clock)
    return await aiohttp_client(app), relay


async def test_idle_connections_are_capped(limited, store, clock):
    client, relay = limited
    first = await client.ws_connect("/api/v1/agent")
    second = await client.ws_connect("/api/v1/agent")
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        await client.ws_connect("/api/v1/agent")
    assert err.value.status == 503 and err.value.headers["Retry-After"] == "10"
    # Saying hello frees the slot, whatever the answer.
    await first.send_json({**HELLO, "token": "gss_wrong"})
    assert (await first.receive_json())["code"] == "unauthorized"
    await first.close()
    third = await client.ws_connect("/api/v1/agent")
    await second.close()
    await third.close()


async def test_paired_device_holds_no_slot(limited, store, clock):
    """A connected device's session doesn't count against the limit."""
    client, relay = limited
    _, code = store.create_invite("Bob", 24, clock())
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
    token = (await resp.json())["token"]
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_json({**HELLO, "token": token})
    assert (await ws.receive_json())["type"] == "welcome"
    assert relay.pending.total == 0
    await ws.close()


async def test_pairing_is_capped_too(aiohttp_client, store, broker, clock):
    """Pairing has its own slots: full device connection slots don't block
    it (0.6.4), and full pairing slots don't block device connections."""
    relay = Relay(store, broker, clock=clock, pending=PendingLimiter(per_address=2, overall=10))
    pairing = PendingLimiter(per_address=2, overall=10)
    client = await aiohttp_client(create_public_app(store, relay, FailureLimiter(), clock,
                                                    pair_pending=pairing))
    assert relay.pending.acquire("127.0.0.1") and relay.pending.acquire("127.0.0.1")
    resp = await client.post("/api/v1/pair", json={"code": "ABCD-1234", "device": {"profile": "bob"}})
    assert resp.status == 400                          # a normal wrong-code answer
    relay.pending.release("127.0.0.1")
    relay.pending.release("127.0.0.1")
    assert pairing.acquire("127.0.0.1") and pairing.acquire("127.0.0.1")
    resp = await client.post("/api/v1/pair", json={"code": "ABCD-1234", "device": {"profile": "bob"}})
    assert resp.status == 503 and (await resp.json())["error"] == "busy"
    assert pairing.total == 2                          # a refused request holds no slot
    assert relay.pending.total == 0


def request(peer, **headers):
    return make_mocked_request("GET", "/", headers=headers).clone(remote=peer)


def test_cloudflare_header_only_from_a_local_peer():
    headers = {"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "198.51.100.1"}
    assert client_address(request("172.30.32.5", **headers)) == "203.0.113.7"
    assert client_address(request("127.0.0.1", **headers), "cloudflare") == "203.0.113.7"
    # From the internet, headers are the visitor's own and are ignored.
    assert client_address(request("8.8.8.8", **headers)) == "8.8.8.8"
    # X-Forwarded-For isn't read in cloudflare mode: a visitor could set it.
    assert client_address(request("127.0.0.1", **{"X-Forwarded-For": "1.2.3.4"})) == "127.0.0.1"


def test_x_forwarded_for_uses_the_last_entry():
    headers = {"X-Forwarded-For": "6.6.6.6, 203.0.113.7", "CF-Connecting-IP": "6.6.6.6"}
    assert client_address(request("127.0.0.1", **headers), "x_forwarded_for") == "203.0.113.7"


def test_none_uses_the_connecting_address():
    headers = {"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "203.0.113.7"}
    assert client_address(request("127.0.0.1", **headers), "none") == "127.0.0.1"


async def test_proxy_header_setting(tmp_path):
    env = {"MQTT_HOST": "broker", "GSS_DATA_DIR": str(tmp_path)}
    assert (await load_settings(env)).proxy_header == "cloudflare"
    assert (await load_settings({**env, "PROXY_HEADER": "X-Forwarded-For"})).proxy_header == "x_forwarded_for"
    assert (await load_settings({**env, "PROXY_HEADER": "none"})).proxy_header == "none"
    with pytest.raises(ConfigError):
        await load_settings({**env, "PROXY_HEADER": "trust-everyone"})


# --- messages waiting for a device --------------------------------------------

def deliver(session: MqttSession, start: int, count: int) -> None:
    """Hand the MQTT library numbered messages, as if from the broker."""
    for number in range(start, start + count):
        message = paho.MQTTMessage(topic=b"homeassistant/update/gsa_pc/install")
        message.payload = str(number).encode()
        session._client._on_message(None, None, message)


async def read(session: MqttSession, count: int) -> list[int]:
    got: list[int] = []
    async for _topic, payload, _retain in session.messages():
        got.append(int(payload))
        if len(got) == count:
            break
    return got


async def test_unread_messages_are_limited_for_a_device(caplog):
    """A device that sends itself messages and never reads them can't fill
    the Server's memory, or its log."""
    session = MqttSession(MqttSettings(host="localhost"), "gss-test", None, "Living Room PC")
    deliver(session, 0, 1_000)
    assert len(session._client.messages) == MAX_WAITING
    assert [r.getMessage() for r in caplog.records] == [
        "Living Room PC isn't reading its messages, so new ones for it are being dropped"]
    # The oldest are kept, in order, and new ones arrive once it catches up.
    assert await read(session, MAX_WAITING) == list(range(MAX_WAITING))
    deliver(session, 2_000, 3)
    assert await read(session, 3) == [2_000, 2_001, 2_002]


async def test_the_servers_own_connection_has_no_limit(caplog):
    """The broker sends it thousands of stored messages when it connects."""
    session = MqttSession(MqttSettings(host="localhost"), "gss-server-test", None)
    deliver(session, 0, 5_000)
    assert await read(session, 5_000) == list(range(5_000))
    assert not caplog.records


async def test_a_devices_connection_is_limited(limited, store, broker, clock):
    client, _relay = limited
    _, code = store.create_invite("Bob", 24, clock())
    resp = await client.post("/api/v1/pair", json={"code": code, "device": {"profile": "bob"}})
    ws = await client.ws_connect("/api/v1/agent")
    await ws.send_json({**HELLO, "token": (await resp.json())["token"]})
    assert (await ws.receive_json())["type"] == "welcome"
    assert broker.sessions[-1].device == "Bob"
    await ws.close()
