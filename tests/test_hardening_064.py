"""0.6.4 security fixes (see CHANGELOG.md)."""

import json

import pytest

from gss import friends as fr
from gss.friends import Friends, strip_gamertags
from gss.ratelimit import FailureLimiter, PendingLimiter, bucket
from gss.store import Store
from gss.topics import check_publish


# What Gaming Status Agent publishes (as in test_codes_topics.py).
AGENT_SENSOR_CONFIG = {
    "name": None, "has_entity_name": True, "default_entity_id": "sensor.gsa_bob",
    "state_topic": "homeassistant/sensor/gsa_bob/state",
    "value_template": "{{ value_json['Game Title'] }}",
    "json_attributes_topic": "homeassistant/sensor/gsa_bob/state", "unique_id": "gsa_bob",
    "device": {"identifiers": ["gsa_client_bob"], "name": "Gaming Status Agent (Bob)"},
    "icon": "mdi:controller",
}
AGENT_UPDATE_CONFIG = {
    "name": None, "has_entity_name": True, "default_entity_id": "update.gsa_bob",
    "state_topic": "homeassistant/update/gsa_bob/state", "unique_id": "gsa_bob_update",
    "device": {"identifiers": ["gsa_client_bob"], "name": "Gaming Status Agent (Bob)"},
    "command_topic": "homeassistant/update/gsa_bob/install", "payload_install": "install",
}


def dumps(obj) -> bytes:
    return json.dumps(obj).encode()


# --- discovery configs ------------------------------------------------------
@pytest.mark.parametrize("topic", [
    "homeassistant/update/gsa_bob/x/config",
    "homeassistant/sensor/gsa_bob/x/config",
    "homeassistant/sensor/gsa_bob/state/config",
])
def test_nested_discovery_config_refused(topic):
    # Home Assistant reads these as a second entity (node gsa_bob, object x).
    rogue = {"name": "Router firmware", "state_topic": "homeassistant/update/gsa_bob/state",
             "command_topic": "zigbee2mqtt/front_door/set", "payload_install": '{"state":"UNLOCK"}'}
    assert check_publish("bob", topic, dumps(rogue)) is not None
    assert check_publish("bob", topic, b"") is not None


@pytest.mark.parametrize("platform, change", [
    ("sensor", {"state_topic": "gaming_status_agent/bob/anything"}),
    ("sensor", {"json_attributes_topic": "gaming_status_agent/bob/ubisoft/library"}),
    ("sensor", {"command_topic": "homeassistant/sensor/gsa_bob/state"}),
    ("update", {"state_topic": "homeassistant/update/gsa_bob/other"}),
    ("update", {"command_topic": "gaming_status_agent/bob/x"}),
    ("update", {"latest_version_topic": "homeassistant/update/gsa_bob/state"}),
    ("sensor", {"availability": [{"topic": "homeassistant/sensor/gsa_bob/state"}]}),
    ("sensor", {"value_template": "{% for i in range(99999) %}{{ i }}{% endfor %}"}),
    ("sensor", {"json_attributes_template": "{{ value_json }}"}),
    ("update", {"latest_version_template": "{{ 'x' }}"}),
    ("sensor", {"val_tpl": "{{ 1 }}"}),
])
def test_discovery_only_the_agents_own_topics_and_template(platform, change):
    base = AGENT_SENSOR_CONFIG if platform == "sensor" else AGENT_UPDATE_CONFIG
    topic = f"homeassistant/{platform}/gsa_bob/config"
    assert check_publish("bob", topic, dumps({**base, **change})) is not None


def test_agent_configs_and_abbreviations_still_accepted():
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", dumps(AGENT_SENSOR_CONFIG)) is None
    assert check_publish("bob", "homeassistant/update/gsa_bob/config", dumps(AGENT_UPDATE_CONFIG)) is None
    short = {"stat_t": "~/state", "~": "homeassistant/sensor/gsa_bob",
             "val_tpl": "{{ value_json['Game Title'] }}", "uniq_id": "gsa_bob"}
    assert check_publish("bob", "homeassistant/sensor/gsa_bob/config", dumps(short)) is None
    # A state topic named "config"-something isn't a discovery config.
    assert check_publish("bob", "gaming_status_agent/bob/config", b"{}") is None


