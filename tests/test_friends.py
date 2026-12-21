"""Friends: two Servers sharing players over one connection."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from gss import friends as fr
from gss.admin_app import create_admin_app
from gss.friends import FriendError, Friends, clean_value, parse_friend_link, strip_gamertags
from gss.public_app import create_public_app
from gss.relay import Relay
from gss.store import Store

from .conftest import FakeBroker, eventually, make_settings


def test_parse_friend_link():
    assert parse_friend_link("https://gaming.example.com/friend/7K4M-2QXP") == ("https://gaming.example.com", "7K4M2QXP")
    assert parse_friend_link(" https://x.example.com/gss/friend/7k4m2qxp ") == ("https://x.example.com/gss", "7K4M2QXP")
    assert parse_friend_link("http://192.168.1.24:8765/friend/7K4M-2QXP")[0] == "http://192.168.1.24:8765"
    for bad in ("http://gaming.example.com/friend/7K4M-2QXP", "https://gaming.example.com/pair/7K4M-2QXP",
                "https://user:pw@gaming.example.com/friend/7K4M-2QXP", "https://gaming.example.com/friend/nope",
                None, "7K4M-2QXP"):
        with pytest.raises(FriendError):
            parse_friend_link(bad)


def test_clean_value_keeps_only_known_images():
    value = {
        "game_cover_art": "https://cdn2.steamgriddb.com/grid/abc.png",
        "entity_picture": "https://evil.example.com/pixel.gif",
        "cached": "/local/gaming_status_cache/elden_ring_grid.jpg?v=123",
        "traversal": "/local/gaming_status_cache/../secrets.yaml",
        "api": "/api/image_proxy/image.x?token=1",
        "script": "javascript:alert(1)",
        "plain": "Elden Ring",
        "nested": [{"icon": "http://steamstatic.com/a.jpg"}, {"icon": "https://shared.fastly.steamstatic.com/a.jpg"}],
        "count": 3,
    }
    assert clean_value(value) == {
        "game_cover_art": "https://cdn2.steamgriddb.com/grid/abc.png",
        "cached": "/local/gaming_status_cache/elden_ring_grid.jpg?v=123",
        "plain": "Elden Ring",
        "nested": [{}, {"icon": "https://shared.fastly.steamstatic.com/a.jpg"}],
        "count": 3,
    }


def test_strip_gamertags():
    value = {"xbox_gamertag": "Sam123", "game": "Halo",
             "recent": [{"display_name": "x", "game": "Halo"}],
             "avatar": "https://cdn.discordapp.com/avatars/123456/abc.png"}
    assert strip_gamertags(value) == {"game": "Halo", "recent": [{"game": "Halo"}]}


class Side:
    """One Server: its store, friends, and public listener."""

    def __init__(self, tmp_path, name):
        self.store = Store(tmp_path / f"{name}.db")
        # Images on disk, as the Server keeps them.
        self.friends = Friends(self.store, sleep=lambda s: asyncio.sleep(0.02),
                               art_folder=tmp_path / f"{name}_art")
        self.relay = Relay(self.store, FakeBroker())
        self.changes = 0
        self.friends.on_change = self._changed
        self.server: TestServer | None = None
        self.admin = None

    def _changed(self):
        self.changes += 1

    async def start(self, tmp_path):
        app = create_public_app(self.store, self.relay, lambda: False, friends=self.friends, proxy_header="none")
        self.server = TestServer(app)
        await self.server.start_server()
        self.admin = create_admin_app(make_settings(tmp_path, public_url=self.url), self.store, self.relay,
                                      friends=self.friends)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.port}"

    def topics(self) -> dict[str, bytes]:
        return dict(self.friends.take_outbox())

    async def close(self):
        await self.friends.close()
        await self.server.close()
        self.store.close()


def sensor(player, object_id, state, **attributes):
    slug = fr.player_slug(player)
    return (f"gaming_status/share/{slug}/{object_id}",
            json.dumps({"player": player, "object_id": object_id, "state": state, "attributes": attributes,
                        "last_changed": "2026-12-20T10:00:00+00:00"}).encode())


@pytest.fixture
async def pair(tmp_path):
    host, guest = Side(tmp_path, "host"), Side(tmp_path, "guest")
    await host.start(tmp_path)
    await guest.start(tmp_path)
    invite, code = host.store.create_friend_invite("Alex", 24, time.time())
    friend = await guest.friends.connect(f"{host.url}/friend/{code[:4]}-{code[4:]}", "Sam's house")
    host_friend = host.store.friends()[0]
    await eventually(lambda: guest.friends.connected(friend.id) and host.friends.connected(host_friend.id))
    yield host, guest, host_friend.id, friend.id
    await guest.close()
    await host.close()


async def test_invite_links_both_sides(pair):
    host, guest, host_fid, guest_fid = pair
    h, g = host.store.get_friend(host_fid), guest.store.get_friend(guest_fid)
    assert (h.role, h.label) == ("host", "Alex")
    assert (g.role, g.label, g.remote_url) == ("guest", "Sam's house", host.url)
    assert h.their_version and g.their_version
    # The invite works only once.
    with pytest.raises(FriendError):
        await guest.friends.connect(f"{host.url}/friend/0000-0000", "Again")


async def test_shares_only_what_each_side_chose(pair):
    host, guest, host_fid, guest_fid = pair
    for topic, payload in (sensor("Sam", "sensor.master", "Halo", xbox_gamertag="Sam123",
                                  game_cover_art="https://cdn2.steamgriddb.com/grid/halo.png",
                                  entity_picture="https://evil.example.com/p.gif"),
                           sensor("Sam", "sensor.library_steam", "120"),
                           sensor("Kim", "sensor.master", "Minecraft")):
        host.friends.local_message(topic, payload)

    # The host shares Sam; the guest sees the offer but adds nothing yet.
    before = host.store.get_friend(host_fid)
    host.store.update_friend(host_fid, shared=["Sam"])
    host.friends.settings_changed(before)
    await eventually(lambda: guest.store.get_friend(guest_fid).offered == ("Sam",))
    assert not [t for t, p in guest.topics().items() if p]

    # The guest adds Sam, without libraries.
    before = guest.store.get_friend(guest_fid)
    guest.store.update_friend(guest_fid, accepted=["Sam"], libraries=False)
    guest.friends.settings_changed(before)
    ref = guest.store.get_friend(guest_fid).ref
    master = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or master in received)
    assert set(received) == {master}
    data = json.loads(received[master])
    assert data["state"] == "Halo" and data["player"] == "Sam"
    # Gamertags are off by default; links outside the known services are removed.
    assert data["attributes"] == {"game_cover_art": "https://cdn2.steamgriddb.com/grid/halo.png"}
    assert json.loads(guest.friends.index_payload())["friends"][0]["players"] == ["Sam"]

    # A change is sent on.
    host.friends.local_message(*sensor("Sam", "sensor.master", "Offline"))
    await eventually(lambda: received.update(guest.topics()) or json.loads(received[master])["state"] == "Offline")

    # Unsharing Sam clears it on the guest's side.
    before = host.store.get_friend(host_fid)
    host.store.update_friend(host_fid, shared=[])
    host.friends.settings_changed(before)
    await eventually(lambda: received.update(guest.topics()) or received[master] == b"")
    assert json.loads(guest.friends.index_payload())["friends"][0]["players"] == []


async def test_sharing_goes_both_ways_and_gamertags_are_optional(pair):
    host, guest, host_fid, guest_fid = pair
    guest.friends.local_message(*sensor("Alex", "sensor.master", "Fortnite", epic_gamertag="AlexE"))
    before = guest.store.get_friend(guest_fid)
    guest.store.update_friend(guest_fid, shared=["Alex"], share_gamertags=True)
    guest.friends.settings_changed(before)
    await eventually(lambda: host.store.get_friend(host_fid).offered == ("Alex",))
    before = host.store.get_friend(host_fid)
    host.store.update_friend(host_fid, accepted=["Alex"])
    host.friends.settings_changed(before)
    ref = host.store.get_friend(host_fid).ref
    topic = f"gaming_status_server/friends/{ref}/alex/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(host.topics()) or topic in received)
    assert json.loads(received[topic])["attributes"] == {"epic_gamertag": "AlexE"}
    assert json.loads(host.friends.sharing_payload()) == {"players": []}
    assert json.loads(guest.friends.sharing_payload()) == {"players": ["Alex"]}


async def test_pause_and_resume(pair):
    host, guest, host_fid, guest_fid = pair
    host.store.pause_friend(host_fid, 1e9)
    await host.friends.pause(host_fid)
    await eventually(lambda: not guest.friends.connected(guest_fid))
    assert not host.friends.connected(host_fid)
    host.store.resume_friend(host_fid)
    host.friends.resume(host_fid)
    # The guest retries a paused friend about once a minute; resuming on
    # the guest's side tries again now.
    guest.friends.resume(guest_fid)
    await eventually(lambda: guest.friends.connected(guest_fid) and host.friends.connected(host_fid))


async def test_remove_ends_the_friendship_on_both_sides(pair):
    host, guest, host_fid, guest_fid = pair
    host.friends.local_message(*sensor("Sam", "sensor.master", "Halo"))
    before = host.store.get_friend(host_fid)
    host.store.update_friend(host_fid, shared=["Sam"])
    host.friends.settings_changed(before)
    await eventually(lambda: guest.store.get_friend(guest_fid).offered == ("Sam",))
    before = guest.store.get_friend(guest_fid)
    guest.store.update_friend(guest_fid, accepted=["Sam"])
    guest.friends.settings_changed(before)
    ref = guest.store.get_friend(guest_fid).ref
    topic = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or topic in received)

    await host.friends.remove(host_fid)
    assert host.store.get_friend(host_fid) is None
    await eventually(lambda: guest.store.get_friend(guest_fid).ended == "removed")
    await eventually(lambda: received.update(guest.topics()) or received[topic] == b"")
    assert not guest.friends.connected(guest_fid)


async def test_a_friend_removed_while_offline_finds_out(pair):
    host, guest, host_fid, guest_fid = pair
    for task in guest.friends._dialers.values():
        task.cancel()
    await guest.friends._links[guest_fid].ws.close()
    await eventually(lambda: not host.friends.connected(host_fid))
    host.store.delete_friend(host_fid)
    guest.friends.resume(guest_fid)
    await eventually(lambda: guest.store.get_friend(guest_fid).ended == "removed")


async def test_removing_a_paused_host_still_tells_it(pair):
    """The guest removes the host while the host has paused it (so they
    aren't connected): the host still finds out, through the leave request."""
    host, guest, host_fid, guest_fid = pair
    host.store.pause_friend(host_fid, 1e9)
    await host.friends.pause(host_fid)
    await eventually(lambda: not guest.friends.connected(guest_fid))
    await guest.friends.remove(guest_fid)
    assert guest.store.get_friend(guest_fid) is None
    await eventually(lambda: host.store.get_friend(host_fid).ended == "removed")


async def test_leave_needs_a_real_key(pair):
    host, guest, host_fid, guest_fid = pair
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{host.url}/api/v1/friend/leave", json={"key": "gssf_wrong"}) as resp:
            assert resp.status == 404
    assert host.store.get_friend(host_fid).ended is None


async def test_wrong_and_used_codes(tmp_path):
    host, guest = Side(tmp_path, "host"), Side(tmp_path, "guest")
    await host.start(tmp_path)
    try:
        with pytest.raises(FriendError, match="isn't valid"):
            await guest.friends.connect(f"{host.url}/friend/0000-0000", "Alex")
        assert guest.store.friends() == []
    finally:
        await guest.friends.close()
        await host.close()
        guest.store.close()


async def test_admin_api(pair, aiohttp_client):
    host, guest, host_fid, guest_fid = pair
    client = await aiohttp_client(host.admin)
    status = await (await client.get("/api/status")).json()
    assert status["friends"][0]["label"] == "Alex" and status["friends"][0]["connected"] is True
    # Two separate Servers: not a link to itself.
    assert status["friends"][0]["self_link"] is None
    result = await (await client.post("/api/friends/invites", json={"label": "Jo"})).json()
    assert result["link"].startswith(host.url + "/friend/")
    resp = await client.post(f"/api/friends/{host_fid}/update", json={"shared": ["Sam", "Sam", " Kim "]})
    status = await resp.json()
    assert status["friends"][0]["shared"] == ["Sam", "Kim"]
    resp = await client.post(f"/api/friends/{host_fid}/update", json={"label": ""})
    assert resp.status == 400
    resp = await client.post("/api/friends/connect", json={"link": "nope", "label": "X"})
    assert resp.status == 400 and "invite link" in (await resp.json())["error"]
    resp = await client.post(f"/api/friends/{host_fid}/remove", json={})
    assert (await resp.json())["friends"] == []


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_art_helpers():
    digest = hashlib.sha256(PNG).hexdigest()
    assert fr.image_type(PNG) == "png" and fr.image_type(b"<svg>") is None
    assert fr.valid_art(digest, PNG)
    assert not fr.valid_art(digest, PNG + b"x")            # not what the hash says
    assert not fr.valid_art(hashlib.sha256(b"<svg/>").hexdigest(), b"<svg/>")  # not an image
    art = fr.clean_art({
        "/local/gaming_status/sam_avatar.png": {"hash": digest, "ext": "png"},
        "/local/gaming_status_cache/hades_grid.jpg": {"source": "https://cdn2.steamgriddb.com/grid/h.png"},
        "/local/gaming_status_cache/evil_grid.jpg": {"source": "https://evil.example.com/x.png"},
        "/local/gaming_status_cache/q_grid.jpg?v=1": {"hash": digest, "ext": "png"},
        "/config/secrets.yaml": {"hash": digest, "ext": "png"},
        "/local/gaming_status/x.png": {"hash": digest, "ext": "svg"},
    })
    assert art == {"/local/gaming_status/sam_avatar.png": {"hash": digest, "ext": "png"},
                   "/local/gaming_status_cache/hades_grid.jpg": {"source": "https://cdn2.steamgriddb.com/grid/h.png"}}


async def _share_sam(host, guest, host_fid, guest_fid):
    before = host.store.get_friend(host_fid)
    host.store.update_friend(host_fid, shared=["Sam"])
    host.friends.settings_changed(before)
    await eventually(lambda: guest.store.get_friend(guest_fid).offered == ("Sam",))
    before = guest.store.get_friend(guest_fid)
    guest.store.update_friend(guest_fid, accepted=["Sam"])
    guest.friends.settings_changed(before)


async def test_images_without_a_public_source_go_over_the_link(pair):
    host, guest, host_fid, guest_fid = pair
    digest = hashlib.sha256(PNG).hexdigest()
    avatar = "/local/gaming_status/sam_avatar.png"
    topic, payload = sensor("Sam", "sensor.master", "Halo", entity_picture=avatar)
    data = json.loads(payload)
    data["art"] = {avatar: {"hash": digest, "ext": "png"},
                   "/local/gaming_status_cache/halo_grid.jpg": {"source": "https://evil.example.com/x.png"}}
    # The sensor arrives before its image.
    host.friends.local_message(topic, json.dumps(data).encode())
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    master = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    art_topic = f"gaming_status_server/friend_art/{ref}/{digest}"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or master in received)
    assert json.loads(received[master])["art"] == {avatar: {"hash": digest, "ext": "png"}}
    assert art_topic not in received
    host.friends.local_art(f"gaming_status/share_art/{digest}", PNG)
    await eventually(lambda: received.update(guest.topics()) or art_topic in received)
    assert received[art_topic] == PNG
    assert art_topic in guest.store.friend_topics(guest_fid)

    # An image whose bytes don't match its hash is ignored.
    bad = hashlib.sha256(b"other").hexdigest()
    host.friends.local_art(f"gaming_status/share_art/{bad}", PNG)
    assert bad not in host.friends._local_art

    # Removing the friend clears the image too.
    await guest.friends.remove(guest_fid)
    out = guest.topics()
    assert out.get(art_topic) == b"" and out.get(master) == b""


