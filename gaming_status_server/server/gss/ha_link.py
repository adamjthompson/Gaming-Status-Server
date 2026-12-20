"""The Server's own messages to Home Assistant and Gaming Status, over MQTT.

  gaming_status_server/availability     online / offline (the will)
  gaming_status_server/state            the devices waiting for approval
  homeassistant/sensor/gaming_status_server/waiting_for_approval/config
                                        a "Devices waiting for approval"
                                        sensor, for automations
  gaming_status_server/assign/<profile> an approved device's sensor and the
                                        player its invite named; Gaming
                                        Status applies it, then clears it
  gaming_status/players                 (read) the players Gaming Status
                                        has, for the invite form

All retained, so a Home Assistant that starts later still gets them.
Devices can't publish on any of these: they're outside every device's
topics (topics.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Callable

from . import __version__
from .broker import Broker, BrokerSession, Will
from .store import Store

_LOG = logging.getLogger(__name__)

AVAILABILITY_TOPIC = "gaming_status_server/availability"
STATE_TOPIC = "gaming_status_server/state"
ASSIGN_PREFIX = "gaming_status_server/assign/"
PLAYERS_TOPIC = "gaming_status/players"
DISCOVERY_TOPIC = "homeassistant/sensor/gaming_status_server/waiting_for_approval/config"

CHECK_SECONDS = 2.0
RETRY_SECONDS = (1, 2, 5, 10, 30, 60)
CLOSE_TIMEOUT = 2
MAX_PLAYERS = 200


def discovery_config() -> dict:
    return {
        "name": "Devices waiting for approval",
        "unique_id": "gaming_status_server_waiting_for_approval",
        "default_entity_id": "sensor.gaming_status_server_waiting_for_approval",
        "icon": "mdi:account-clock",
        "state_topic": STATE_TOPIC,
        "value_template": "{{ value_json.waiting | count }}",
        "json_attributes_topic": STATE_TOPIC,
        "json_attributes_template": "{{ {'devices': value_json.waiting | map(attribute='label') | list} | tojson }}",
        "state_class": "measurement",
        "availability_topic": AVAILABILITY_TOPIC,
        "device": {
            "identifiers": ["gaming_status_server"],
            "name": "Gaming Status Server",
            "manufacturer": "Gaming Status",
            "model": "Gaming Status Server",
            "sw_version": __version__,
        },
    }


def parse_players(payload: bytes) -> list[str] | None:
    """The player names in a gaming_status/players message, or None if it
    isn't one (empty, or not the expected shape)."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    names = data.get("players") if isinstance(data, dict) else None
    if not isinstance(names, list):
        return None
    clean: list[str] = []
    for name in names[:MAX_PLAYERS]:
        text = " ".join(str(name).split())[:60]
        if text and text not in clean:
            clean.append(text)
    return sorted(clean, key=str.lower)


class HomeAssistantLink:
    def __init__(self, broker: Broker, store: Store, sleep: Callable = asyncio.sleep):
        self._broker = broker
        self._store = store
        self._sleep = sleep
        # The players Gaming Status reported; None until it has (an older
        # Gaming Status never does, and the invite form then hides the field).
        self.players: list[str] | None = None
        self.connected = False
        self._session: BrokerSession | None = None
        self._last_state: bytes | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def changed(self) -> None:
        """Check for news now instead of at the next regular check."""
        self._wake.set()

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        session, self._session = self._session, None
        if session is not None:
            try:
                # Offline: Home Assistant shows the sensor as unavailable. A
                # broker that doesn't answer mustn't hold up shutdown: the
                # Supervisor stops an app that takes more than 10 s.
                await asyncio.wait_for(session.close(publish_will=True), CLOSE_TIMEOUT)
            except Exception:  # noqa: BLE001 - shutting down anyway
                pass

    def state_payload(self) -> bytes:
        waiting = [
            {"id": d.id, "label": d.label, "profile": d.profile, "takes_over": d.takes_over}
            for d in self._store.waiting_for_approval()
        ]
        return json.dumps({"version": __version__, "waiting": waiting}, sort_keys=True).encode()

    async def _run(self) -> None:
        attempt = 0
        while True:
            session = self._broker.session(
                f"gss-server-{secrets.token_hex(4)}", Will(AVAILABILITY_TOPIC, b"offline")
            )
            try:
                await session.start()
                self._session = session
                self.connected = True
                attempt = 0
                self._last_state = None
                await session.publish(DISCOVERY_TOPIC, json.dumps(discovery_config()).encode(), 1, True)
                await session.publish(AVAILABILITY_TOPIC, b"online", 1, True)
                await session.subscribe(PLAYERS_TOPIC)
                reader = asyncio.create_task(self._read(session))
                try:
                    while True:
                        await self._publish_news(session)
                        if reader.done():
                            reader.result()  # raises what ended it
                            raise ConnectionError("the broker connection ended")
                        self._wake.clear()
                        try:
                            await asyncio.wait_for(self._wake.wait(), CHECK_SECONDS)
                        except asyncio.TimeoutError:
                            pass
                finally:
                    reader.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - reconnect on any broker trouble
                wait = RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)]
                attempt += 1
                _LOG.warning("Home Assistant link: %s. Trying again in %d s.", err or type(err).__name__, wait)
                self.connected = False
                if self._session is session:
                    self._session = None
                try:
                    await session.close(publish_will=False)
                except Exception:  # noqa: BLE001
                    pass
                await self._sleep(wait)

    async def _read(self, session: BrokerSession) -> None:
        async for topic, payload, _retain in session.messages():
            if topic == PLAYERS_TOPIC:
                players = parse_players(payload)
                if players is not None:
                    self.players = players

    async def _publish_news(self, session: BrokerSession) -> None:
        state = self.state_payload()
        if state != self._last_state:
            await session.publish(STATE_TOPIC, state, 1, True)
            self._last_state = state
        for device_id, profile, player, new_player in self._store.pending_assignments():
            message = {
                "sensor_unique_id": f"gsa_{profile}",
                "sensor": f"sensor.gsa_{profile}",
                "player": player,
                "new_player": new_player,
            }
            await session.publish(ASSIGN_PREFIX + profile, json.dumps(message).encode(), 1, True)
            self._store.assignment_sent(device_id)
            _LOG.info("Asked Gaming Status to add sensor.gsa_%s to player %s", profile, player)
