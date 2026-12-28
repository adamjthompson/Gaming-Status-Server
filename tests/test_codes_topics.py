import json

import pytest

from gss.codes import format_code, new_invite_code, normalize_code
from gss.ratelimit import FailureLimiter
from gss.topics import check_publish, sanitize_profile, topic_allowed

# What Gaming Status Agent publishes today (gsa_tracker.py setup_mqtt_discovery
# and setup_update_discovery), for a device named "Bob".
AGENT_SENSOR_CONFIG = {
    "name": None,
    "has_entity_name": True,
    "default_entity_id": "sensor.gsa_bob",
    "state_topic": "homeassistant/sensor/gsa_bob/state",
    "value_template": "{{ value_json['Game Title'] }}",
    "json_attributes_topic": "homeassistant/sensor/gsa_bob/state",
    "unique_id": "gsa_bob",
    "device": {"identifiers": ["gsa_client_bob"], "name": "Gaming Status Agent (Bob)", "manufacturer": "Gaming Status Agent"},
    "icon": "mdi:controller",
}
AGENT_UPDATE_CONFIG = {
    "name": None,
    "has_entity_name": True,
    "default_entity_id": "update.gsa_bob",
    "state_topic": "homeassistant/update/gsa_bob/state",
    "unique_id": "gsa_bob_update",
    "device": {"identifiers": ["gsa_client_bob"], "name": "Gaming Status Agent (Bob)", "manufacturer": "Gaming Status Agent"},
    "command_topic": "homeassistant/update/gsa_bob/install",
    "payload_install": "install",
}


def dumps(obj) -> bytes:
    return json.dumps(obj).encode()


# --- invite codes -----------------------------------------------------------

def test_new_codes_normalize_to_themselves():
    for _ in range(50):
        code = new_invite_code()
        assert normalize_code(code) == code
        assert normalize_code(format_code(code)) == code


@pytest.mark.parametrize("typed", [
    "7k4m-2qxp", " 7K4M 2QXP ", "7K4M2QXP",
    "https://gaming.example.com/pair/7K4M-2QXP",
    "https://gaming.example.com/pair/7k4m-2qxp?x=1",
])
def test_forgiving_input(typed):
    assert normalize_code(typed) == "7K4M2QXP"


def test_lookalike_letters():
    assert normalize_code("O1IL-0000") == "01110000"


@pytest.mark.parametrize("typed", ["", "7K4M-2QX", "7K4M-2QXPP", "7K4M-2QXU", None, 1234])
def test_invalid_codes(typed):
    assert normalize_code(typed) is None


# --- topics -----------------------------------------------------------------

def test_profile_matches_agent_sanitizing():
    assert sanitize_profile("Bob's PC") == "bob_s_pc"
    assert sanitize_profile("  ") == "user"


@pytest.mark.parametrize("topic", [
    "homeassistant/sensor/gsa_bob/state",
    "homeassistant/sensor/gsa_bob/config",
    "homeassistant/update/gsa_bob/install",
    "gaming_status_agent/bob/ubisoft/library",
    "gaming_status_agent/bob/ubisoft/icon/game/ach",
])
def test_own_topics_allowed(topic):
    assert topic_allowed("bob", topic)


@pytest.mark.parametrize("topic", [
    "homeassistant/sensor/gsa_bobby/state",   # a profile that starts the same
    "homeassistant/sensor/gsa_bob",           # the prefix alone
    "homeassistant/sensor/gsa_bob/",
    "homeassistant/sensor/gsa_alice/state",
    "homeassistant/switch/gsa_bob/config",
    "gaming_status_agent/bob/#",
    "gaming_status_agent/+/ubisoft",
    "zigbee2mqtt/bridge/request/restart",
    "",
    None,
])
def test_other_topics_refused(topic):
    assert not topic_allowed("bob", topic)


def test_agent_discovery_accepted():
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", dumps(AGENT_SENSOR_CONFIG)) is None
    assert check_publish("bob", "homeassistant/update/gsa_bob/config", dumps(AGENT_UPDATE_CONFIG)) is None


def test_removing_an_entity_allowed():
    assert check_publish("bob", "homeassistant/update/gsa_bob/config", b"") is None


@pytest.mark.parametrize("change", [
    {"state_topic": "homeassistant/sensor/gsa_alice/state"},
    {"json_attributes_topic": "zigbee2mqtt/bridge/state"},
    {"stat_t": "homeassistant/sensor/gsa_alice/state"},
    {"command_topic": "zigbee2mqtt/bridge/request/restart"},
    {"availability": [{"topic": "homeassistant/sensor/gsa_alice/state"}]},
    {"avty": [{"t": "homeassistant/sensor/gsa_alice/state"}]},
    {"~": "homeassistant/sensor/gsa_alice", "state_topic": "~/state"},
    {"unique_id": "gsa_alice"},
    {"unique_id": "gsa_bobby"},
    {"default_entity_id": "sensor.gsa_alice"},
    {"device": {"identifiers": ["gsa_client_alice"]}},
    {"device": {"identifiers": ["gsa_client_bob"], "connections": [["mac", "aa:bb"]]}},
])
def test_discovery_reaching_beyond_its_device_refused(change):
    config = {**AGENT_SENSOR_CONFIG, **change}
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", dumps(config)) is not None


def test_discovery_base_topic_inside_namespace_allowed():
    config = {**AGENT_SENSOR_CONFIG, "~": "homeassistant/sensor/gsa_bob", "state_topic": "~/state"}
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", dumps(config)) is None


def test_discovery_must_be_json_object():
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", b"not json") is not None
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", b"[1]") is not None


def test_non_config_payload_not_parsed():
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/state", b"anything") is None


# --- rate limiting -----------------------------------------------------------

def test_limiter_per_address_and_overall():
    limiter = FailureLimiter(per_address=3, overall=5, window=100)
    for _ in range(3):
        assert limiter.retry_after("a", 0) == 0
        limiter.record_failure("a", 0)
    assert limiter.retry_after("a", 1) > 0
    assert limiter.retry_after("b", 1) == 0
    limiter.record_failure("b", 1)
    limiter.record_failure("c", 1)
    # Overall limit reached: those with wrong codes wait, and anyone else
    # still gets one try.
    assert limiter.retry_after("b", 2) > 0
    assert limiter.retry_after("d", 2) == 0
    limiter.record_failure("d", 2)
    assert limiter.retry_after("d", 3) > 0
    assert limiter.retry_after("a", 101) == 0   # the window has passed