async def test_images_nobody_asked_for_are_refused(pair):
    host, guest, host_fid, guest_fid = pair
    digest = hashlib.sha256(PNG).hexdigest()
    link = guest.friends._links[guest_fid]
    link.queue(("art", digest), {"type": "art", "hash": digest, "data": base64.b64encode(PNG).decode()})
    await asyncio.sleep(0.3)
    assert not [t for t in host.topics() if "friend_art" in t]


# --- Game libraries: sent only when they change, within limits --------------


def test_art_limits_and_have():
    digest = "a" * 64
    art = {f"/local/gaming_status_cache/g{i}_grid.jpg": {"source": f"https://cdn2.steamgriddb.com/grid/{i}.png"}
           for i in range(1000)}
    art.update({f"/local/gaming_status/p{i}.png": {"hash": digest, "ext": "png"} for i in range(300)})
    cleaned = fr.clean_art(art)
    # A library's many public sources are kept; images sent as bytes aren't.
    assert sum("source" in e for e in cleaned.values()) == 1000
    assert sum("hash" in e for e in cleaned.values()) == fr.MAX_ART_PER_SENSOR
    assert fr.parse_have({"sam/sensor.master": digest, "../x/sensor.master": digest,
                          "sam/switch.x": digest, "sam/sensor.library_steam": "nope"}) == {"sam/sensor.master": digest}
    a = {"state": "1", "attributes": {"x": 1}, "last_updated": "a"}
    b = {"state": "1", "attributes": {"x": 1}, "last_updated": "b", "last_changed": "c"}
    assert fr.sensor_digest(a) == fr.sensor_digest(b) != fr.sensor_digest({**a, "state": "2"})


