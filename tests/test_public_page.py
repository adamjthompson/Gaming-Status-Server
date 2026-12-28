"""The public page, passed through from Home Assistant (page_proxy.py)."""

import asyncio
import gzip
import json
import re

import pytest
from aiohttp import web

from gss import config, page_proxy
from gss.admin_app import create_admin_app
from gss.config import ConfigError, load_settings
from gss.page_proxy import PageProxy, upstream_ssl
from gss.public_app import create_public_app

from .conftest import make_settings

KEY = "right-key"
SCRIPT = b"export const cards = 1;\n" * 20000


class FakeHomeAssistant:
    """Home Assistant's public page routes, counting what reaches them."""

    def __init__(self):
        self.hits: list[str] = []
        self.requests: list[web.Request] = []
        self.delay = 0.0
        self.nonce = 0
        self.require_key = True

    def app(self) -> web.Application:
        app = web.Application()

        async def record(request: web.Request) -> None:
            self.hits.append(request.path_qs)
            self.requests.append(request)
            if self.delay:
                await asyncio.sleep(self.delay)

        async def page(request):
            await record(request)
            self.nonce += 1
            nonce = f"haNonce{self.nonce:09d}xyz"
            return web.Response(
                text=f'<html>page {self.nonce}<script nonce="{nonce}">go()</script></html>',
                content_type="text/html",
                headers={
                    "Cache-Control": "no-cache",
                    "Content-Security-Policy": f"default-src 'self'; script-src 'self' 'nonce-{nonce}'",
                },
            )

        async def data(request):
            await record(request)
            if self.require_key and request.query.get("key") != KEY:
                return web.json_response({"error": "not_enabled"}, status=404)
            return web.json_response(
                {"title": "Gaming Status", "states": {}},
                headers={"Cache-Control": "private, max-age=30", "X-Robots-Tag": "noindex"},
            )

        async def script(request):
            await record(request)
            return web.Response(
                body=SCRIPT,
                headers={
                    "Content-Type": "text/javascript; charset=utf-8",
                    "Cache-Control": "public, max-age=86400",
                    "Set-Cookie": "session=leak",
                },
            )

        async def avatar(request):
            await record(request)
            if request.match_info["alias"] == "moved":
                raise web.HTTPFound("/auth/authorize")
            return web.Response(body=b"\x89PNG fake", content_type="image/png")

        async def artwork(request):
            await record(request)
            return web.Response(body=b"\x89PNG art", content_type="image/png")

        async def gamerpic(request):
            await record(request)
            if request.query.get("token") != "pic-token":
                return web.Response(status=401)
            return web.Response(body=b"\x89PNG pic", content_type="image/png")

        app.router.add_get("/local/{tail:.+}", artwork)
        app.router.add_get("/api/image_proxy/{entity}", gamerpic)
        app.router.add_get("/gaming_status/public", page)
        app.router.add_get("/api/gaming_status/public.json", data)
        app.router.add_get("/gaming_status/public/script/{name}", script)
        app.router.add_get("/gaming_status/public/avatar/{alias}", avatar)
        return app


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def ha():
    return FakeHomeAssistant()


@pytest.fixture
async def ha_url(aiohttp_server, ha):
    server = await aiohttp_server(ha.app())
    return str(server.make_url("")).rstrip("/")


@pytest.fixture
def page_clock():
    return Clock()


@pytest.fixture
async def page(ha_url, page_clock):
    proxy = PageProxy(ha_url, clock=page_clock)
    yield proxy
    await proxy.close()


@pytest.fixture
async def client(aiohttp_client, store, relay, page):
    return await aiohttp_client(create_public_app(store, relay, page=page))


async def test_off_unless_switched_on(aiohttp_client, store, relay):
    client = await aiohttp_client(create_public_app(store, relay))
    for path in ("/gaming_status/public", "/api/gaming_status/public.json"):
        assert (await client.get(path)).status == 404


async def test_page_keeps_home_assistants_headers(client, ha):
    resp = await client.get("/gaming_status/public")
    assert resp.status == 200
    assert "page 1" in await resp.text()
    assert resp.headers["Content-Security-Policy"].startswith("default-src 'self'; script-src 'self' 'nonce-")
    # Home Assistant's caching rule, not the Server's no-store default.
    assert resp.headers["Cache-Control"] == "no-cache"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


