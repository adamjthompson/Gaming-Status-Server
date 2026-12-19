#!/usr/bin/env python3
"""Pair with a Gaming Status Server and report a game, the way the Agent will.

For testing a Server (and its tunnel) before Gaming Status Agent supports it,
and as a working example of PROTOCOL.md. Needs aiohttp (pip install aiohttp).

  # Pair with an invite link (saves the token to try_client_token.txt):
  python scripts/try_client.py pair https://gaming.example.com/pair/7K4M-2QXP --profile test_device

  # Report a game, stay connected, and show commands sent to the device.
  # Ctrl+C disconnects without saying goodbye, so the Server publishes
  # Offline, as it would for a laptop that lost its connection.
  python scripts/try_client.py run https://gaming.example.com --game "Hades"

The sensor appears in Home Assistant as sensor.gsa_<profile>.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import aiohttp

TOKEN_FILE = Path("try_client_token.txt")


def state(profile_name: str, game: str) -> dict:
    playing = game != "Offline"
    return {
        "Profile Name": profile_name,
        "Game Title": game,
        "Launcher": "Test" if playing else "None",
        "Start Time": datetime.now().strftime("%Y-%m-%d %H:%M:%S") if playing else "None",
        "End Time": "None",
        "Machine": "try_client",
        "OS": "Test",
        "Epic Sandbox ID": "None",
        "GOG Game ID": "None",
        "Console": "None",
        "Ubisoft Game ID": "None",
        "Ubisoft Topic": "None",
    }


async def pair(link: str, profile: str) -> None:
    if "/pair/" not in link:
        sys.exit("Give the whole invite link, such as https://gaming.example.com/pair/7K4M-2QXP")
    server, code = link.rsplit("/pair/", 1)
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{server}/api/v1/pair", json={
            "code": code,
            "device": {"name": profile, "profile": profile, "agent": "try_client", "version": "0"},
        }) as resp:
            body = await resp.json()
            if resp.status != 200:
                sys.exit(f"Pairing failed ({resp.status}): {body.get('message')}")
    TOKEN_FILE.write_text(json.dumps({"server": server, "token": body["token"], "profile": body["device"]["profile"]}))
    print(f"Paired as \"{body['device']['label']}\", reporting as {body['device']['profile']}.")
    if not body["device"]["approved"]:
        print("The Server's owner must approve this device before it can report.")
    print(f"Token saved to {TOKEN_FILE.resolve()}")


async def run(server: str | None, game: str) -> None:
    saved = json.loads(TOKEN_FILE.read_text())
    server = (server or saved["server"]).rstrip("/")
    profile = saved["profile"]
    base = f"homeassistant/sensor/gsa_{profile}"
    ws_url = server.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/api/v1/agent"

    async with aiohttp.ClientSession() as http, http.ws_connect(ws_url, heartbeat=30) as ws:
        await ws.send_json({
            "type": "hello",
            "protocol": 1,
            "token": saved["token"],
            "agent": "try_client",
            "version": "0",
            "will": {"topic": f"{base}/state", "payload": json.dumps(state(profile, "Offline")), "retain": True},
        })
        welcome = await ws.receive_json()
        if welcome.get("type") != "welcome":
            sys.exit(f"Refused: {welcome.get('message')}")
        print(f"Connected as \"{welcome['device']['label']}\".")

        await ws.send_json({"type": "publish", "id": 1, "topic": f"{base}/config", "retain": True, "payload": json.dumps({
            "name": None,
            "has_entity_name": True,
            "default_entity_id": f"sensor.gsa_{profile}",
            "state_topic": f"{base}/state",
            "value_template": "{{ value_json['Game Title'] }}",
            "json_attributes_topic": f"{base}/state",
            "unique_id": f"gsa_{profile}",
            "device": {"identifiers": [f"gsa_client_{profile}"], "name": f"Gaming Status Agent ({profile})",
                       "manufacturer": "Gaming Status Agent"},
            "icon": "mdi:controller",
        })})
        await ws.send_json({"type": "publish", "id": 2, "topic": f"{base}/state", "retain": True,
                            "payload": json.dumps(state(profile, game))})
        await ws.send_json({"type": "subscribe", "id": 3, "topic": f"homeassistant/update/gsa_{profile}/install"})
        print(f"Reporting \"{game}\". Press Ctrl+C to drop the connection.")
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            print(json.loads(msg.data))
        print(f"Disconnected (code {ws.close_code}).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pair", help="pair with an invite link")
    p.add_argument("link")
    p.add_argument("--profile", default="try_client", help="the profile to report as (default: try_client)")
    r = sub.add_parser("run", help="connect and report a game")
    r.add_argument("server", nargs="?", help="the server address (default: the one paired with)")
    r.add_argument("--game", default="Test Game")
    args = parser.parse_args()
    try:
        asyncio.run(pair(args.link, args.profile) if args.command == "pair" else run(args.server, args.game))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