async def _count_sensors(side):
    """Count the sensor messages a side receives."""
    counts = {"sensor": 0, "drop_sensor": 0}
    original = side.friends._receive

    async def counting(friend_id, link, msg):
        if msg.get("type") in counts:
            counts[msg["type"]] += 1
        return await original(friend_id, link, msg)

    side.friends._receive = counting
    return counts


async def test_unchanged_sensors_arent_sent_again(pair):
    host, guest, host_fid, guest_fid = pair
    master_topic, master = sensor("Sam", "sensor.master", "Halo")
    library_topic, library = sensor("Sam", "sensor.library_steam", "120", games=[{"name": "Halo"}] * 50)
    host.friends.local_message(master_topic, master)
    host.friends.local_message(library_topic, library)
    counts = await _count_sensors(guest)
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    master_out = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    library_out = f"gaming_status_server/friends/{ref}/sam/sensor.library_steam"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or {master_out, library_out} <= set(received))
    sent = counts["sensor"]

    # Gaming Status republishing the same sensors (after a restart, with new
    # timestamps) sends nothing.
    again = json.loads(library)
    again["last_changed"] = again["last_updated"] = "2026-12-21T09:00:00+00:00"
    host.friends.local_message(library_topic, json.dumps(again).encode())
    host.friends.local_message(master_topic, master)
    await asyncio.sleep(0.2)
    assert counts["sensor"] == sent

    # Reconnecting: only what changed meanwhile is sent, and what went is removed.
    for task in guest.friends._dialers.values():
        task.cancel()
    await guest.friends._links[guest_fid].ws.close()
    await eventually(lambda: not host.friends.connected(host_fid))
    host.friends.local_message(master_topic, b"")
    _, changed = sensor("Sam", "sensor.library_steam", "121", games=[{"name": "Halo"}] * 50)
    host.friends.local_message(library_topic, changed)
    received.clear()
    guest.friends.resume(guest_fid)
    await eventually(lambda: received.update(guest.topics()) or received.get(master_out) == b"")
    await eventually(lambda: received.update(guest.topics()) or library_out in received)
    assert json.loads(received[library_out])["state"] == "121"
    assert counts["sensor"] == sent + 1 and counts["drop_sensor"] == 1
    assert master_out not in guest.store.friend_topics(guest_fid)

    # Reconnecting with nothing changed sends nothing.
    for task in guest.friends._dialers.values():
        task.cancel()
    await guest.friends._links[guest_fid].ws.close()
    await eventually(lambda: not host.friends.connected(host_fid))
    guest.friends.resume(guest_fid)
    await eventually(lambda: host.friends.connected(host_fid) and guest.friends.connected(guest_fid))
    await asyncio.sleep(0.3)
    assert counts["sensor"] == sent + 1


