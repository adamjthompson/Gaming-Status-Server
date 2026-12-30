"""Agents that report to the broker directly, over MQTT, for the web UI.

The Home Assistant link reads every Gaming Status Agent's discovery config,
sensor state, and update state from the broker it shares with Home
Assistant:

  homeassistant/sensor/gsa_<profile>/config   the device name
  homeassistant/sensor/gsa_<profile>/state    the game, and from Windows
                                              1.7.3 and Linux 1.4.3 on,
                                              Agent Status
  homeassistant/update/gsa_<profile>/config   whether it can install updates
                                              (a command topic: the Windows
                                              Agent, where it can replace
                                              itself)
  homeassistant/update/gsa_<profile>/state    installed and latest version,
                                              and whether it's installing

These come from whatever can log in to the broker, so every value is
checked and shortened. Nothing is stored: the broker keeps these messages
and sends them again whenever the link subscribes.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Iterable

from .jsonutil import load_json

if TYPE_CHECKING:
    from .relay import Relay
    from .store import Device, Store

# MQTT has no prefix wildcards, so these also bring other integrations'
# messages, which are dropped by topic before anything is parsed.
SUBSCRIPTIONS = (
    "homeassistant/sensor/+/config",
    "homeassistant/sensor/+/state",
    "homeassistant/update/+/config",
    "homeassistant/update/+/state",
)

_TOPIC = re.compile(r"homeassistant/(sensor|update)/gsa_([a-z0-9_]{1,100})/(config|state)")
_VERSION = re.compile(r"\d+(\.\d+){0,3}")
_DEVICE_NAME = re.compile(r"Gaming Status Agent \((.*)\)", re.DOTALL)

MAX_AGENTS = 500
MAX_CONFIG = 16 * 1024
MAX_STATE = 64 * 1024
MAX_TEXT = 100
MAX_GAME = 200

# How long a paired device must have been disconnected before a running sensor
# counts as reporting over MQTT: its last messages through the Server can
# still be on their way back from the broker.
SETTLE_SECONDS = 10


def _text(value: object, limit: int = MAX_TEXT) -> str | None:
    """A short, single-line string, or None for anything else."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    text = " ".join(str(value).split())[:limit]
    return text or None


def _known(value: object, limit: int = MAX_TEXT) -> str | None:
    """Like _text, with the Agent's "None" placeholder as None."""
    text = _text(value, limit)
    return None if text in (None, "None") else text


def newer(latest: str | None, current: str | None) -> bool:
    """Whether version latest is newer than current. False when either
    isn't a plain dotted version."""
    if not latest or not current or not _VERSION.fullmatch(latest) or not _VERSION.fullmatch(current):
        return False
    return tuple(map(int, latest.split("."))) > tuple(map(int, current.split(".")))


