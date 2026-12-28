"""Seeing an open invite's code again, and replacing it after a restart."""

import json

import pytest

from gss.admin_app import create_admin_app
from gss.friends import Friends
from gss.store import PairingError, Store

from .conftest import make_settings

KINDS = ["/api/invites", "/api/friends/invites"]


@pytest.fixture
async def start(aiohttp_client, tmp_path, relay, clock):
    """Starts the Server on the same database, as after a restart."""

    async def run(**settings):
        store = Store(tmp_path / "invites.db")
        friends = Friends(store, clock=clock, art_folder=tmp_path / "art")
        app = create_admin_app(make_settings(tmp_path, **settings), store, relay, clock, friends=friends)
        return await aiohttp_client(app), store

    return run


async def create(admin, kind, **body):
    return await (await admin.post(kind, json={"label": "Sam", **body})).json()


async def listed(admin, kind):
    status = await (await admin.get("/api/status")).json()
    return status["friend_invites" if "friends" in kind else "invites"]


def use(store, kind, code, clock):
    if "friends" in kind:
        return store.redeem_friend_invite(code, clock())
    return store.redeem(code, {"profile": "sam"}, False, clock())


@pytest.mark.parametrize("kind", KINDS)
async def test_show_gives_the_same_code(start, clock, kind):
    admin, store = await start()
    made = await create(admin, kind)
    [invite] = await listed(admin, kind)
    assert invite["has_code"] is True
    shown = await (await admin.post(f"{kind}/{invite['id']}/code", json={})).json()
    assert shown == made
    assert shown["code"] in shown["link"]
    use(store, kind, shown["code"], clock)
    resp = await admin.post(f"{kind}/{invite['id']}/code", json={})
    assert resp.status == 409
    assert "already been used" in (await resp.json())["error"]


@pytest.mark.parametrize("kind", KINDS)
async def test_after_a_restart_only_a_new_code(start, clock, kind):
    admin, store = await start()
    options = {} if "friends" in kind else {"player": "Maya", "needs_approval": True, "device_name": "sam"}
    old = await create(admin, kind, hours=5, **options)
    store.close()

    admin, store = await start()
    [invite] = await listed(admin, kind)
    assert invite["has_code"] is False
    resp = await admin.post(f"{kind}/{invite['id']}/code", json={})
    assert resp.status == 409
    assert "New Code" in (await resp.json())["error"]

    new = await (await admin.post(f"{kind}/{invite['id']}/new-code", json={})).json()
    assert new["code"] != old["code"]
    # Nothing else about the invite changes.
    assert new["invite"] == old["invite"]
    with pytest.raises(PairingError):
        use(store, kind, old["code"], clock)
    use(store, kind, new["code"], clock)
    assert await listed(admin, kind) == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("ended", ["used", "canceled", "expired"])
async def test_no_code_once_an_invite_is_done(start, clock, kind, ended):
    admin, store = await start()
    made = await create(admin, kind, hours=1)
    invite_id = made["invite"]["id"]
    if ended == "used":
        use(store, kind, made["code"], clock)
    elif ended == "canceled":
        await admin.post(f"{kind}/{invite_id}/delete", json={})
    else:
        clock.now += 3601
        store.remove_old_invites(clock())
    assert store._open_codes == {}
    for action in ("code", "new-code"):
        assert (await admin.post(f"{kind}/{invite_id}/{action}", json={})).status == 409
    assert store._open_codes == {}


async def test_codes_are_never_saved_or_listed(start, tmp_path):
    admin, store = await start()
    codes = []
    for kind in KINDS:
        made = await create(admin, kind)
        new = await (await admin.post(f"{kind}/{made['invite']['id']}/new-code", json={})).json()
        codes += [made["code"], new["code"]]
    status = json.dumps(await (await admin.get("/api/status")).json())
    files = b"".join(path.read_bytes() for path in tmp_path.glob("invites.db*"))
    assert files
    for code in codes:
        for text in (code, code.replace("-", "")):
            assert text not in status
            assert text.encode() not in files


async def test_an_agents_invite_isnt_a_friends(start):
    admin, _store = await start()
    made = await create(admin, KINDS[0])
    for action in ("code", "new-code"):
        resp = await admin.post(f"{KINDS[1]}/{made['invite']['id']}/{action}", json={})
        assert resp.status == 409
    again = await (await admin.post(f"{KINDS[0]}/{made['invite']['id']}/code", json={})).json()
    assert again["code"] == made["code"]


async def test_friend_invites_need_the_public_url(start):
    admin, _store = await start()
    made = await create(admin, KINDS[1])
    admin, _store = await start(public_url=None)
    resp = await admin.post(f"{KINDS[1]}/{made['invite']['id']}/new-code", json={})
    assert resp.status == 400
    assert "public URL" in (await resp.json())["error"]