async def test_a_friend_can_store_only_so_much(pair, monkeypatch):
    host, guest, host_fid, guest_fid = pair
    monkeypatch.setattr(fr, "MAX_FRIEND_BYTES", 1500)
    master_topic, master = sensor("Sam", "sensor.master", "Halo")
    library_topic, library = sensor("Sam", "sensor.library_steam", "120", games=[{"name": "Halo " * 10}] * 40)
    assert len(library) > 1500
    host.friends.local_message(master_topic, master)
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    master_out = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or master_out in received)
    host.friends.local_message(library_topic, library)
    await asyncio.sleep(0.3)
    received.update(guest.topics())
    assert f"gaming_status_server/friends/{ref}/sam/sensor.library_steam" not in received
    assert 0 < guest.store.friend_bytes(guest_fid) <= 1500
    # A sensor it already has can still change.
    _, changed = sensor("Sam", "sensor.master", "Halo Infinite")
    host.friends.local_message(master_topic, changed)
    await eventually(lambda: received.update(guest.topics()) or b"Halo Infinite" in received[master_out])


async def test_sensor_size_limit_counts_utf8(pair, monkeypatch, caplog):
    """A sensor is stored as UTF-8, as Gaming Status writes it, so accented
    names don't grow; one that's still too large is logged, not stored."""
    host, guest, host_fid, guest_fid = pair
    master_topic, _ = sensor("Sam", "sensor.master", "Pokémon")
    # As Gaming Status writes it: compact UTF-8.
    master = json.dumps({"player": "Sam", "object_id": "sensor.master", "state": "Pokémon",
                         "attributes": {"games": ["Pokémon Écarlate"] * 60}},
                        separators=(",", ":"), ensure_ascii=False).encode()
    monkeypatch.setattr(fr, "MAX_SENSOR_BYTES", len(master) + 20)
    library_topic, library = sensor("Sam", "sensor.library_steam", "120", games=[{"name": "Halo " * 10}] * 40)
    assert len(library) > fr.MAX_SENSOR_BYTES
    host.friends.local_message(master_topic, master)
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    master_out = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or master_out in received)
    assert "Pokémon Écarlate".encode() in received[master_out]
    # Too large for the sending Server: not shared, and logged.
    host.friends.local_message(library_topic, library)
    assert "Not sharing gaming_status/share/sam/sensor.library_steam" in caplog.text


