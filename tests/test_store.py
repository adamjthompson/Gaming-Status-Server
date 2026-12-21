import pytest

from gss.codes import format_code
from gss.store import PairingError

NOW = 1_000_000.0
BOB = {"name": "Bob", "profile": "bob", "agent": "windows", "version": "2026.12.1"}


def test_pairing_creates_a_device_and_uses_up_the_invite(store):
    invite, code = store.create_invite("Bob's laptop", 24, NOW)
    assert [i.id for i in store.active_invites(NOW)] == [invite.id]

    device, token = store.redeem(format_code(code), BOB, approve_required=False, now=NOW + 1)
    assert device.label == "Bob's laptop"
    assert device.profile == "bob"
    assert device.approved
    assert store.authenticate(token) == device
    assert store.active_invites(NOW + 1) == []

    with pytest.raises(PairingError) as err:
        store.redeem(code, {"profile": "other"}, approve_required=False, now=NOW + 2)
    assert err.value.code == "invalid_code"


def test_expired_invite_refused(store):
    _, code = store.create_invite("x", 1, NOW)
    with pytest.raises(PairingError) as err:
        store.redeem(code, BOB, approve_required=False, now=NOW + 3601)
    assert err.value.code == "invalid_code"


def test_profile_already_in_use(store):
    _, first = store.create_invite("one", 24, NOW)
    _, second = store.create_invite("two", 24, NOW)
    device, _ = store.redeem(first, BOB, approve_required=False, now=NOW)
    with pytest.raises(PairingError) as err:
        store.redeem(second, {"name": "BOB"}, approve_required=False, now=NOW)
    assert err.value.code == "profile_in_use"
    assert err.value.status == 409
    # The failed attempt didn't use up the invite.
    assert len(store.active_invites(NOW)) == 1

    store.revoke(device.id, NOW)
    store.redeem(second, BOB, approve_required=False, now=NOW)


def test_revoked_token_stops_working(store):
    _, code = store.create_invite("x", 24, NOW)
    device, token = store.redeem(code, BOB, approve_required=False, now=NOW)
    assert store.revoke(device.id, NOW)
    assert store.authenticate(token) is None
    assert store.get_device(device.id).revoked
    assert store.delete_device(device.id)
    assert store.get_device(device.id) is None


def test_approval(store):
    _, code = store.create_invite("x", 24, NOW)
    device, token = store.redeem(code, BOB, approve_required=True, now=NOW)
    assert not device.approved
    assert store.approve(device.id)
    assert store.authenticate(token).approved


def test_only_hashes_are_stored(store, tmp_path):
    _, code = store.create_invite("x", 24, NOW)
    _, token = store.redeem(code, BOB, approve_required=False, now=NOW)
    raw = (tmp_path / "server.db").read_bytes()
    for wal in tmp_path.glob("server.db-wal"):
        raw += wal.read_bytes()
    assert code.encode() not in raw
    assert token.encode() not in raw


def test_self_links_pair_both_ends_of_a_link_to_this_server(store):
    # Another Server's friend: only one end is in this database.
    _, other_code = store.create_friend_invite("Alex", 24, NOW)
    alex, _ = store.redeem_friend_invite(format_code(other_code), NOW)
    jo = store.add_guest_friend("Jo", "https://jo.example.com", "gssf_somebody-elses-key", NOW)
    assert store.self_links() == {}

    # This Server using its own invite: both ends are here.
    _, code = store.create_friend_invite("Me", 24, NOW)
    host, key = store.redeem_friend_invite(format_code(code), NOW)
    guest = store.add_guest_friend("Me too", "https://gaming.example.com", key, NOW)
    assert store.self_links() == {host.id: guest.id, guest.id: host.id}
    assert alex.id not in store.self_links() and jo.id not in store.self_links()
