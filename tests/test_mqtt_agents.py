"""Agents that report over MQTT, read from the broker for the web UI."""

import asyncio
import json

import pytest

from gss.admin_app import create_admin_app
from gss.ha_link import HomeAssistantLink
from gss.mqtt_agents import MAX_AGENTS, MAX_STATE, SUBSCRIPTIONS, MqttAgents

from .conftest import eventually, make_settings


def config(name="Bob"):
    return json.dumps({
        "name": None, "unique_id": "gsa_bob", "state_topic": "homeassistant/sensor/gsa_bob/state",
        "device": {"identifiers": ["gsa_client_bob"], "name": f"Gaming Status Agent ({name})"},
    }).encode()


def state(game="Offline", launcher="None", status="Running", **extra):
    data = {"Game Title": game, "Launcher": launcher, "Machine": "GAMING-PC", "OS": "Windows",
            "Start Time": "None", "End Time": "None", **extra}
    if status is not None:
        data.update({"Agent": "windows", "Agent Version": "1.7.3", "Agent Status": status})
    return json.dumps(data).encode()


def only(agents, **kwargs):
    [agent] = agents.as_json(**kwargs)
    return agent


@pytest.fixture
def agents(clock):
    return MqttAgents(clock)


def test_reads_an_agent(agents, clock):
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    agents.message("homeassistant/sensor/gsa_bob/state", state("Hades", "Steam"), False)
    agents.message("homeassistant/update/gsa_bob/state",
                   json.dumps({"installed_version": "1.7.3", "latest_version": "1.7.4"}).encode(), True)
    assert only(agents) == {
        "profile": "bob", "name": "Bob", "status": "online", "game": "Hades", "launcher": "Steam",
        "machine": "GAMING-PC", "os": "Windows", "agent": "windows", "version": "1.7.3",
        "latest_version": "1.7.4", "seen_at": clock.now, "update_available": True,
        "can_install": False, "update_in_progress": False, "update_note": None,
    }


def test_running_idle_and_stopped(agents):
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    agents.message("homeassistant/sensor/gsa_bob/state", state(), True)
    a = only(agents)
    assert (a["status"], a["game"], a["launcher"]) == ("online", None, None)
    agents.message("homeassistant/sensor/gsa_bob/state", state(status="Stopped"), True)
    assert only(agents)["status"] == "offline"


def test_an_older_agent_is_unknown(agents):
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    agents.message("homeassistant/sensor/gsa_bob/state", state("Hades", "Steam", status=None), True)
    a = only(agents)
    assert (a["status"], a["game"], a["version"]) == ("unknown", "Hades", None)
    # Its version from the update entity instead.
    agents.message("homeassistant/update/gsa_bob/state", json.dumps({"installed_version": "1.7.2"}).encode(), True)
    assert only(agents)["version"] == "1.7.2"


def test_a_stored_state_has_no_time(agents, clock):
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    agents.message("homeassistant/sensor/gsa_bob/state", state(), True)
    assert only(agents)["seen_at"] is None
    clock.now += 60
    agents.message("homeassistant/sensor/gsa_bob/state", state("Hades", "Steam"), False)
    assert only(agents)["seen_at"] == clock.now


@pytest.mark.parametrize("topic", [
    "homeassistant/sensor/zigbee_x/state",
    "homeassistant/sensor/gsa_Bob/state",
    "homeassistant/sensor/gsa_/state",
    "homeassistant/update/gsa_bob/install",
    "homeassistant/binary_sensor/gsa_bob/state",
])
def test_ignores_other_topics(agents, topic):
    assert agents.message(topic, state(), False) is False
    assert agents.get("bob") is None and agents.as_json() == []


def test_shown_only_with_a_sensor(agents):
    agents.message("homeassistant/sensor/gsa_bob/state", state(), True)
    assert agents.as_json() == []
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    assert len(agents.as_json()) == 1
    # An empty config: Home Assistant removed the sensor.
    agents.message("homeassistant/sensor/gsa_bob/config", b"", False)
    assert agents.as_json() == []
    agents.message("homeassistant/sensor/gsa_bob/state", b"", False)
    assert agents.get("bob") is None


def test_name_falls_back_to_the_profile(agents):
    agents.message("homeassistant/sensor/gsa_bob/config", json.dumps({"unique_id": "gsa_bob"}).encode(), True)
    assert only(agents)["name"] == "bob"
    agents.message("homeassistant/sensor/gsa_bob/config", json.dumps({"dev": {"name": "Den PC"}}).encode(), True)
    assert only(agents)["name"] == "Den PC"


def test_bad_and_oversized_payloads(agents):
    agents.message("homeassistant/sensor/gsa_bob/config", config(), True)
    agents.message("homeassistant/sensor/gsa_bob/state", state("Hades", "Steam"), True)
    for payload in (b"not json", b"[1, 2]", b"\xff",
                    json.dumps({"Game Title": "x" * MAX_STATE}).encode()):
        agents.message("homeassistant/sensor/gsa_bob/state", payload, True)
    assert only(agents)["game"] == "Hades"
    # Odd values are dropped or shortened, never passed on as they are.
    agents.message("homeassistant/sensor/gsa_bob/state", json.dumps({
        "Game Title": "A\nlong " + "y" * 500, "Launcher": {"x": 1}, "Machine": True, "Agent Status": "Maybe",
    }).encode(), True)
    a = only(agents)
    assert a["game"].startswith("A long y") and len(a["game"]) == 200
    assert (a["launcher"], a["machine"], a["status"]) == (None, None, "unknown")


