"""The web UI's Agent tools: Install update, Remove, and Diagnostics."""

import asyncio
import json

import pytest

from gss.admin_app import create_admin_app
from gss.ha_link import DIAGNOSTICS_REPLIES, REMOVED_PREFIX, HomeAssistantLink, parse_diagnostics
from gss.mqtt_agents import MqttAgents, newer
from gss.topics import check_publish

from .conftest import eventually, make_settings


async def no_sleep(_seconds):
    await asyncio.sleep(0)


def state(status="Running"):
    return json.dumps({"Game Title": "Offline", "Agent": "windows", "Agent Version": "1.7.4",
                       "Agent Status": status}).encode()


def update_config(install=True):
    config = {"unique_id": "gsa_bob_update", "state_topic": "homeassistant/update/gsa_bob/state"}
    if install:
        config["command_topic"] = "homeassistant/update/gsa_bob/install"
    return json.dumps(config).encode()


def add_agent(agents, profile="bob", status="Running", latest="1.7.5", install=True):
    agents.message(f"homeassistant/sensor/gsa_{profile}/config",
                   json.dumps({"device": {"name": f"Gaming Status Agent ({profile.title()})"}}).encode(), True)
    agents.message(f"homeassistant/sensor/gsa_{profile}/state", state(status), True)
    agents.message(f"homeassistant/update/gsa_{profile}/config", update_config(install), True)
    agents.message(f"homeassistant/update/gsa_{profile}/state",
                   json.dumps({"installed_version": "1.7.4", "latest_version": latest}).encode(), True)


@pytest.fixture
async def link(broker, store):
    link = HomeAssistantLink(broker, store, sleep=no_sleep, agents=MqttAgents())
    link.collect_seconds = 0.05
    link.diagnostics_seconds = 0.3
    link.start()
    await eventually(lambda: link.connected)
    yield link
    await link.close()


@pytest.fixture
async def client(aiohttp_client, tmp_path, store, relay, clock, link):
    return await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, clock, link=link))


def test_versions():
    assert newer("1.7.5", "1.7.4") and newer("1.10.0", "1.9.9")
    assert not newer("1.7.4", "1.7.4") and not newer("1.7.3", "1.7.4")
    assert not newer("1.7.5-beta", "1.7.4") and not newer(None, "1.7.4")


def test_reads_install_support_and_progress(clock):
    agents = MqttAgents(clock)
    add_agent(agents)
    a = agents.as_json()[0]
    assert (a["can_install"], a["update_available"], a["latest_version"]) == (True, True, "1.7.5")
    agents.message("homeassistant/update/gsa_bob/state",
                   json.dumps({"installed_version": "1.7.4", "latest_version": "1.7.5", "in_progress": True}).encode(),
                   False)
    assert agents.as_json()[0]["update_in_progress"] is True
    # The update check turned off: the entity, and with it Install, goes.
    agents.message("homeassistant/update/gsa_bob/config", b"", False)
    assert agents.as_json()[0]["can_install"] is False
    agents.message("homeassistant/update/gsa_bob/config", json.dumps({"cmd_t": "x"}).encode(), True)
    assert agents.get("bob").can_install is True


def test_reads_the_update_note(clock):
    """The Windows Agent says when an install waits for a game to end."""
    agents = MqttAgents(clock)
    add_agent(agents)
    note = lambda: agents.as_json()[0]["update_note"]  # noqa: E731

    def update(**more):
        agents.message("homeassistant/update/gsa_bob/state",
                       json.dumps({"installed_version": "1.7.4", "latest_version": "1.7.5", **more}).encode(), False)

    assert note() is None
    waiting = "The update installs when the current game ends."
    update(in_progress=False, release_summary=waiting)
    assert note() == waiting
    assert agents.get("bob").update_json()["update_note"] == waiting
    # Cleared by an empty note, by an Agent that doesn't send one, and with
    # the update entity.
    update(release_summary="")
    assert note() is None
    update(release_summary=waiting)
    update()
    assert note() is None
    update(release_summary=waiting)
    agents.message("homeassistant/update/gsa_bob/state", b"", False)
    assert note() is None
    # Only short, single-line text.
    update(release_summary="a\n" * 500)
    assert "\n" not in note() and len(note()) <= 100
    update(release_summary={"a": 1})
    assert note() is None


async def test_subscribes_to_agent_topics(link, broker):
    subs = broker.sessions[-1].subscriptions
    assert {"homeassistant/update/+/config", DIAGNOSTICS_REPLIES} <= subs


