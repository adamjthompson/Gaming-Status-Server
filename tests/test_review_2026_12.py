"""Fixes from the December 2026 review: each test names what it guards."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest
from aiohttp import encode_basic_auth, web

from gss import friends as fr
from gss import relay as relay_module
from gss.admin_app import create_admin_app
from gss.checkpoint import checkpoint
from gss.friends import FriendError, clean_value
from gss.ha_link import APPROVE_TOPIC, PLAYERS_TOPIC, HomeAssistantLink
from gss.jsonutil import load_json
from gss.page_proxy import UNPROVEN_MAX_MISSES
from gss.public_app import create_public_app
from gss.ratelimit import FailureLimiter
from gss.store import Store
from gss.topics import check_publish

from .conftest import eventually, make_settings
from .test_friends import pair, sensor  # noqa: F401 - pair is a fixture
from .test_public_app import connect
from .test_public_app import pair as pair_device
from .test_public_page import KEY, SCRIPT, client, ha, ha_url, page, page_clock  # noqa: F401 - fixtures

DEEP = "[" * 200_000
# Shallow enough to be read, deep enough to break code that walks it.
NESTED = '{"a":' * 5_000 + "1" + "}" * 5_000


# --- messages nested too deeply ------------------------------------------------

def test_deep_json_is_just_bad_json():
    with pytest.raises(ValueError):
        load_json(DEEP)
    assert load_json(b'{"a": [1]}') == {"a": [1]}


@pytest.mark.parametrize("text", [DEEP, NESTED])
def test_deep_payloads_are_refused_or_passed_unread(text):
    config = "homeassistant/sensor/gsa_bob/config"
    assert check_publish("bob", config, text[:16_000].encode()) is not None
    # Never raises, whatever the topic.
    for topic in ("homeassistant/sensor/gsa_bob/state", "homeassistant/update/gsa_bob/state",
                  "gaming_status_agent/bob/library"):
        check_publish("bob", topic, text.encode())


async def test_a_bad_message_doesnt_end_the_home_assistant_link(store, broker, monkeypatch):
    link = HomeAssistantLink(broker, store)
    link.start()
    try:
        await eventually(lambda: broker.sessions and APPROVE_TOPIC in broker.sessions[0].subscriptions)
        inbox = broker.sessions[0].inbox
        inbox.put_nowait((PLAYERS_TOPIC, DEEP.encode(), True))
        inbox.put_nowait((APPROVE_TOPIC, DEEP.encode(), True))

        # Even a mistake in the Server's own handling is only that message's.
        def broken(payload):
            raise RuntimeError("boom")

        monkeypatch.setattr(link, "approve", broken)
        inbox.put_nowait((APPROVE_TOPIC, b"{}", True))
        await eventually(lambda: broker.published.count((APPROVE_TOPIC, b"", True)) == 2)
        inbox.put_nowait((PLAYERS_TOPIC, json.dumps({"players": ["Maya"]}).encode(), True))
        await eventually(lambda: link.players)
        assert len(broker.sessions) == 1            # never reconnected
    finally:
        await link.close()


async def test_a_devices_deep_message_gets_an_answer(aiohttp_client, store, relay, clock):
    http = await aiohttp_client(create_public_app(store, relay, clock=clock))
    paired = await pair_device(http, store, clock)
    ws, welcome = await connect(http, paired["token"])
    assert welcome["type"] == "welcome"
    await ws.send_str(DEEP)
    assert (await ws.receive_json())["code"] == "bad_request"
    await ws.send_json({"type": "ping"})
    assert (await ws.receive_json())["type"] == "pong"
    await ws.close()


# --- addresses written to get past the image check ------------------------------

@pytest.mark.parametrize("text", [
    "h\nttps://evil.example/x.png", "\x01https://evil.example/x.png", "\\\\evil.example/x.png",
    "/\\evil.example/x.png", "\t//evil.example/x.png", "https:\\\\evil.example/x.png", "java\tscript:alert(1)",
    "https://evil.example\\.steamstatic.com/x.png", "https://evil.example\\@steamstatic.com/x.png",
    "/local/gaming_status_cache/a.png\n",
])
def test_disguised_addresses_are_removed(text):
    assert clean_value({"icon": text, "game": "Hades"}) == {"game": "Hades"}


def test_ordinary_text_is_kept():
    kept = {"a": "Line one\nLine two", "b": "Tom Clancy\u2019s\tThe Division", "c": "50% off: http is fine here",
            "d": "https://shared.fastly.steamstatic.com/a.jpg"}
    assert clean_value(kept) == kept


# --- links in update notes ------------------------------------------------------

@pytest.mark.parametrize("text", ["See www.evil.example", "WWW.evil.example", "[Read more][1]", "[1]: //evil.example",
                                  "[x](//evil.example)", "https://evil.example", "<b>hi</b>"])
def test_update_notes_cant_hold_links(text):
    topic = "homeassistant/update/gsa_bob/state"
    assert check_publish("bob", topic, json.dumps({"release_summary": text}).encode()) is not None


def test_plain_update_notes_are_fine():
    topic = "homeassistant/update/gsa_bob/state"
    text = "The update installs when the current game ends. [Beta] 1.7.5 (Windows)"
    assert check_publish("bob", topic, json.dumps({"release_summary": text}).encode()) is None


# --- wrong codes and passwords --------------------------------------------------

def test_many_addresses_cant_lock_out_everyone():
    limiter = FailureLimiter()
    for n in range(100):
        for _ in range(10):
            limiter.record_failure(f"198.51.100.{n}", 0)
    assert limiter.retry_after("198.51.100.1", 1) > 0
    assert limiter.retry_after("203.0.113.5", 1) == 0
    assert limiter.retry_after("198.51.100.1", 16 * 60) == 0
    assert not limiter._by_address and not limiter._all


async def test_wrong_admin_passwords_are_limited(aiohttp_client, tmp_path, store, relay, clock):
    admin = await aiohttp_client(create_admin_app(make_settings(tmp_path, admin_password="right"), store, relay, clock))
    right = {"Authorization": encode_basic_auth("admin", "right")}
    wrong = {"Authorization": encode_basic_auth("admin", "wrong")}
    for _ in range(20):
        assert (await admin.get("/api/status")).status == 401          # no password yet: not a guess
    for _ in range(10):
        assert (await admin.get("/api/status", headers=wrong)).status == 401
    resp = await admin.get("/api/status", headers=right)
    assert resp.status == 429 and int(resp.headers["Retry-After"]) > 0
    clock.now += 16 * 60
    assert (await admin.get("/api/status", headers=right)).status == 200


# --- the public page ------------------------------------------------------------

async def test_random_keys_from_many_addresses_leave_room_for_the_right_one(client, ha, page_clock):
    data = "/api/gaming_status/public.json"
    assert (await client.get(f"{data}?key={KEY}")).status == 200
    page_clock.now += 61                                              # its copy has expired
    ha.hits.clear()
    statuses = [
        (await client.get(f"{data}?key=random{i}", headers={"CF-Connecting-IP": f"203.0.113.{i % 10}"})).status
        for i in range(120)
    ]
    assert len(ha.hits) == UNPROVEN_MAX_MISSES and 503 in statuses
    assert (await client.get(f"{data}?key={KEY}", headers={"CF-Connecting-IP": "198.51.100.1"})).status == 200
    # So does the page without a key.
    assert (await client.get("/gaming_status/public", headers={"CF-Connecting-IP": "198.51.100.1"})).status == 200


async def test_made_up_files_leave_room_too(client, ha):
    for i in range(120):
        await client.get(f"/gaming_status/public/avatar/a{i}", headers={"CF-Connecting-IP": f"203.0.113.{i % 10}"})
    assert len(ha.hits) == UNPROVEN_MAX_MISSES
    assert (await client.get("/gaming_status/public", headers={"CF-Connecting-IP": "198.51.100.1"})).status == 200


async def test_made_up_artwork_versions_share_a_copy(client, ha, page):
    path = "/local/gaming_status_cache/hades_cover.jpg"
    for version in ("x1", "x2", "../3", "1e9", ""):
        assert (await client.get(path, params={"v": version})).status == 200
    assert ha.hits == [path]
    # Numbers could be made up as well, so all visitors' are limited.
    page.image_miss_limiter.limit = 3
    statuses = [(await client.get(f"{path}?v={i}")).status for i in range(5)]
    assert statuses == [200, 200, 503, 503, 503]


async def test_many_covers_dont_push_out_the_script(client, ha, page):
    script = "/gaming_status/public/script/cards.js?v=2026.12.14"
    await client.get(script)
    page._images.max_entries = 3
    for i in range(10):
        await client.get(f"/local/gaming_status_cache/g{i}.jpg?v=1")
    ha.hits.clear()
    assert await (await client.get(script)).read() == SCRIPT
    assert ha.hits == [] and len(page._images) == 3


async def test_only_text_is_compressed_and_only_once(client, page, monkeypatch):
    from gss import page_proxy

    photo = b"\x89PNG" + bytes(5000)
    svg = b"<svg>" + b" " * 5000 + b"</svg>"
    entries = {".png": ("image/png", photo), ".svg": ("image/svg+xml", svg)}

    async def fetch(path, qs, keep):
        kind, body = entries[path[-4:]]
        return page_proxy._Entry(200, {"Content-Type": kind}, body, page.clock() + keep)

    monkeypatch.setattr(page, "_fetch", fetch)
    calls = []
    real = page_proxy.gzip.compress
    monkeypatch.setattr(page_proxy.gzip, "compress", lambda *a: calls.append(1) or real(*a))
    headers = {"Accept-Encoding": "gzip"}
    resp = await client.get("/local/gaming_status_cache/a.png", headers=headers)
    assert "Content-Encoding" not in resp.headers and await resp.read() == photo
    for _ in range(3):
        resp = await client.get("/local/gaming_status_cache/a.svg", headers=headers)
        assert resp.headers["Content-Encoding"] == "gzip" and "Accept-Encoding" in resp.headers["Vary"]
        assert await resp.read() == svg
    assert calls == [1]
    # A browser that can't read it gets it as it is.
    resp = await client.get("/local/gaming_status_cache/a.svg", headers={"Accept-Encoding": "identity"})
    assert "Content-Encoding" not in resp.headers and await resp.read() == svg


# --- stopping -------------------------------------------------------------------

async def test_stopping_doesnt_wait_for_each_device(relay, monkeypatch):
    monkeypatch.setattr(relay_module, "SHUTDOWN_TIMEOUT", 0.2)
    closed = []

    class Socket:
        def __init__(self, hangs):
            self.hangs = hangs

        async def close(self, **_):
            if self.hangs:
                await asyncio.sleep(30)
            closed.append(self)

    for n in range(6):
        relay._sessions[str(n)] = relay_module.Session(None, Socket(hangs=n < 3))
    started = time.monotonic()
    await relay.shutdown()
    assert time.monotonic() - started < 2 and len(closed) == 3


# --- friends --------------------------------------------------------------------

async def test_reconnecting_keeps_a_friends_limit(pair):  # noqa: F811
    host, guest, *_ = pair
    friend = host.store.friends()[0]
    before = host.friends._throttles[friend.id]
    await host.friends._links[friend.id].ws.close()
    await eventually(lambda: not host.friends.connected(friend.id))
    await eventually(lambda: host.friends.connected(friend.id), timeout=5)
    assert host.friends._throttles[friend.id] is before


async def test_a_friends_invite_code_isnt_sent_on(aiohttp_server, tmp_path):
    seen = []

    async def moved(request):
        raise web.HTTPTemporaryRedirect("/elsewhere")

    async def elsewhere(request):
        seen.append(await request.text())
        return web.json_response({})

    app = web.Application()
    app.router.add_post("/api/v1/friend/pair", moved)
    app.router.add_post("/elsewhere", elsewhere)
    server = await aiohttp_server(app)
    store = Store(tmp_path / "f.db")
    friends = fr.Friends(store)
    try:
        with pytest.raises(FriendError):
            await friends.connect(f"http://127.0.0.1:{server.port}/friend/7K4M-2QXP", "Alex")
        assert seen == []
    finally:
        await friends.close()
        store.close()


def add_friend(store):
    friend = store.add_guest_friend("Alex", "https://alex.example.com", fr.FRIEND_KEY_PREFIX + "x" * 40, 1.0)
    return friend, f"{fr.FRIEND_ART_PREFIX}{friend.ref}/", f"{fr.FRIENDS_PREFIX}{friend.ref}/sam/sensor."


async def test_unused_friend_images_are_cleared(tmp_path):
    store = Store(tmp_path / "f.db")
    friends = fr.Friends(store)
    friend, art, sensors = add_friend(store)
    store.record_friend_topic(friend.id, sensors + "a", True, "1" * 64, 10, {"a" * 64, "b" * 64})
    for name in "abc":
        store.record_friend_topic(friend.id, art + name * 64, True, None, 100)
    friends._prune_art(friend)
    assert friends.take_outbox() == [(art + "c" * 64, b"")]
    assert set(store.friend_topics(friend.id)) == {sensors + "a", art + "a" * 64, art + "b" * 64}
    store.close()


async def test_images_from_before_the_update_wait_until_theyre_known(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    friend, art, sensors = add_friend(store)
    store.record_friend_topic(friend.id, sensors + "a", True, "1" * 64, 10)
    store.record_friend_topic(friend.id, art + "a" * 64, True, None, 100)
    store.close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE friend_topics DROP COLUMN art")            # as an older version left it
    db.commit()
    db.close()
    store = Store(path)
    friends = fr.Friends(store)
    friends._prune_art(friend)
    assert friends.take_outbox() == []
    assert store.friend_digests(friend.id) == {}                       # so the friend sends it again
    store.record_friend_topic(friend.id, sensors + "a", True, "2" * 64, 10, {"a" * 64})
    assert list(store.friend_digests(friend.id)) == [sensors + "a"]
    friends._prune_art(friend)
    assert friends.take_outbox() == []
    store.close()


# --- backups --------------------------------------------------------------------

def test_checkpoint_folds_in_the_log_while_the_server_runs(tmp_path):
    path = tmp_path / "server.db"
    store = Store(path)
    add_friend(store)
    log = tmp_path / "server.db-wal"
    assert log.stat().st_size > 0
    assert checkpoint(path) is True
    assert log.stat().st_size == 0
    copy = tmp_path / "copy.db"
    copy.write_bytes(path.read_bytes())
    again = Store(copy)
    assert [f.label for f in again.friends()] == ["Alex"]
    again.close()
    add_friend(store)                                                  # still usable
    store.close()


def test_checkpoint_never_fails_the_backup(tmp_path, capsys):
    assert checkpoint(tmp_path / "missing.db") is False
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    assert checkpoint(broken) is False
    assert "Couldn't prepare" in capsys.readouterr().err