async def test_only_the_page_query_is_passed_on(client, ha):
    await client.get(
        f"/api/gaming_status/public.json?key={KEY}&next=/admin&v=3",
        headers={"Cookie": "session=visitor", "X-Forwarded-For": "6.6.6.6", "Authorization": "Bearer x"},
    )
    request = ha.requests[-1]
    assert dict(request.query) == {"key": KEY}
    for header in ("Cookie", "X-Forwarded-For", "Authorization"):
        assert header not in request.headers


async def test_cookies_from_home_assistant_are_not_passed_back(client):
    resp = await client.get("/gaming_status/public/script/cards.js?v=1")
    assert "Set-Cookie" not in resp.headers
    assert await resp.read() == SCRIPT


async def test_data_is_kept_30_seconds(client, ha, page_clock):
    url = f"/api/gaming_status/public.json?key={KEY}"
    for _ in range(3):
        resp = await client.get(url)
        assert resp.status == 200
        assert (await resp.json())["title"] == "Gaming Status"
    assert len(ha.hits) == 1
    page_clock.now += 31
    await client.get(url)
    assert len(ha.hits) == 2


async def test_a_wrong_key_is_kept_only_10_seconds(client, ha, page_clock):
    for _ in range(2):
        resp = await client.get("/api/gaming_status/public.json?key=wrong")
        assert resp.status == 404
    assert len(ha.hits) == 1
    page_clock.now += 11
    await client.get("/api/gaming_status/public.json?key=wrong")
    assert len(ha.hits) == 2
    # And a wrong key never gets the right key's copy.
    assert (await client.get(f"/api/gaming_status/public.json?key={KEY}")).status == 200
    assert (await client.get("/api/gaming_status/public.json?key=wrong")).status == 404


def nonce_of(resp, body: str) -> str:
    nonce = re.search(r"'nonce-([^']+)'", resp.headers["Content-Security-Policy"]).group(1)
    assert f'nonce="{nonce}"' in body
    return nonce


async def test_page_is_kept_10_seconds_with_a_fresh_nonce_each_time(client, ha, page_clock):
    seen = set()
    for _ in range(3):
        resp = await client.get("/gaming_status/public")
        body = await resp.text()
        assert "page 1" in body
        seen.add(nonce_of(resp, body))
    assert len(seen) == 3
    assert "haNonce" not in "".join(seen)
    assert len(ha.hits) == 1
    page_clock.now += 11
    assert "page 2" in await (await client.get("/gaming_status/public")).text()


async def test_versioned_script_is_kept_and_compressed(client, ha, page_clock):
    url = "/gaming_status/public/script/cards.js?v=abc"
    resp = await client.get(url, headers={"Accept-Encoding": "gzip"}, auto_decompress=False)
    assert resp.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(await resp.read()) == SCRIPT
    page_clock.now += 3600
    await client.get(url)
    assert len(ha.hits) == 1


async def test_visitors_arriving_together_share_one_request(client, ha):
    ha.delay = 0.2
    url = f"/api/gaming_status/public.json?key={KEY}"
    responses = await asyncio.gather(*(client.get(url) for _ in range(5)))
    assert all(r.status == 200 for r in responses)
    assert len(ha.hits) == 1


async def test_bad_names_never_reach_home_assistant(client, ha):
    for name in ("..", ".hidden", "a%2Fb", "x" * 200):
        resp = await client.get(f"/gaming_status/public/avatar/{name}")
        assert resp.status == 404
    assert ha.hits == []


async def test_redirect_counts_as_unavailable(client, page):
    resp = await client.get("/gaming_status/public/avatar/moved")
    assert resp.status == 502
    assert "redirect" in page.status_json()["error"]


async def test_unreachable_home_assistant(aiohttp_client, store, relay, unused_tcp_port):
    proxy = PageProxy(f"http://127.0.0.1:{unused_tcp_port}")
    client = await aiohttp_client(create_public_app(store, relay, page=proxy))
    resp = await client.get("/gaming_status/public")
    assert resp.status == 502
    assert resp.headers["Cache-Control"] == "no-store"
    status = proxy.status_json()
    assert status["error"].startswith("Couldn't reach Home Assistant")
    await proxy.close()