def test_number_of_agents_is_limited(agents):
    for i in range(MAX_AGENTS + 5):
        agents.message(f"homeassistant/sensor/gsa_a{i}/config", config(f"A{i}"), True)
    assert len(agents.as_json()) == MAX_AGENTS
    # Ones already known still update.
    agents.message("homeassistant/sensor/gsa_a0/state", state(status="Stopped"), True)
    assert agents.get("a0").status() == "offline"


def test_leaves_out_excluded_profiles(agents):
    for profile in ("zed", "amy", "bob"):
        agents.message(f"homeassistant/sensor/gsa_{profile}/config", config(profile.title()), True)
    assert [a["name"] for a in agents.as_json()] == ["Amy", "Bob", "Zed"]
    assert [a["name"] for a in agents.as_json(exclude=["bob"])] == ["Amy", "Zed"]


async def no_sleep(_seconds):
    await asyncio.sleep(0)


async def test_link_reads_agents_from_the_broker(broker, store):
    agents = MqttAgents()
    link = HomeAssistantLink(broker, store, sleep=no_sleep, agents=agents)
    link.start()
    try:
        await eventually(lambda: link.connected)
        session = broker.sessions[-1]
        assert set(SUBSCRIPTIONS) <= session.subscriptions
        await session.inbox.put(("homeassistant/sensor/gsa_bob/config", config(), True))
        await session.inbox.put(("homeassistant/sensor/gsa_bob/state", state("Hades", "Steam"), False))
        await session.inbox.put(("homeassistant/sensor/other/state", b"21.5", False))
        await eventually(lambda: agents.as_json() and agents.as_json()[0]["game"] == "Hades")
    finally:
        await link.close()


async def test_link_without_agents_subscribes_to_none(broker, store):
    link = HomeAssistantLink(broker, store, sleep=no_sleep)
    link.start()
    try:
        await eventually(lambda: link.connected)
        assert not set(SUBSCRIPTIONS) & broker.sessions[-1].subscriptions
    finally:
        await link.close()


async def test_status_lists_mqtt_agents(aiohttp_client, tmp_path, broker, store, relay, clock):
    agents = MqttAgents(clock)
    link = HomeAssistantLink(broker, store, agents=agents)
    client = await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, clock, link=link))

    # Sam is paired with the Server; Bob reports over MQTT.
    _, code = store.create_invite("Sam", 24, clock())
    sam, _ = store.redeem(code, {"name": "Sam", "profile": "sam"}, False, clock())
    for profile in ("sam", "bob"):
        agents.message(f"homeassistant/sensor/gsa_{profile}/config", config(profile.title()), True)
        agents.message(f"homeassistant/sensor/gsa_{profile}/state", state(status="Stopped"), True)

    status = await (await client.get("/api/status")).json()
    assert [a["profile"] for a in status["mqtt_agents"]] == ["bob"]
    assert status["broker_connected"] is False
    assert status["devices"][0]["reporting_over_mqtt"] is False

    # Sam's Agent switched back to MQTT without being revoked.
    agents.message("homeassistant/sensor/gsa_sam/state", state(), False)
    status = await (await client.get("/api/status")).json()
    assert status["devices"][0]["reporting_over_mqtt"] is True
    assert [(a["profile"], a["paired"]) for a in status["mqtt_agents"]] == [("bob", False), ("sam", True)]

    # Once revoked, Sam's sensor is listed with the others.
    store.revoke(sam.id, clock())
    status = await (await client.get("/api/status")).json()
    assert [a["profile"] for a in status["mqtt_agents"]] == ["bob", "sam"]
    assert status["devices"][0]["reporting_over_mqtt"] is False


async def test_status_without_the_link(aiohttp_client, tmp_path, store, relay, clock):
    client = await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, clock))
    status = await (await client.get("/api/status")).json()
    assert status["mqtt_agents"] is None and status["broker_connected"] is None


@pytest.fixture
def sam(store, clock):
    _, code = store.create_invite("Sam", 24, clock())
    device, _ = store.redeem(code, {"name": "Sam", "profile": "sam"}, False, clock())
    store.seen(device.id, clock())
    return device


def report(agents, status):
    agents.message("homeassistant/sensor/gsa_sam/config", config("Sam"), True)
    agents.message("homeassistant/sensor/gsa_sam/state", state(status=status), False)


def over_mqtt(agents, store, device, online=False):
    return agents.over_mqtt(store.get_device(device.id), online)


def test_a_device_on_mqtt_stays_there_while_turned_off(agents, store, relay, clock, sam):
    report(agents, "Running")
    clock.now += 60
    agents.remember(store, relay)
    report(agents, "Stopped")
    assert over_mqtt(agents, store, sam)
    # Also after the Server restarts, once the broker has sent its messages again.
    again = MqttAgents(clock)
    assert not over_mqtt(again, store, sam)
    report(again, "Stopped")
    assert over_mqtt(again, store, sam)


def test_a_device_that_just_disconnected_isnt_on_mqtt(agents, store, relay, clock, sam):
    # Its last "Running" is still on its way back from the broker.
    report(agents, "Running")
    clock.now += 1
    agents.remember(store, relay)
    report(agents, "Stopped")
    assert not over_mqtt(agents, store, sam)


def test_a_connected_device_isnt_on_mqtt(agents, store, sam):
    report(agents, "Running")
    store.set_over_mqtt(sam.id, True)
    assert not over_mqtt(agents, store, sam, online=True)


def test_a_device_whose_sensor_was_removed_isnt_on_mqtt(agents, store, sam):
    store.set_over_mqtt(sam.id, True)
    report(agents, "Stopped")
    agents.forget("sam")
    assert not over_mqtt(agents, store, sam)
