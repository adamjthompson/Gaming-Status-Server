"""0.6.5 performance and clean-up changes (see CHANGELOG.md)."""

import asyncio
import json
import logging
import time

from aiohttp import web
from aiohttp.test_utils import TestServer

from gss import friends as fr
from gss.__main__ import HideCodes, configure_access_log
from gss.friends import Friends, FriendError
from gss.store import INVITE_KEEP_SECONDS, Store


def sensor(player, object_id, state, **attributes):
    return (f"gaming_status/share/{fr.player_slug(player)}/{object_id}",
            json.dumps({"player": player, "object_id": object_id, "state": state,
                        "attributes": attributes}).encode())


# --- the database -------------------------------------------------------------
def test_disk_syncs_less(tmp_path):
    store = Store(tmp_path / "s.db")
    assert store._db.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    store.close()


def test_stored_message_totals_match_the_database(tmp_path):
    path = tmp_path / "s.db"
    store = Store(path)
    assert store.record_retained("d1", "a", 100) is None
    assert store.record_retained("d1", "b", 50) is None
    assert store.record_retained("d1", "a", 30) is None   # replaced: 30, not 130
    assert store.record_retained("d1", "b", 0) is None    # removed
    assert store.record_retained("d1", "b", 0) is None    # removing twice changes nothing
    assert store.record_retained("d2", "a", 7) is None
    assert store.retained_usage("d1") == (1, 30)
    assert store.retained_usage("d2") == (1, 7)
    store.close()
    # A restart reads the same totals back from the database.
    again = Store(path)
    assert again.retained_usage("d1") == (1, 30)
    assert again.record_retained("d1", "c", 5) is None
    assert again.retained_usage("d1") == (2, 35)
    again.close()


def test_old_invites_are_removed(tmp_path):
    store = Store(tmp_path / "s.db")
    now = time.time()
    old = now - INVITE_KEEP_SECONDS - 60
    fresh, _ = store.create_invite("Fresh", 24, now)
    expired, _ = store.create_invite("Expired", 1, old - 3600)
    used, _ = store.create_invite("Used", 24, old)
    recently_used, _ = store.create_invite("Recently used", 24, now - 3600)
    store._db.execute("UPDATE invites SET used_at = ? WHERE id = ?", (old, used.id))
    store._db.execute("UPDATE invites SET used_at = ? WHERE id = ?", (now - 60, recently_used.id))
    friend_old, _ = store.create_friend_invite("Old", 1, old - 3600)
    friend_new, _ = store.create_friend_invite("New", 24, now)
    assert store.remove_old_invites(now) == 3
    left = {r["id"] for r in store._db.execute("SELECT id FROM invites")}
    assert left == {fresh.id, recently_used.id}
    left = {r["id"] for r in store._db.execute("SELECT id FROM friend_invites")}
    assert left == {friend_new.id}
    store.close()


# --- logs ---------------------------------------------------------------------
def _access_line(path: str) -> str:
    record = logging.LogRecord("aiohttp.access", logging.INFO, __file__, 1,
                               '%s [x] "%s" %s', ("203.0.113.9", f"GET {path} HTTP/1.1", 200), None)
    HideCodes().filter(record)
    return record.getMessage()


def test_access_log_hides_codes():
    assert "ABCD-1234" not in _access_line("/pair/ABCD-1234")
    assert "WXYZ-9876" not in _access_line("/friend/WXYZ-9876?x=1")
    assert "s3cret" not in _access_line("/gaming_status/public?key=s3cret&theme=dark")
    assert "theme=dark" in _access_line("/gaming_status/public?key=s3cret&theme=dark")
    # API paths and ordinary requests are left as they are.
    assert "/api/v1/friend/pair" in _access_line("/api/v1/friend/pair")
    assert "/healthz" in _access_line("/healthz")


def test_access_log_filter_is_attached():
    configure_access_log("debug")
    configure_access_log("debug")
    access = logging.getLogger("aiohttp.access")
    assert sum(isinstance(f, HideCodes) for f in access.filters) == 1
    assert access.level == logging.INFO


def test_friend_text_is_clipped():
    assert fr._clip("line one\nFAKE LOG LINE" + "x" * 1000, fr.MAX_SHOWN) == ("line one FAKE LOG LINE" + "x" * 1000)[:fr.MAX_SHOWN]