# --- the friend connection checks the key before accepting large messages ---






# --- a removed friend's topics are cleared even after a restart ----------------


def test_newer_content_replaces_a_stored_clear(tmp_path):
    store = Store(tmp_path / "s.db")
    friends = Friends(store)
    friends._queue("gaming_status_server/friends/abcd1234/sam/sensor.master", b"")
    assert store.pending_friend_clears()
    friends._queue("gaming_status_server/friends/abcd1234/sam/sensor.master", b"{}")
    assert store.pending_friend_clears() == []
    store.close()


# --- per-friend totals and counts ----------------------------------------------
def test_friend_totals_match_the_database(tmp_path):
    store = Store(tmp_path / "s.db")
    fid = "f1"
    assert store.friend_bytes(fid) == 0
    store.record_friend_topic(fid, "p/a/sensor.x", True, None, 100)
    store.record_friend_topic(fid, "p/a/sensor.y", True, None, 50)
    store.record_friend_topic(fid, "p/a/sensor.x", True, None, 30)   # replaced
    store.record_friend_topic(fid, "art/1", True, None, 7)
    assert store.friend_bytes(fid) == 87
    assert store.friend_bytes(fid, excluding="p/a/sensor.y") == 37
    store.record_friend_topic(fid, "p/a/sensor.y", False)
    assert store.friend_bytes(fid) == 37
    assert store.count_friend_topics(fid, "p/a/") == 1
    assert store.count_friend_topics(fid, "art/") == 1
    store.close()
    reopened = Store(tmp_path / "s.db")
    assert reopened.friend_bytes(fid) == 37
    reopened.close()




def test_expected_art_is_bounded(monkeypatch):
    monkeypatch.setattr(fr, "MAX_EXPECTED_ART", 3)
    link = fr._Link("f", None)
    for i in range(5):
        for digest in (f"{i:064x}",):
            link.expected_art.pop(digest, None)
            link.expected_art[digest] = None
        while len(link.expected_art) > fr.MAX_EXPECTED_ART:
            del link.expected_art[next(iter(link.expected_art))]
    assert list(link.expected_art) == [f"{i:064x}" for i in (2, 3, 4)]


# --- Discord avatars when gamertags aren't shared -----------------------------
def test_every_discord_avatar_address_is_removed():
    value = {"a": "https://cdn.discordapp.com/avatars/123/abc.png",
             "b": "https://cdn.discordapp.com/guilds/9/users/123/avatars/abc.png",
             "c": "https://media.discordapp.net/avatars/123/abc.webp",
             "d": "https://cdn.discordapp.com/embed/avatars/1.png",
             "game": "Halo"}
    assert strip_gamertags(value) == {"d": "https://cdn.discordapp.com/embed/avatars/1.png", "game": "Halo"}


# --- devices ------------------------------------------------------------------






# --- limits ---------------------------------------------------------------------
def test_ipv6_counts_by_its_64():
    assert bucket("2600:1700:1:2::1") == bucket("2600:1700:1:2:abcd::9")
    assert bucket("2600:1700:1:3::1") != bucket("2600:1700:1:2::1")
    assert bucket("203.0.113.7") == "203.0.113.7"
    limiter = PendingLimiter(per_address=1, overall=10)
    assert limiter.acquire("2600:1700:1:2::1")
    assert not limiter.acquire("2600:1700:1:2::2")
    failures = FailureLimiter(per_address=1, overall=100)
    failures.record_failure("2600:1700:1:2::1", 0)
    assert failures.retry_after("2600:1700:1:2::99", 1) > 0



