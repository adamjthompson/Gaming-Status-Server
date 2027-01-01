"""Which MQTT topics a device may use.

Each paired device reports as one Agent profile and may only publish or
subscribe under that profile's topics, the same ones Gaming Status Agent
uses over MQTT today:

  homeassistant/sensor/gsa_<profile>/...   the sensor (config, state)
  homeassistant/update/gsa_<profile>/...   the update entity (config, state, install)
  gaming_status_agent/<profile>/...        the Ubisoft library and icons

Home Assistant discovery configs are checked too: a device has exactly two
(its sensor and its update entity), each may only use the exact topics and
template the Agent uses, and it can't claim another device's IDs. A device
can't put links or pictures into what Home Assistant shows, and each kind of
message has a size limit.
"""

from __future__ import annotations

import re

from .jsonutil import load_json

MAX_TOPIC_LENGTH = 256

# Size limits by topic. Discovery configs and states are small; the Ubisoft
# library is the largest message, and the Agent sends icons of up to 256 KiB.
MAX_CONFIG = 16 * 1024
MAX_STATE = 64 * 1024
MAX_ICON = 256 * 1024
MAX_LIBRARY = 1024 * 1024

# Keys that make Home Assistant show a picture or a link. A device could use
# them to show a fake "update available" link, or a picture that tells
# another site who opened the dashboard. The agents don't send any of them,
# except the update entity's release_url, which must be an Agent release or,
# from the Steam Deck plugin 0.3.4 to 0.4.0, a release in its old repo.
_LINK_KEYS = {"entity_picture", "ent_pic", "entity_picture_local", "configuration_url", "cu",
              "release_url", "rel_u", "via_device", "via_device_id"}
RELEASE_URL_PREFIXES = (
    "https://github.com/adamjthompson/Gaming-Status-Agent/",
    "https://github.com/adamjthompson/Gaming-Status-Decky/",
)
_UPDATE_STATE_KEYS = {"installed_version", "latest_version", "title", "release_summary",
                      "release_url", "in_progress", "update_percentage"}

# Discovery keys that name a topic: the full forms end in "_topic", their
# abbreviations end in "_t", and availability entries use "topic" or "t".
_TOPIC_KEY = re.compile(r"(^|_)(topic|t)$")
# Discovery keys holding a template, which Home Assistant renders.
_TEMPLATE_KEY = re.compile(r"(_template|_tpl)$")
# The only template the Agents send: the sensor's state is the game's title.
AGENT_VALUE_TEMPLATE = "{{ value_json['Game Title'] }}"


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


def _allowed_config_topics(profile: str, platform: str) -> dict[str, str]:
    """The topic keys a discovery config may set, and the one topic each may
    name: exactly what the Agent uses, so an entity can only ever read this
    device's own checked state, never a topic whose payload isn't checked."""
    if platform == "update":
        state = f"homeassistant/update/gsa_{profile}/state"
        install = f"homeassistant/update/gsa_{profile}/install"
        return {"state_topic": state, "stat_t": state, "command_topic": install, "cmd_t": install}
    state = f"homeassistant/sensor/gsa_{profile}/state"
    return {"state_topic": state, "stat_t": state,
            "json_attributes_topic": state, "json_attr_t": state}


def _is_discovery_config(topic: str) -> bool:
    """A topic Home Assistant reads as a discovery config, including the
    homeassistant/<component>/<node_id>/<object_id>/config form."""
    return topic.startswith("homeassistant/") and topic.endswith("/config")


def topic_allowed(profile: str, topic: object) -> bool:
    if not isinstance(topic, str) or not topic or len(topic) > MAX_TOPIC_LENGTH:
        return False
    if any(ch in topic for ch in "+#\x00"):
        return False
    for prefix in namespace(profile):
        if topic.startswith(prefix) and len(topic) > len(prefix):
            return True
    return False


def max_payload(profile: str, topic: str) -> int:
    """The largest payload a device may publish to one of its topics."""
    if topic in discovery_config_topics(profile):
        return MAX_CONFIG
    if topic.startswith(f"gaming_status_agent/{profile}/ubisoft/icon/"):
        return MAX_ICON
    if topic.startswith(f"gaming_status_agent/{profile}/"):
        return MAX_LIBRARY
    return MAX_STATE


def check_publish(profile: str, topic: object, payload: bytes) -> str | None:
    """None if the device may publish this, otherwise the reason it may not."""
    try:
        return _check_publish(profile, topic, payload)
    except RecursionError:
        return "That message is nested too deeply."


def _check_publish(profile: str, topic: object, payload: bytes) -> str | None:
    if not topic_allowed(profile, topic):
        return "That topic belongs to another device or isn't a Gaming Status Agent topic."
    limit = max_payload(profile, topic)
    if len(payload) > limit:
        return f"That message is too large for {topic} (at most {limit // 1024} KiB)."
    if _is_discovery_config(topic) and topic not in discovery_config_topics(profile):
        # Home Assistant would read homeassistant/update/gsa_<p>/x/config as
        # a second, unchecked entity (node gsa_<p>, object x).
        return "A device may only publish its own sensor's and update entity's discovery configs."
    if not payload:
        return None  # removing an entity or a stored message is always allowed
    if topic in discovery_config_topics(profile):
        return _check_discovery(profile, topic, payload)
    if topic == f"homeassistant/update/gsa_{profile}/state":
        return _check_update_state(payload)
    if topic.startswith(f"homeassistant/sensor/gsa_{profile}/"):
        return _check_sensor_state(payload)
    return None


