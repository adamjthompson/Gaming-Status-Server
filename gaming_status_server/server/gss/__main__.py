"""Start the Server: python -m gss"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import sys
import time

from aiohttp import web

from . import __version__
from .admin_app import create_admin_app
from .broker import MqttBroker
from .config import ConfigError, load_settings
from .friends import Friends
from .ha_link import HomeAssistantLink
from .mqtt_agents import MqttAgents
from .page_proxy import PageProxy
from .public_app import create_public_app
from .relay import Relay
from .store import Store

# How often revoked devices past their 30 days are removed.
CLEANUP_INTERVAL = 60 * 60
# How often the Server notes which paired devices report over MQTT instead.
OVER_MQTT_INTERVAL = 60
# How long stopping waits for requests still being answered. Devices and
# friends are disconnected first (relay.py, friends.py).
STOP_TIMEOUT = 3

_LOG = logging.getLogger("gss")

# Invite codes in addresses (/pair/<code>, /friend/<code>) and the public
# page's ?key=, hidden in the access log.
_SECRET_IN_PATH = re.compile(r"((?:^|\s)/(?:pair|friend)/)[^\s?#\"]+")
_SECRET_IN_QUERY = re.compile(r"([?&]key=)[^\s&#\"]+")


class HideCodes(logging.Filter):
    """Hides invite codes and page keys in access log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        hidden = _SECRET_IN_QUERY.sub(r"\1[hidden]", _SECRET_IN_PATH.sub(r"\1[hidden]", message))
        if hidden != message:
            record.msg = hidden
            record.args = None
        return True


def configure_access_log(log_level: str) -> None:
    """aiohttp's access log names every request: kept for debugging only,
    with invite codes and page keys hidden."""
    access = logging.getLogger("aiohttp.access")
    access.setLevel(logging.INFO if log_level == "debug" else logging.WARNING)
    if not any(isinstance(f, HideCodes) for f in access.filters):
        access.addFilter(HideCodes())


async def run() -> None:
    settings = await load_settings()
    logging.getLogger().setLevel(settings.log_level.upper())
    configure_access_log(settings.log_level)
    if settings.mode == "standalone" and not settings.admin_allowed_clients and not settings.admin_password:
        _LOG.warning(
            "The web UI on port %s has no password: anyone who can reach that port can manage your devices "
            "and friends. Keep the port open only on this computer, as docker-compose.example.yml does, "
            "or set ADMIN_PASSWORD.", settings.admin_port,
        )

    if settings.mode == "standalone":
        for name in ("INVITE_HOURS", "APPROVE_NEW_DEVICES"):
            if os.environ.get(name):
                _LOG.warning("%s is no longer used: choose this for each invite in the web UI.", name)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(settings.data_dir / "server.db")
    relay_broker = MqttBroker(settings.mqtt)
    relay = Relay(store, relay_broker)

    page = PageProxy(settings.home_assistant_url) if settings.home_assistant_url else None
    # Its own connection slots, separate from devices'.
    friends = Friends(store, art_folder=settings.data_dir / "shared_art")
    agents = MqttAgents()
    link = HomeAssistantLink(relay_broker, store, app_slug=settings.app_slug, friends=friends,
                             agents=agents)
    public = web.AppRunner(create_public_app(
        store, relay, proxy_header=settings.proxy_header,
        page=page, on_paired=link.changed, friends=friends,
    ), shutdown_timeout=STOP_TIMEOUT)
    admin = web.AppRunner(create_admin_app(settings, store, relay, page=page, link=link, friends=friends),
                          access_log=None, shutdown_timeout=STOP_TIMEOUT)
    await public.setup()
    await admin.setup()
    await web.TCPSite(public, port=settings.public_port).start()
    await web.TCPSite(admin, port=settings.admin_port).start()
    _LOG.info(
        "Gaming Status Server %s: devices connect on port %s, admin UI on port %s",
        __version__, settings.public_port, settings.admin_port,
    )
    if page:
        _LOG.info("Public page: serving Gaming Status's public page from %s", page.base_url)
    if not settings.public_url:
        _LOG.warning("No public URL set: invites will show only a code. Set it to your tunnel's address.")

    async def clean_up() -> None:
        while True:
            now = time.time()
            removed = store.remove_old_revoked(now)
            if removed:
                _LOG.info("Removed %d device(s) revoked more than 30 days ago", removed)
            removed = store.remove_old_invites(now)
            if removed:
                _LOG.debug("Removed %d invite(s) used or expired more than 30 days ago", removed)
            await asyncio.sleep(CLEANUP_INTERVAL)

    async def note_over_mqtt() -> None:
        while True:
            await asyncio.sleep(OVER_MQTT_INTERVAL)
            agents.remember(store, relay)

    cleanup = asyncio.create_task(clean_up())
    over_mqtt = asyncio.create_task(note_over_mqtt())
    link.start()
    friends.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()

    _LOG.info("Stopping")
    cleanup.cancel()
    over_mqtt.cancel()
    await friends.close()
    await link.close()
    # Devices are shown Offline until they reconnect and report again.
    await relay.shutdown()
    await public.cleanup()
    await admin.cleanup()
    if page:
        await page.close()
    store.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(run())
    except ConfigError as err:
        _LOG.error("%s", err)
        sys.exit(1)


if __name__ == "__main__":
    main()