# --- 0.6.4 ---------------------------------------------------------------------
async def test_friend_connection_without_a_key_gets_a_small_limit(pair):
    host, guest, host_fid, guest_fid = pair
    async with aiohttp.ClientSession() as http:
        for headers in ({}, {"Authorization": "Bearer gssf_wrong"}):
            async with http.ws_connect(f"{host.url}/api/v1/friend", headers=headers) as ws:
                assert not ws.compress  # no compression before the key is known
                await ws.send_str(json.dumps({"type": "hello", "pad": "x" * 8000}))
                msg = await ws.receive(timeout=5)
                assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
                assert ws.close_code == aiohttp.WSCloseCode.MESSAGE_TOO_BIG


async def test_old_servers_key_in_the_hello_is_refused(pair):
    host, guest, host_fid, guest_fid = pair
    key = guest.store.friend_key(guest_fid)
    async with aiohttp.ClientSession() as http:
        async with http.ws_connect(f"{host.url}/api/v1/friend") as ws:
            await ws.send_json({"type": "hello", "protocol": 1, "key": key})
            reply = await ws.receive_json()
    assert reply["code"] == "unsupported_protocol"


async def test_a_friend_that_left_cant_connect(pair):
    host, guest, host_fid, guest_fid = pair
    host.store.friend_reported(host_fid, ended="removed")
    await guest.friends._links[guest_fid].ws.close()
    await eventually(lambda: guest.store.get_friend(guest_fid).ended == "removed")
    assert not host.friends.connected(host_fid)


