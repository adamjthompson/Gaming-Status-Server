"""Which MQTT topics a device may use.

Each paired device reports as one Agent profile and may only publish or
subscribe under that profile's topics, the same ones Gaming Status Agent
uses over MQTT today:

  homeassistant/sensor/gsa_<profile>/...   the sensor (config, state)
  homeassistant/update/gsa_<profile>/...   the update entity (config, state, install)
  gaming_status_agent/<profile>/...        the Ubisoft library and icons

Home Assistant discovery configs are checked too, so a device can't create
an entity that reads or commands another device's topics, or claim another
device's unique IDs.
"""

from __future__ import annotations

import json
import re

MAX_TOPIC_LENGTH = 256

# Discovery keys that name a topic: the full forms end in "_topic", their
# abbreviations end in "_t", and availability entries use "topic" or "t".
_TOPIC_KEY = re.compile(r"(^|_)(topic|t)$")


def sanitize_profile(name: object) -> str:
    """The Agent's sanitize_topic_part: lower case, [a-z0-9_] only, never empty."""
    cleaned = re.sub(r"[^a-z0-9_]", "_", str(name).strip().lower().replace(" ", "_"))
    cleaned = cleaned.strip("_")
    return cleaned or "user"


def namespace(profile: str) -> tuple[str, ...]:
    return (
        f"homeassistant/sensor/gsa_{profile}/",
        f"homeassistant/update/gsa_{profile}/",
        f"gaming_status_agent/{profile}/",
    )


def discovery_config_topics(profile: str) -> tuple[str, ...]:
    return (
        f"homeassistant/sensor/gsa_{profile}/config",
        f"homeassistant/update/gsa_{profile}/config",
    )


def topic_allowed(profile: str, topic: object) -> bool:
    if not isinstance(topic, str) or not topic or len(topic) > MAX_TOPIC_LENGTH:
        return False
    if any(ch in topic for ch in "+#\x00"):
        return False
    for prefix in namespace(profile):
        if topic.startswith(prefix) and len(topic) > len(prefix):
            return True
    return False


def check_publish(profile: str, topic: object, payload: bytes) -> str | None:
    """None if the device may publish this, otherwise the reason it may not."""
    if not topic_allowed(profile, topic):
        return "That topic belongs to another device or isn't a Gaming Status Agent topic."
    if topic in discovery_config_topics(profile) and payload:
        return _check_discovery(profile, payload)
    return None


def _check_discovery(profile: str, payload: bytes) -> str | None:
    try:
        config = json.loads(payload)
    except ValueError:
        return "The discovery config isn't valid JSON."
    if not isinstance(config, dict):
        return "The discovery config must be a JSON object."

    base = config.get("~")
    if base is not None and not (isinstance(base, str) and topic_allowed(profile, base.rstrip("/") + "/x")):
        return "The discovery config's base topic (~) is outside this device's topics."

    problem = _check_topics(profile, config, base)
    if problem:
        return problem

    unique_id = config.get("unique_id", config.get("uniq_id"))
    if unique_id is not None and not _owned(str(unique_id), f"gsa_{profile}"):
        return "The discovery config's unique_id belongs to another device."
    for key in ("default_entity_id", "object_id", "obj_id"):
        value = config.get(key)
        if value is not None and not _owned(str(value).split(".", 1)[-1], f"gsa_{profile}"):
            return f"The discovery config's {key} belongs to another device."

    device = config.get("device", config.get("dev"))
    if device is not None:
        if not isinstance(device, dict):
            return "The discovery config's device must be an object."
        identifiers = device.get("identifiers", device.get("ids", []))
        if isinstance(identifiers, str):
            identifiers = [identifiers]
        if not isinstance(identifiers, list) or not all(
            _owned(str(i), f"gsa_client_{profile}") for i in identifiers
        ):
            return "The discovery config's device identifiers belong to another device."
        if device.get("connections", device.get("cns")):
            return "The discovery config's device can't list connections."
    return None


def _check_topics(profile: str, node: object, base: str | None) -> str | None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and _TOPIC_KEY.search(key):
                if not isinstance(value, str):
                    return f"The discovery config's {key} must be a string."
                if not topic_allowed(profile, _expand(value, base)):
                    return f"The discovery config's {key} is outside this device's topics."
            elif isinstance(value, (dict, list)):
                problem = _check_topics(profile, value, base)
                if problem:
                    return problem
    elif isinstance(node, list):
        for item in node:
            problem = _check_topics(profile, item, base)
            if problem:
                return problem
    return None


def _expand(topic: str, base: str | None) -> str:
    """Home Assistant's ~ substitution, at either end of a topic."""
    if base is None:
        return topic
    if topic.startswith("~"):
        return base + topic[1:]
    if topic.endswith("~"):
        return topic[:-1] + base
    return topic


def _owned(value: str, owner: str) -> bool:
    """value is owner itself or owner followed by _ (gsa_bob, gsa_bob_update, not gsa_bobby)."""
    return value == owner or value.startswith(owner + "_")