# What Home Assistant would show as a link in an update's notes: a full
# address, a www. one, a Markdown link ([text](address), [text][name], or
# the [name]: address it refers to), or HTML.
_LINK_TEXT = re.compile(r"://|www\.|\]\s*[(\[:]|<", re.IGNORECASE)


def _json_object(payload: bytes) -> dict | None:
    try:
        value = load_json(payload)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _check_sensor_state(payload: bytes) -> str | None:
    # The sensor's attributes come from this JSON, and Home Assistant shows an
    # entity_picture_local or entity_picture attribute as the entity's picture.
    state = _json_object(payload)
    if state is not None and any(str(key).lower() in _LINK_KEYS for key in state):
        return "The state can't set a picture or a link."
    return None


def _check_update_state(payload: bytes) -> str | None:
    state = _json_object(payload)
    if state is None:
        return "The update entity's state must be a JSON object."
    unknown = set(state) - _UPDATE_STATE_KEYS
    if unknown:
        return f"The update entity's state can't include {', '.join(sorted(map(str, unknown)))}."
    url = state.get("release_url")
    if url is not None and not (isinstance(url, str) and url.startswith(RELEASE_URL_PREFIXES)):
        return ("The update entity's release_url must be a Gaming Status Agent "
                "release on GitHub.")
    for key in ("title", "release_summary"):
        text = state.get(key)
        if text is not None and (not isinstance(text, str) or len(text) > 255
                                 or _LINK_TEXT.search(text)):
            return f"The update entity's {key} must be short plain text, without links."
    return None


def _check_discovery(profile: str, topic: str, payload: bytes) -> str | None:
    try:
        config = load_json(payload)
    except ValueError:
        return "The discovery config isn't valid JSON."
    if not isinstance(config, dict):
        return "The discovery config must be a JSON object."

    base = config.get("~")
    if base is not None and not (isinstance(base, str) and topic_allowed(profile, base.rstrip("/") + "/x")):
        return "The discovery config's base topic (~) is outside this device's topics."

    platform = "update" if topic.startswith("homeassistant/update/") else "sensor"
    problem = _check_topics(_allowed_config_topics(profile, platform), config, base)
    if problem:
        return problem
    problem = _check_templates(config)
    if problem:
        return problem
    if _has_link_key(config):
        return "The discovery config can't set a picture, a link, or a parent device."

    # Exactly the IDs the Agent uses. Anything looser lets one device claim
    # another's: "steam" could take sensor.gsa_steam_deck.
    own_unique_id = f"gsa_{profile}_update" if platform == "update" else f"gsa_{profile}"
    unique_id = config.get("unique_id", config.get("uniq_id"))
    if unique_id is not None and str(unique_id) != own_unique_id:
        return f"The discovery config's unique_id must be {own_unique_id}."
    entity_id = config.get("default_entity_id")
    if entity_id is not None and str(entity_id) != f"{platform}.gsa_{profile}":
        return f"The discovery config's default_entity_id must be {platform}.gsa_{profile}."
    for key in ("object_id", "obj_id"):
        value = config.get(key)
        if value is not None and str(value) != f"gsa_{profile}":
            return f"The discovery config's {key} must be gsa_{profile}."

    device = config.get("device", config.get("dev"))
    if device is not None:
        if not isinstance(device, dict):
            return "The discovery config's device must be an object."
        identifiers = device.get("identifiers", device.get("ids", []))
        if isinstance(identifiers, str):
            identifiers = [identifiers]
        if not isinstance(identifiers, list) or any(str(i) != f"gsa_client_{profile}" for i in identifiers):
            return f"The discovery config's device identifiers must be gsa_client_{profile}."
        if device.get("connections", device.get("cns")):
            return "The discovery config's device can't list connections."
    return None


def _has_link_key(node: object) -> bool:
    if isinstance(node, dict):
        return any(str(key) in _LINK_KEYS or _has_link_key(value) for key, value in node.items())
    if isinstance(node, list):
        return any(_has_link_key(item) for item in node)
    return False


def _check_topics(allowed: dict[str, str], node: object, base: str | None, top: bool = True) -> str | None:
    """Every topic key must be one of allowed, set (at the top level) to
    exactly its topic. Topic keys elsewhere, such as availability entries,
    aren't allowed: the Agent doesn't use them."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and _TOPIC_KEY.search(key):
                if not top or key not in allowed:
                    return f"The discovery config can't set {key}."
                if not isinstance(value, str) or _expand(value, base) != allowed[key]:
                    return f"The discovery config's {key} must be {allowed[key]}."
            elif isinstance(value, (dict, list)):
                problem = _check_topics(allowed, value, base, False)
                if problem:
                    return problem
    elif isinstance(node, list):
        for item in node:
            problem = _check_topics(allowed, item, base, False)
            if problem:
                return problem
    return None


def _check_templates(node: object) -> str | None:
    """Home Assistant renders templates, so only the Agent's own is allowed."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and _TEMPLATE_KEY.search(key):
                if key not in ("value_template", "val_tpl") or value != AGENT_VALUE_TEMPLATE:
                    return f"The discovery config can't set {key} to that."
            elif isinstance(value, (dict, list)):
                problem = _check_templates(value)
                if problem:
                    return problem
    elif isinstance(node, list):
        for item in node:
            problem = _check_templates(item)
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
