"""Settings.

Under Home Assistant they come from the app's options (/data/options.json),
with the MQTT broker from the Supervisor. As a plain container they come
from environment variables (see docker-compose.example.yml).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

PUBLIC_PORT = 8765
ADMIN_PORT = 8097
# Home Assistant's ingress proxy: under the app, the only client the admin
# UI answers.
INGRESS_PROXY = "172.30.32.2"


class ConfigError(Exception):
    """A setting the Server can't start with; the message is for the user."""


@dataclass(frozen=True)
class MqttSettings:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None
    tls: bool = False
    ca_cert: str | None = None


@dataclass(frozen=True)
class Settings:
    mode: str  # "app" or "standalone"
    data_dir: Path
    mqtt: MqttSettings
    public_url: str | None
    invite_hours: int
    approve_new_devices: bool
    log_level: str
    public_port: int = PUBLIC_PORT
    admin_port: int = ADMIN_PORT
    # Addresses allowed to use the admin UI; empty means any.
    admin_allowed_clients: tuple[str, ...] = ()
    # Extra host names the admin UI may be opened by; None skips the check
    # (under the app, where only the ingress proxy can connect).
    admin_allowed_hosts: tuple[str, ...] | None = ()
    admin_password: str | None = None
    # Which header names a visitor's address behind the tunnel or proxy
    # (see public_app.client_address).
    proxy_header: str = "cloudflare"
    # Serve Gaming Status's public page from Home Assistant at this address
    # (page_proxy.py); None leaves the page off.
    home_assistant_url: str | None = None
    # The app's slug under the Supervisor (for a link that opens its web UI);
    # empty outside Home Assistant or if the Supervisor didn't say.
    app_slug: str = ""


def parse_public_url(value: object) -> str | None:
    """The public URL without a trailing slash, None when unset."""
    text = str(value or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.query or parts.fragment:
        raise ConfigError(f"public_url must be an address like https://gaming.example.com, not {text!r}.")
    return text.rstrip("/")


APP_HOME_ASSISTANT_URL = "http://homeassistant:8123"


def parse_home_assistant_url(value: object) -> str:
    """Home Assistant's local address, without a trailing slash."""
    text = str(value or "").strip()
    parts = urlsplit(text)
    if (
        parts.scheme not in ("https", "http")
        or not parts.netloc
        or parts.path.strip("/")
        or parts.query
        or parts.fragment
    ):
        raise ConfigError(
            f"home_assistant_url must be an address like http://192.168.1.10:8123, not {text!r}."
        )
    return text.rstrip("/")


def _clamp_hours(value: object) -> int:
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return 24
    return min(168, max(1, hours))


def _proxy_header(value: object) -> str:
    text = str(value or "cloudflare").strip().lower().replace("-", "_")
    if text not in ("cloudflare", "x_forwarded_for", "none"):
        raise ConfigError("PROXY_HEADER must be cloudflare, x_forwarded_for, or none.")
    return text


def _truthy(value: object) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _split(value: str | None) -> tuple[str, ...]:
    return tuple(s.strip() for s in (value or "").split(",") if s.strip())


async def _supervisor_mqtt(token: str) -> MqttSettings:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            "http://supervisor/services/mqtt", headers={"Authorization": f"Bearer {token}"}
        ) as resp:
            if resp.status != 200:
                raise ConfigError(
                    f"The Supervisor has no MQTT broker for this app (HTTP {resp.status}). "
                    "Install and start an MQTT broker app such as Mosquitto."
                )
            data = (await resp.json())["data"]
    return MqttSettings(
        host=data["host"],
        port=int(data["port"]),
        username=data.get("username") or None,
        password=data.get("password") or None,
        tls=bool(data.get("ssl")),
    )


async def _supervisor_slug(token: str) -> str:
    """This app's slug, such as 1a2b3c4d_gaming_status_server. Never fatal:
    without it, Gaming Status just can't link straight to the web UI."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(
                "http://supervisor/addons/self/info", headers={"Authorization": f"Bearer {token}"}
            ) as resp:
                if resp.status != 200:
                    return ""
                slug = str(((await resp.json()).get("data") or {}).get("slug") or "")
    except Exception:  # noqa: BLE001
        return ""
    return slug if re.fullmatch(r"[a-z0-9_]{1,64}", slug) else ""


async def load_settings(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    data_dir = Path(env.get("GSS_DATA_DIR", "/data"))
    options_file = data_dir / "options.json"

    if env.get("SUPERVISOR_TOKEN") and options_file.exists():
        options = json.loads(options_file.read_text("utf-8"))
        return Settings(
            mode="app",
            data_dir=data_dir,
            mqtt=await _supervisor_mqtt(env["SUPERVISOR_TOKEN"]),
            public_url=parse_public_url(options.get("public_url")),
            invite_hours=_clamp_hours(options.get("invite_hours", 24)),
            approve_new_devices=bool(options.get("approve_new_devices", False)),
            log_level=str(options.get("log_level", "info")),
            proxy_header=_proxy_header(options.get("proxy_header")),
            home_assistant_url=(
                parse_home_assistant_url(options.get("home_assistant_url") or APP_HOME_ASSISTANT_URL)
                if options.get("public_page")
                else None
            ),
            admin_allowed_clients=(INGRESS_PROXY,),
            admin_allowed_hosts=None,
            app_slug=await _supervisor_slug(env["SUPERVISOR_TOKEN"]),
        )

    if not env.get("MQTT_HOST"):
        raise ConfigError("Set MQTT_HOST to your MQTT broker.")
    return Settings(
        mode="standalone",
        data_dir=data_dir,
        mqtt=MqttSettings(
            host=env["MQTT_HOST"],
            port=int(env.get("MQTT_PORT") or 1883),
            username=env.get("MQTT_USERNAME") or None,
            password=env.get("MQTT_PASSWORD") or None,
            tls=_truthy(env.get("MQTT_TLS", "")),
            ca_cert=env.get("MQTT_CA_CERT") or None,
        ),
        public_url=parse_public_url(env.get("PUBLIC_URL")),
        invite_hours=_clamp_hours(env.get("INVITE_HOURS", 24)),
        approve_new_devices=_truthy(env.get("APPROVE_NEW_DEVICES", "")),
        log_level=env.get("LOG_LEVEL", "info"),
        proxy_header=_proxy_header(env.get("PROXY_HEADER")),
        home_assistant_url=_standalone_home_assistant_url(env),
        public_port=int(env.get("PUBLIC_PORT") or PUBLIC_PORT),
        admin_port=int(env.get("ADMIN_PORT") or ADMIN_PORT),
        admin_allowed_clients=_split(env.get("ADMIN_ALLOWED_CLIENTS")),
        admin_allowed_hosts=tuple(h.lower() for h in _split(env.get("ADMIN_ALLOWED_HOSTS"))),
        admin_password=env.get("ADMIN_PASSWORD") or None,
    )


def _standalone_home_assistant_url(env: dict[str, str]) -> str | None:
    if not _truthy(env.get("PUBLIC_PAGE", "")):
        return None
    if not env.get("HOME_ASSISTANT_URL"):
        raise ConfigError("PUBLIC_PAGE is on: set HOME_ASSISTANT_URL to Home Assistant's local address.")
    return parse_home_assistant_url(env["HOME_ASSISTANT_URL"])