async def test_clears_survive_a_restart(pair, tmp_path):
    host, guest, host_fid, guest_fid = pair
    host.friends.local_message(*sensor("Sam", "sensor.master", "Halo"))
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    topic = f"gaming_status_server/friends/{ref}/sam/sensor.master"
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics()) or topic in received)
    await guest.friends.remove(guest_fid)
    # Stopped before the clears were published: a new start sends them.
    assert topic in guest.store.pending_friend_clears()
    after = Friends(guest.store)
    after.start()
    outbox = dict(after.take_outbox())
    assert outbox.get(topic) == b""
    after.published(topic, b"")
    assert guest.store.pending_friend_clears() == []
    await after.close()


async def test_a_friend_can_store_only_so_many_images(pair, monkeypatch):
    host, guest, host_fid, guest_fid = pair
    monkeypatch.setattr(fr, "MAX_FRIEND_ART", 0)
    digest = hashlib.sha256(PNG).hexdigest()
    avatar = "/local/gaming_status/sam_avatar.png"
    topic, payload = sensor("Sam", "sensor.master", "Halo", entity_picture=avatar)
    message = json.loads(payload)
    message["art"] = {avatar: {"hash": digest, "ext": "png"}}
    host.friends.local_message(topic, json.dumps(message).encode())
    host.friends.local_art(f"gaming_status/share_art/{digest}", PNG)
    await _share_sam(host, guest, host_fid, guest_fid)
    ref = guest.store.get_friend(guest_fid).ref
    received: dict[str, bytes] = {}
    await eventually(lambda: received.update(guest.topics())
                     or f"gaming_status_server/friends/{ref}/sam/sensor.master" in received)
    await asyncio.sleep(0.3)
    received.update(guest.topics())
    assert f"gaming_status_server/friend_art/{ref}/{digest}" not in received


async def test_wrong_friend_codes_dont_lock_device_pairing(pair):
    host, guest, host_fid, guest_fid = pair
    async with aiohttp.ClientSession() as http:
        for _ in range(12):
            async with http.post(f"{host.url}/api/v1/friend/pair", json={"code": "ABCD-EFGH"}) as resp:
                pass
        assert resp.status == 429
        async with http.post(f"{host.url}/api/v1/pair", json={"code": "ABCD-EFGH", "device": {}}) as resp:
            assert resp.status != 429