async def test_install(client, link, broker):
    add_agent(link.agents)
    resp = await client.post("/api/agents/bob/install", json={})
    assert resp.status == 200
    assert ("homeassistant/update/gsa_bob/install", b"install", False) in broker.published


@pytest.mark.parametrize("setup, message", [
    (dict(install=False), "can't install"),
    (dict(latest="1.7.4"), "no newer version"),
    (dict(status="Stopped"), "isn't online"),
])
async def test_install_refusals(client, link, broker, setup, message):
    add_agent(link.agents, **setup)
    resp = await client.post("/api/agents/bob/install", json={})
    assert resp.status == 400 and message in (await resp.json())["error"]
    assert not [t for t, _, _ in broker.published if t.endswith("/install")]


async def test_install_for_a_paired_device_needs_it_running(client, link, store, clock, broker):
    _, code = store.create_invite("Bob", 24, clock())
    store.redeem(code, {"name": "Bob", "profile": "bob"}, False, clock())
    add_agent(link.agents, status="Stopped")
    resp = await client.post("/api/agents/bob/install", json={})
    assert resp.status == 400 and "isn't online" in (await resp.json())["error"]
    # Running on the broker, though not connected to the Server: it moved to MQTT.
    add_agent(link.agents)
    assert (await client.post("/api/agents/bob/install", json={})).status == 200
    assert ("homeassistant/update/gsa_bob/install", b"install", False) in broker.published
    status = await (await client.get("/api/status")).json()
    assert status["devices"][0]["update"]["update_available"] is True


async def test_unknown_profiles_and_actions(client, link):
    assert (await client.post("/api/agents/Bad-Name/install", json={})).status == 404
    add_agent(link.agents)
    assert (await client.post("/api/agents/bob/reboot", json={})).status == 404
    assert (await client.post("/api/agents/nobody/remove", json={})).status == 404


async def test_remove_clears_everything_the_agent_stored(client, link, broker):
    add_agent(link.agents, status="Stopped")
    session = broker.sessions[-1]

    async def broker_replays_stored_messages():
        await eventually(lambda: "gaming_status_agent/bob/#" in session.subscriptions)
        for topic in ("gaming_status_agent/bob/ubisoft", "gaming_status_agent/bob/ubisoft/icons/abc"):
            await session.inbox.put((topic, b"data", True))
        # Another Agent's, and a live message: neither is cleared.
        await session.inbox.put(("gaming_status_agent/amy/ubisoft", b"data", True))
        await session.inbox.put(("gaming_status_agent/bob/live", b"data", False))

    replay = asyncio.create_task(broker_replays_stored_messages())
    resp = await client.post("/api/agents/bob/remove", json={})
    await replay
    assert resp.status == 200
    assert (await resp.json())["mqtt_agents"] == []
    after = broker.published[[t for t, _, _ in broker.published].index(REMOVED_PREFIX + "bob"):]
    assert json.loads(after[0][1]) == {"sensor_unique_id": "gsa_bob", "sensor": "sensor.gsa_bob"}
    cleared = [t for t, p, retain in after[1:] if p == b"" and retain]
    assert cleared == [
        "homeassistant/sensor/gsa_bob/config", "homeassistant/update/gsa_bob/config",
        "homeassistant/sensor/gsa_bob/state", "homeassistant/update/gsa_bob/state",
        "gaming_status_agent/bob/ubisoft", "gaming_status_agent/bob/ubisoft/icons/abc",
    ]
    assert "gaming_status_agent/bob/#" not in session.subscriptions


async def test_remove_refusals(client, link, broker, store, clock):
    add_agent(link.agents)  # online
    resp = await client.post("/api/agents/bob/remove", json={})
    assert resp.status == 400 and "online" in (await resp.json())["error"]
    _, code = store.create_invite("Amy", 24, clock())
    store.redeem(code, {"name": "Amy", "profile": "amy"}, False, clock())
    add_agent(link.agents, "amy", status="Stopped")
    resp = await client.post("/api/agents/amy/remove", json={})
    assert resp.status == 400 and "Revoke" in (await resp.json())["error"]
    assert not [t for t, _, _ in broker.published if t.startswith(REMOVED_PREFIX)]


async def test_tools_need_the_broker(client, link, broker):
    add_agent(link.agents, status="Stopped")
    link.connected = False
    resp = await client.post("/api/agents/bob/remove", json={})
    assert resp.status == 503 and "MQTT broker" in (await resp.json())["error"]


