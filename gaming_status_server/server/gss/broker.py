"""MQTT connections on behalf of remote devices.

Each connected device gets its own broker connection, carrying that
device's last will. If the Server itself stops without warning, the broker
still publishes every device's Offline state, just as it does for an Agent
connected to MQTT directly.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import ssl
from dataclasses import dataclass
from functools import partial
from typing import AsyncIterator, Protocol

import aiomqtt

from .config import MqttSettings

_LOG = logging.getLogger(__name__)

# How many messages can wait for a device that isn't reading them. An Agent is
# only ever sent the odd command, so more than this means it's stuck.
MAX_WAITING = 16


@dataclass(frozen=True)
class Will:
    topic: str
    payload: bytes
    qos: int = 1
    retain: bool = True


class BrokerSession(Protocol):
    async def start(self) -> None: ...
    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None: ...
    async def subscribe(self, topic: str) -> None: ...
    async def unsubscribe(self, topic: str) -> None: ...
    def messages(self) -> AsyncIterator[tuple[str, bytes, bool]]: ...
    async def close(self, publish_will: bool) -> None: ...


class Broker(Protocol):
    def session(self, client_id: str, will: Will | None, device: str | None = None) -> BrokerSession: ...
    async def sensor_exists(self, profile: str) -> bool: ...


def _payload_bytes(payload: object) -> bytes:
    if payload is None:
        return b""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    return str(payload).encode("utf-8")


class _DeviceQueue(asyncio.Queue):
    """The messages waiting for one device. New ones are dropped while it's
    full, so a device that sends itself messages and never reads them can't
    fill the Server's memory. That's logged once: aiomqtt would log a line
    for every message dropped."""

    def __init__(self, device: str, maxsize: int):
        super().__init__(maxsize)
        self._device = device
        self._warned = False

    def put_nowait(self, item) -> None:
        if not self.full():
            super().put_nowait(item)
        elif not self._warned:
            self._warned = True
            _LOG.warning("%s isn't reading its messages, so new ones for it are being dropped", self._device)


def _client(settings: MqttSettings, client_id: str, will: Will | None = None,
            device: str | None = None) -> aiomqtt.Client:
    """device is the paired device a connection is for, which limits how many
    messages can wait for it. The Server's own connections have no limit:
    the broker sends them thousands of stored messages at once."""
    limits: dict = {}
    if device is not None:
        limits = {"queue_type": partial(_DeviceQueue, device), "max_queued_incoming_messages": MAX_WAITING}
    tls_context = None
    if settings.tls:
        tls_context = ssl.create_default_context(cafile=settings.ca_cert or None)
    return aiomqtt.Client(
        hostname=settings.host,
        port=settings.port,
        username=settings.username,
        password=settings.password,
        identifier=client_id,
        keepalive=30,
        tls_context=tls_context,
        will=aiomqtt.Will(will.topic, will.payload, qos=will.qos, retain=will.retain) if will else None,
        **limits,
    )


class MqttSession:
    def __init__(self, settings: MqttSettings, client_id: str, will: Will | None, device: str | None = None):
        self._will = will
        self._client = _client(settings, client_id, will, device)
        self._started = False

    async def start(self) -> None:
        await self._client.__aenter__()
        self._started = True

    async def publish(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        await self._client.publish(topic, payload, qos=qos, retain=retain, timeout=10)

    async def subscribe(self, topic: str) -> None:
        await self._client.subscribe(topic, qos=1)

    async def unsubscribe(self, topic: str) -> None:
        await self._client.unsubscribe(topic)

    async def messages(self) -> AsyncIterator[tuple[str, bytes, bool]]:
        async for message in self._client.messages:
            yield str(message.topic), _payload_bytes(message.payload), bool(message.retain)

    async def close(self, publish_will: bool) -> None:
        if not self._started:
            return
        self._started = False
        try:
            if publish_will and self._will:
                await self.publish(self._will.topic, self._will.payload, self._will.qos, self._will.retain)
        finally:
            # A clean disconnect: the broker discards the will, which was
            # either just published or isn't wanted.
            await self._client.__aexit__(None, None, None)


class MqttBroker:
    def __init__(self, settings: MqttSettings):
        self._settings = settings

    def session(self, client_id: str, will: Will | None, device: str | None = None) -> MqttSession:
        return MqttSession(self._settings, client_id, will, device)

    async def sensor_exists(self, profile: str, timeout: float = 0.5) -> bool:
        """Whether Home Assistant already has this profile's sensor: its
        discovery config is stored on the broker, from an Agent connected
        directly or from an earlier pairing.

        If the broker can't be asked, the answer is yes, so a new device
        waits for approval rather than slipping through.

        The broker sends a stored message right after confirming the
        subscription, so on the local network half a second is plenty; the
        wait only runs out when there's no sensor.
        """
        topic = f"homeassistant/sensor/gsa_{profile}/config"
        try:
            async with _client(self._settings, f"gss-check-{secrets.token_hex(4)}") as client:
                await client.subscribe(topic, qos=0)
                try:
                    async with asyncio.timeout(timeout):
                        async for message in client.messages:
                            # Only the topic asked for: some brokers also replay
                            # other stored messages to a new client.
                            if message.topic.value == topic and message.payload:
                                return True
                except TimeoutError:
                    return False
        except Exception as err:  # noqa: BLE001 - any failure means "can't tell"
            _LOG.warning("Couldn't check for an existing sensor for %s: %s", profile, err)
        return True