async def test_invite_link_answer_is_capped(tmp_path):
    async def huge(request):
        return web.Response(text=json.dumps({"key": "gssf_" + "x" * 100, "pad": "y" * (fr.MAX_REPLY * 4)}))

    app = web.Application()
    app.router.add_post("/api/v1/friend/pair", huge)
    server = TestServer(app)
    await server.start_server()
    store = Store(tmp_path / "s.db")
    friends = Friends(store)
    try:
        try:
            await friends.connect(f"http://127.0.0.1:{server.port}/friend/ABCD-2345", "Alex")
        except FriendError as err:
            assert "didn't answer as expected" in str(err)
        else:
            raise AssertionError("a too-large answer was accepted")
        assert store.friends() == []
    finally:
        await friends.close()
        await server.close()
        store.close()


# --- shared images and sensors -------------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_shared_images_are_kept_on_disk(tmp_path):
    import hashlib
    folder = tmp_path / "art"
    folder.mkdir()
    (folder / "left_over").write_bytes(b"old")
    store = Store(tmp_path / "s.db")
    friends = Friends(store, art_folder=folder)
    assert not (folder / "left_over").exists()       # starts empty: the broker sends them again
    digest = hashlib.sha256(PNG).hexdigest()
    friends.local_art(f"gaming_status/share_art/{digest}", PNG)
    assert digest in friends._local_art and (folder / digest).read_bytes() == PNG
    assert friends._local_art.get(digest) == PNG
    friends.local_art(f"gaming_status/share_art/{digest}", b"")
    assert digest not in friends._local_art and not (folder / digest).exists()
    store.close()


def test_local_sensors_are_capped(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(fr, "MAX_LOCAL_SENSORS", 2)
    store = Store(tmp_path / "s.db")
    friends = Friends(store)
    for name in ("Ann", "Bo", "Cy"):
        friends.local_message(*sensor(name, "sensor.master", "Halo"))
    assert sorted(friends._local) == ["Ann", "Bo"]
    assert "the most allowed" in caplog.text
    # Updating one already kept still works.
    friends.local_message(*sensor("Bo", "sensor.master", "Doom"))
    assert friends._local["Bo"]["sensor.master"]["state"] == "Doom"
    store.close()


class _FakeFriend:
    def __init__(self, gamertags):
        self.share_gamertags = gamertags


def test_each_sensor_is_encoded_once(tmp_path, monkeypatch):
    calls = []
    real = fr.sensor_digest
    monkeypatch.setattr(fr, "sensor_digest", lambda data: calls.append(1) or real(data))
    store = Store(tmp_path / "s.db")
    friends = Friends(store)
    friends.local_message(*sensor("Sam", "sensor.master", "Halo", xbox_gamertag="Sam123"))
    kept = friends._local["Sam"]["sensor.master"]
    texts = {friends._sensor_message(_FakeFriend(False), "Sam", "sensor.master", kept)[1] for _ in range(5)}
    assert len(calls) == 1 and len(texts) == 1 and "Sam123" not in texts.pop()
    with_tags = friends._sensor_message(_FakeFriend(True), "Sam", "sensor.master", kept)[1]
    assert len(calls) == 2 and "Sam123" in with_tags
    # A change is encoded again.
    friends.local_message(*sensor("Sam", "sensor.master", "Doom", xbox_gamertag="Sam123"))
    kept = friends._local["Sam"]["sensor.master"]
    assert '"Doom"' in friends._sensor_message(_FakeFriend(False), "Sam", "sensor.master", kept)[1]
    assert len(calls) == 3
    # A removal forgets it.
    friends.local_message(sensor("Sam", "sensor.master", "")[0], b"")
    assert friends._encoded == {}
    store.close()


# --- shutdown -----------------------------------------------------------------
class _StuckWs:
    async def close(self, **kwargs):
        await asyncio.sleep(30)


async def test_shutdown_doesnt_wait_on_each_friend(tmp_path):
    store = Store(tmp_path / "s.db")
    friends = Friends(store)
    for i in range(5):
        friends._links[f"f{i}"] = fr._Link(f"f{i}", _StuckWs())
    started = time.monotonic()
    await friends.close()
    assert time.monotonic() - started < fr.SHUTDOWN_TIMEOUT + 1.5
    store.close()