def _json_object(payload: bytes, limit: int) -> dict | None:
    if len(payload) > limit:
        return None
    try:
        data = load_json(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass
class MqttAgent:
    profile: str
    has_config: bool = False
    name: str | None = None
    game: str | None = None
    launcher: str | None = None
    machine: str | None = None
    os: str | None = None
    agent: str | None = None
    agent_version: str | None = None
    # "Running", "Stopped", or None for an Agent too old to say.
    agent_status: str | None = None
    installed_version: str | None = None
    latest_version: str | None = None
    # The update entity has Install: the Agent can replace itself.
    can_install: bool = False
    update_in_progress: bool = False
    # What the Agent says about its update, as when an install waits for a
    # game to end.
    update_note: str | None = None
    # When a state arrived live. None for one the broker had stored, whose
    # age isn't known.
    seen_at: float | None = None

    def status(self) -> str:
        if self.agent_status == "Running":
            return "online"
        if self.agent_status == "Stopped":
            return "offline"
        return "unknown"

    def version(self) -> str | None:
        return self.installed_version or self.agent_version

    def update_available(self) -> bool:
        return newer(self.latest_version, self.version())

    def update_json(self) -> dict:
        """What the web UI shows about updates, for paired devices too."""
        return {
            "latest_version": self.latest_version,
            "update_available": self.update_available(),
            "can_install": self.can_install,
            "update_in_progress": self.update_in_progress,
            "update_note": self.update_note,
        }

    def as_json(self) -> dict:
        return {
            "profile": self.profile,
            "name": self.name or self.profile,
            "status": self.status(),
            "game": self.game,
            "launcher": self.launcher,
            "machine": self.machine,
            "os": self.os,
            "agent": self.agent,
            "version": self.version(),
            "seen_at": self.seen_at,
            **self.update_json(),
        }


class MqttAgents:
    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._agents: dict[str, MqttAgent] = {}

    def message(self, topic: str, payload: bytes, retain: bool) -> bool:
        """Take a message from one of SUBSCRIPTIONS. Returns whether it was
        a Gaming Status Agent's."""
        match = _TOPIC.fullmatch(topic)
        if match is None:
            return False
        kind, profile, leaf = match.groups()
        agent = self._agents.get(profile)
        if agent is None:
            if not payload or len(self._agents) >= MAX_AGENTS:
                return True
            agent = self._agents[profile] = MqttAgent(profile)
        if kind == "sensor" and leaf == "config":
            self._config(agent, payload)
        elif kind == "sensor":
            self._state(agent, payload, retain)
        elif leaf == "config":
            self._update_config(agent, payload)
        else:
            self._update(agent, payload)
        if not agent.has_config and agent.agent_status is None and agent.game is None \
                and agent.installed_version is None and not agent.can_install:
            # Nothing left: the sensor was removed.
            del self._agents[profile]
        return True

    def _config(self, agent: MqttAgent, payload: bytes) -> None:
        if not payload:
            # An empty config removes the sensor from Home Assistant.
            agent.has_config = False
            agent.name = None
            return
        data = _json_object(payload, MAX_CONFIG)
        if data is None:
            return
        agent.has_config = True
        device = data.get("device") if isinstance(data.get("device"), dict) else data.get("dev")
        name = _text(device.get("name")) if isinstance(device, dict) else None
        if name:
            inner = _DEVICE_NAME.fullmatch(name)
            name = _text(inner.group(1)) if inner else name
        agent.name = name

    def _state(self, agent: MqttAgent, payload: bytes, retain: bool) -> None:
        data = _json_object(payload, MAX_STATE) if payload else None
        if data is None:
            if not payload:
                agent.game = agent.launcher = agent.agent_status = None
            return
        game = _known(data.get("Game Title"), MAX_GAME)
        agent.game = None if game == "Offline" else game
        agent.launcher = _known(data.get("Launcher")) if agent.game else None
        agent.machine = _known(data.get("Machine"))
        agent.os = _known(data.get("OS"))
        agent.agent = _known(data.get("Agent"))
        agent.agent_version = _known(data.get("Agent Version"))
        status = data.get("Agent Status")
        agent.agent_status = status if status in ("Running", "Stopped") else None
        if not retain:
            agent.seen_at = self._clock()

    def _update_config(self, agent: MqttAgent, payload: bytes) -> None:
        if not payload:
            # The update entity was removed, as when the update check is off.
            agent.can_install = False
            return
        data = _json_object(payload, MAX_CONFIG)
        if data is not None:
            command = data.get("command_topic", data.get("cmd_t"))
            agent.can_install = isinstance(command, str) and bool(command)

    def _update(self, agent: MqttAgent, payload: bytes) -> None:
        data = _json_object(payload, MAX_STATE) if payload else None
        if data is None:
            if not payload:
                agent.installed_version = agent.latest_version = None
                agent.update_in_progress = False
                agent.update_note = None
            return
        agent.installed_version = _known(data.get("installed_version"))
        agent.latest_version = _known(data.get("latest_version"))
        agent.update_in_progress = data.get("in_progress") is True
        agent.update_note = _text(data.get("release_summary"))

    def get(self, profile: str) -> MqttAgent | None:
        return self._agents.get(profile)

    def forget(self, profile: str) -> None:
        """Drop an Agent whose sensor was just removed."""
        self._agents.pop(profile, None)

    def as_json(self, exclude: Iterable[str] = ()) -> list[dict]:
        """The Agents Home Assistant has a sensor for, apart from the
        profiles in exclude (devices that report through the Server), by
        name."""
        skip = set(exclude)
        shown = [a for a in self._agents.values() if a.has_config and a.profile not in skip]
        return [a.as_json() for a in sorted(shown, key=lambda a: ((a.name or a.profile).lower(), a.profile))]

    def over_mqtt(self, device: Device, online: bool) -> bool:
        """Whether a paired device reports to the broker directly, as after
        choosing its MQTT broker again in the Agent. Its pairing is kept.

        online: it's connected to the Server. A device that isn't, but whose
        sensor says it's running, must be on the broker: the Server marks a
        sensor stopped when its device disconnects. One that's turned off
        counts as it last did (see remember()).
        """
        record = self._agents.get(device.profile)
        if device.revoked or online or record is None or not record.has_config:
            return False
        return device.over_mqtt or record.status() == "online"

    def remember(self, store: Store, relay: Relay) -> None:
        """Save which paired devices report over MQTT right now. Run every
        so often; connecting to the Server again clears it (relay.py)."""
        for device in store.devices():
            settled = device.last_seen is None or self._clock() - device.last_seen >= SETTLE_SECONDS
            if settled and not device.over_mqtt and self.over_mqtt(device, relay.online(device.id)):
                store.set_over_mqtt(device.id, True)
