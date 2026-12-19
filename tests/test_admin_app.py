import base64
import re
from pathlib import Path

import pytest

import gss
from gss.admin_app import create_admin_app, host_allowed
from gss.codes import normalize_code

from .conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]


async def admin_client(aiohttp_client, settings, store, relay, clock):
    return await aiohttp_client(create_admin_app(settings, store, relay, clock))


async def test_invite_and_device_lifecycle(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path), store, relay, clock)

    resp = await client.post("/api/invites", json={"label": "Sam's laptop"})
    assert resp.status == 200
    invite = await resp.json()
    assert re.fullmatch(r"[0-9A-Z]{4}-[0-9A-Z]{4}", invite["code"])
    assert invite["link"] == f"https://gaming.example.com/pair/{invite['code']}"
    assert invite["qr_svg"].startswith("<svg")

    status = await (await client.get("/api/status")).json()
    assert [i["label"] for i in status["invites"]] == ["Sam's laptop"]
    assert "code" not in status["invites"][0]

    device, _ = store.redeem(normalize_code(invite["code"]), {"profile": "sam"}, False, clock())
    status = await (await client.post(f"/api/devices/{device.id}/rename", json={"label": "Sam's PC"})).json()
    assert status["devices"][0]["label"] == "Sam's PC"
    assert status["devices"][0]["online"] is False

    resp = await client.post(f"/api/devices/{device.id}/delete", json={})
    assert resp.status == 400  # must be revoked first
    status = await (await client.post(f"/api/devices/{device.id}/revoke", json={})).json()
    assert status["devices"][0]["revoked"] is True
    status = await (await client.post(f"/api/devices/{device.id}/delete", json={})).json()
    assert status["devices"] == []


async def test_without_public_url_only_a_code(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path, public_url=None), store, relay, clock)
    invite = await (await client.post("/api/invites", json={})).json()
    assert invite["link"] is None and invite["qr_svg"] is None
    assert invite["invite"]["label"] == "New device"


async def test_forms_from_other_sites_refused(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path), store, relay, clock)
    resp = await client.post("/api/invites", data="label=x", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert resp.status == 415


async def test_unknown_host_refused(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path), store, relay, clock)
    assert (await client.get("/api/status", headers={"Host": "evil.example.com"})).status == 403
    assert (await client.get("/api/status", headers={"Host": "127.0.0.1:8097"})).status == 200


async def test_allowed_clients(aiohttp_client, tmp_path, store, relay, clock):
    settings = make_settings(tmp_path, admin_allowed_clients=("172.30.32.2",), admin_allowed_hosts=None)
    client = await admin_client(aiohttp_client, settings, store, relay, clock)
    assert (await client.get("/api/status")).status == 403


async def test_password(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path, admin_password="hunter2"), store, relay, clock)
    assert (await client.get("/api/status")).status == 401
    wrong = base64.b64encode(b"admin:nope").decode()
    assert (await client.get("/api/status", headers={"Authorization": f"Basic {wrong}"})).status == 401
    right = base64.b64encode(b"admin:hunter2").decode()
    assert (await client.get("/api/status", headers={"Authorization": f"Basic {right}"})).status == 200


async def test_page_served(aiohttp_client, tmp_path, store, relay, clock):
    client = await admin_client(aiohttp_client, make_settings(tmp_path), store, relay, clock)
    resp = await client.get("/")
    assert resp.status == 200
    assert "Gaming Status Server" in await resp.text()
    assert "Content-Security-Policy" in resp.headers


@pytest.mark.parametrize("host,ok", [
    ("localhost:8097", True), ("192.168.1.5", True), ("[::1]:8097", True),
    ("nas.local", False), ("evil.example.com", False), ("", False),
])
def test_host_allowed(host, ok):
    assert host_allowed(host, ()) is ok


def test_extra_host():
    assert host_allowed("nas.local:8097", ("nas.local",))


def test_version_matches_app_config():
    config = (ROOT / "gaming_status_server" / "config.yaml").read_text()
    match = re.search(r'^version: "([^"]+)"', config, re.M)
    assert match and match.group(1) == gss.__version__
