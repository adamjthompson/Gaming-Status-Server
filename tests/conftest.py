from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gss.broker import Will
from gss.config import MqttSettings, Settings
from gss.relay import Relay
from gss.store import Store


class FakeSession:
    def __init__(self, broker: "FakeBroker", client_id: str, will: Will | None, device: str | None = None):
        self.broker = broker
        self.client_id = client_id
        self.will = will
        self.device = device
        self.subscriptions: set[str] = set()
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed_with: bool | None = None

    async def start(self) -> None:
        if self.broker.down:
            raise OSError("broker down")
        self.broker.sessions.append(self)

    async def publish(self, topic, payload, qos, retain) -> None:
        self.broker.published.append((topic, payload, retain))

    async def subscribe(self, topic) -> None:
        self.subscriptions.add(topic)

    async def unsubscribe(self, topic) -> None:
        self.subscriptions.discard(topic)

    async def messages(self):
        while True:
            yield await self.inbox.get()  # (topic, payload, retain)

    async def close(self, publish_will: bool) -> None:
        self.closed_with = publish_will
        if publish_will and self.will:
            self.broker.published.append((self.will.topic, self.will.payload, self.will.retain))


class FakeBroker:
    def __init__(self):
        self.down = False
        self.sessions: list[FakeSession] = []
        self.published: list[tuple[str, bytes, bool]] = []
        # Profiles whose sensor Home Assistant already has.
        self.existing_sensors: set[str] = set()

    def session(self, client_id, will, device=None):
        return FakeSession(self, client_id, will, device)

    async def sensor_exists(self, profile: str) -> bool:
        return self.down or profile in self.existing_sensors


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


async def eventually(condition, timeout: float = 2.0) -> None:
    """Wait for something the server does after the client has moved on."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not condition():
        if loop.time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path):
    s = Store(tmp_path / "server.db")
    yield s
    s.close()


@pytest.fixture
def broker() -> FakeBroker:
    return FakeBroker()


@pytest.fixture
def relay(store, broker, clock) -> Relay:
    return Relay(store, broker, clock=clock)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        mode="standalone",
        data_dir=tmp_path,
        mqtt=MqttSettings(host="localhost"),
        public_url="https://gaming.example.com",
        log_level="info",
        admin_allowed_clients=(),
        admin_allowed_hosts=(),
        admin_password=None,
    )
    values.update(overrides)
    return Settings(**values)