def test_parse_diagnostics():
    assert parse_diagnostics(b'{"id": "ab", "report": "text"}') == ("ab", {"report": "text"})
    assert parse_diagnostics(b'{"id": "ab", "error": "turned_off"}') == ("ab", {"error": "turned_off"})
    for bad in (b"", b"[]", b'{"report": "x"}', b'{"id": "ab"}', b'{"id": 1, "report": "x"}'):
        assert parse_diagnostics(bad) is None


async def answer_diagnostics(broker, reply, profile="bob", retain=False):
    session = broker.sessions[-1]
    topic = f"gaming_status_agent/{profile}/diagnostics/request"
    await eventually(lambda: any(t == topic for t, _, _ in broker.published))
    request = json.loads([p for t, p, _ in broker.published if t == topic][-1])
    await session.inbox.put((f"gaming_status_agent/{profile}/diagnostics",
                             json.dumps({"id": request["id"], **reply}).encode(), retain))


async def test_diagnostics(client, link, broker):
    add_agent(link.agents)
    answer = asyncio.create_task(answer_diagnostics(broker, {"report": "Gaming Status Agent 1.7.4 diagnostics"}))
    resp = await client.post("/api/agents/bob/diagnostics", json={})
    await answer
    assert resp.status == 200 and (await resp.json()) == {"report": "Gaming Status Agent 1.7.4 diagnostics"}
    request = [(p, retain) for t, p, retain in broker.published if t.endswith("/diagnostics/request")][-1]
    assert request[1] is False and len(json.loads(request[0])["id"]) == 16


async def test_diagnostics_turned_off(client, link, broker):
    add_agent(link.agents)
    answer = asyncio.create_task(answer_diagnostics(broker, {"error": "turned_off"}))
    resp = await client.post("/api/agents/bob/diagnostics", json={})
    await answer
    assert resp.status == 409 and "turned off" in (await resp.json())["error"]


async def test_a_stored_reply_is_ignored(client, link, broker):
    add_agent(link.agents)
    stored = asyncio.create_task(answer_diagnostics(broker, {"report": "old"}, retain=True))
    resp = await client.post("/api/agents/bob/diagnostics", json={})
    await stored
    assert resp.status == 504 and "No answer" in (await resp.json())["error"]


async def test_diagnostics_from_another_agent_is_ignored(link, broker):
    add_agent(link.agents)
    session = broker.sessions[-1]
    request = asyncio.create_task(link.request_diagnostics("bob"))
    await eventually(lambda: any(t.endswith("bob/diagnostics/request") for t, _, _ in broker.published))
    request_id = json.loads([p for t, p, _ in broker.published if t.endswith("bob/diagnostics/request")][-1])["id"]
    await session.inbox.put(("gaming_status_agent/amy/diagnostics",
                             json.dumps({"id": request_id, "report": "amy's"}).encode(), False))
    await session.inbox.put(("gaming_status_agent/bob/diagnostics",
                             json.dumps({"id": request_id, "report": "bob's"}).encode(), False))
    assert await request == {"report": "bob's"}


async def test_one_diagnostics_request_at_a_time(link, broker):
    from gss.ha_link import LinkError

    add_agent(link.agents)
    first = asyncio.create_task(link.request_diagnostics("bob"))
    await eventually(lambda: any(t.endswith("bob/diagnostics/request") for t, _, _ in broker.published))
    with pytest.raises(LinkError):
        await link.request_diagnostics("bob")
    with pytest.raises(asyncio.TimeoutError):
        await first


async def test_diagnostics_needs_the_agent_online(client, link, broker):
    add_agent(link.agents, status="Stopped")
    resp = await client.post("/api/agents/bob/diagnostics", json={})
    assert resp.status == 400
    assert not [t for t, _, _ in broker.published if t.endswith("/diagnostics/request")]


def test_decky_release_links_are_allowed():
    topic = "homeassistant/update/gsa_deck/state"
    for url, ok in [
        ("https://github.com/adamjthompson/Gaming-Status-Decky/releases/tag/0.3.4", True),
        ("https://github.com/adamjthompson/Gaming-Status-Agent/releases/tag/2026.12.9", True),
        ("https://github.com/someone-else/Gaming-Status-Decky/releases", False),
        ("https://example.com/", False),
    ]:
        payload = json.dumps({"installed_version": "0.3.4", "release_url": url}).encode()
        assert (check_publish("deck", topic, payload) is None) is ok, url