async def test_error_clears_once_it_works_again(client, page, ha):
    page._failed("Couldn't reach Home Assistant at test: refused")
    assert page.status_json()["error"]
    await asyncio.sleep(0.01)
    assert (await client.get("/gaming_status/public")).status == 200
    assert page.status_json()["error"] is None


async def test_too_large_is_refused(client, page, monkeypatch):
    monkeypatch.setattr(page_proxy, "MAX_BODY", 1000)
    resp = await client.get("/gaming_status/public/script/cards.js?v=2")
    assert resp.status == 502
    assert "8 MB" in page.status_json()["error"]


async def test_each_visitor_is_limited(client, page):
    page.limiter.limit = 3
    url = "/gaming_status/public"
    one = {"CF-Connecting-IP": "203.0.113.7"}
    assert [(await client.get(url, headers=one)).status for _ in range(4)] == [200, 200, 200, 429]
    # Another visitor through the same tunnel has their own allowance.
    assert (await client.get(url, headers={"CF-Connecting-IP": "203.0.113.8"})).status == 200


def test_certificate_check_skipped_only_for_the_local_home_assistant():
    assert upstream_ssl("https://homeassistant:8123") is False
    assert upstream_ssl("http://homeassistant:8123") is None
    assert upstream_ssl("https://ha.example.com") is None
    assert upstream_ssl("https://192.168.1.10:8123") is None


async def test_standalone_settings(tmp_path):
    env = {"MQTT_HOST": "broker", "GSS_DATA_DIR": str(tmp_path)}
    assert (await load_settings(env)).home_assistant_url is None
    on = {**env, "PUBLIC_PAGE": "true", "HOME_ASSISTANT_URL": "http://192.168.1.10:8123/"}
    assert (await load_settings(on)).home_assistant_url == "http://192.168.1.10:8123"
    with pytest.raises(ConfigError):
        await load_settings({**env, "PUBLIC_PAGE": "true"})
    for bad in ("192.168.1.10:8123", "http://ha:8123/lovelace", "ftp://ha", "http://ha:8123/?x=1"):
        with pytest.raises(ConfigError):
            await load_settings({**on, "HOME_ASSISTANT_URL": bad})


async def test_app_settings(tmp_path, monkeypatch):
    async def fake_mqtt(token):
        return config.MqttSettings(host="core-mosquitto")

    monkeypatch.setattr(config, "_supervisor_mqtt", fake_mqtt)
    env = {"SUPERVISOR_TOKEN": "t", "GSS_DATA_DIR": str(tmp_path)}
    options = tmp_path / "options.json"
    options.write_text(json.dumps({"public_page": False}))
    assert (await load_settings(env)).home_assistant_url is None
    options.write_text(json.dumps({"public_page": True}))
    assert (await load_settings(env)).home_assistant_url == "http://homeassistant:8123"
    options.write_text(json.dumps({"public_page": True, "home_assistant_url": "https://homeassistant:8123"}))
    assert (await load_settings(env)).home_assistant_url == "https://homeassistant:8123"


async def test_admin_status_reports_the_page(aiohttp_client, tmp_path, store, relay, page):
    settings = make_settings(tmp_path)
    admin = await aiohttp_client(create_admin_app(settings, store, relay, page=page))
    body = await (await admin.get("/api/status")).json()
    assert body["public_page"]["enabled"] is True
    assert body["public_page"]["error"] is None
    plain = await aiohttp_client(create_admin_app(settings, store, relay))
    assert (await (await plain.get("/api/status")).json())["public_page"] == {"enabled": False}


async def test_artwork_is_passed_on_as_inert_images(client, ha, page_clock):
    for path in (
        "/local/gaming_status_cache/hades_cover.jpg?v=17",
        "/local/gaming_status_cache/ubisoft_icons/635/12.png",
        "/local/gaming_status/my-override.webp",
    ):
        resp = await client.get(path)
        assert resp.status == 200, path
        assert await resp.read() == b"\x89PNG art"
        assert resp.headers["Content-Security-Policy"] == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    assert ha.hits[0] == "/local/gaming_status_cache/hades_cover.jpg?v=17"
    # Versioned artwork is kept a day.
    page_clock.now += 3600
    await client.get("/local/gaming_status_cache/hades_cover.jpg?v=17")
    assert len(ha.hits) == 3


async def test_nothing_else_in_local_is_reachable(client, ha):
    for path in (
        "/local/secrets.png",
        "/local/community/Gaming-Status-Cards/gaming-status-cards.js",
        "/local/gaming_status_cache/notes.yaml",
        "/local/gaming_status_cache/page.html",
        "/local/gaming_status_cache/../secrets.png",
        "/local/gaming_status_cache/%2e%2e/secrets.png",
        "/local/gaming_status/.hidden.png",
    ):
        assert (await client.get(path)).status == 404, path
    assert ha.hits == []


async def test_gamerpics_need_their_token(client, ha):
    assert (await client.get("/api/image_proxy/image.bob_gamerpic")).status == 404
    assert (await client.get("/api/image_proxy/camera.front_door?token=x")).status == 404
    assert ha.hits == []
    resp = await client.get("/api/image_proxy/image.bob_gamerpic?token=pic-token")
    assert resp.status == 200
    assert await resp.read() == b"\x89PNG pic"
    assert ha.requests[-1].query["token"] == "pic-token"
    assert (await client.get("/api/image_proxy/image.bob_gamerpic?token=old")).status == 401


async def test_images_have_a_higher_limit(client, page):
    page.limiter.limit = 2
    page.image_limiter.limit = 5
    one = {"CF-Connecting-IP": "203.0.113.7"}
    statuses = [
        (await client.get(f"/local/gaming_status_cache/cover{i}.jpg", headers=one)).status for i in range(6)
    ]
    assert statuses == [200] * 5 + [429]
    # The page's own limit is separate.
    assert (await client.get("/gaming_status/public", headers=one)).status == 200


async def test_bare_address_opens_the_page(client, ha):
    resp = await client.get("/", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"] == "/gaming_status/public"
    resp = await client.get(f"/?key={KEY}&next=https://evil.example", allow_redirects=False)
    assert resp.headers["Location"] == f"/gaming_status/public?key={KEY}"
    # Followed, it reaches the page.
    resp = await client.get("/")
    assert resp.status == 200
    assert "page 1" in await resp.text()


async def test_bare_address_without_the_page(aiohttp_client, store, relay):
    client = await aiohttp_client(create_public_app(store, relay))
    resp = await client.get("/", allow_redirects=False)
    assert resp.status == 200
    assert await resp.text() == "Gaming Status Server\n"


async def test_web_ui_learns_whether_the_page_needs_a_key(aiohttp_client, tmp_path, store, relay, page, ha, page_clock):
    admin = await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, page=page))
    assert page.status_json()["open_without_key"] is None
    body = await (await admin.get("/api/status")).json()
    assert body["public_page"]["open_without_key"] is False
    # Checked at most once a minute.
    await admin.get("/api/status")
    assert len(ha.hits) == 1
    ha.require_key = False
    page_clock.now += 61
    body = await (await admin.get("/api/status")).json()
    assert body["public_page"]["open_without_key"] is True
    assert ha.requests[-1].query.get("key") is None


async def test_check_survives_home_assistant_being_down(aiohttp_client, tmp_path, store, relay, unused_tcp_port):
    proxy = PageProxy(f"http://127.0.0.1:{unused_tcp_port}")
    admin = await aiohttp_client(create_admin_app(make_settings(tmp_path), store, relay, page=proxy))
    body = await (await admin.get("/api/status")).json()
    assert body["public_page"]["open_without_key"] is None
    assert body["public_page"]["error"].startswith("Couldn't reach Home Assistant")
    await proxy.close()


async def test_random_keys_cant_use_up_home_assistants_limit(client, ha):
    statuses = []
    for i in range(40):
        resp = await client.get(f"/api/gaming_status/public.json?key=random{i}")
        statuses.append(resp.status)
    assert statuses.count(503) == 10        # this visitor's 30 misses a minute
    assert len(ha.hits) == 30

