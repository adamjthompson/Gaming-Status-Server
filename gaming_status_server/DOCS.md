# Gaming Status Server

Gaming Status Server lets [Gaming Status Agent](https://github.com/adamjthompson/Gaming-Status-Agent), including its [Steam Deck plugin](https://adamjthompson.github.io/Gaming-Status-Agent/steam-deck/), report games from outside your home network: a laptop on the road, a Steam Deck at a friend's house, or a friend's PC in another city. It works even when your internet provider gives you no public address (CGNAT). It can also serve Gaming Status's [public page](https://adamjthompson.github.io/Gaming-Status-Server/public-page/), so Home Assistant itself never has to be reachable from the internet.

Devices need Gaming Status Agent 2026.12.5 or later (Windows 1.7.0, Linux 1.4.0) or its Steam Deck plugin 0.3.0 or later.

**Full documentation, with screenshots, is at [adamjthompson.github.io/Gaming-Status-Server](https://adamjthompson.github.io/Gaming-Status-Server/).**

## Requirements

- Home Assistant with an MQTT broker app (such as Mosquitto) and the [Gaming Status](https://github.com/adamjthompson/Gaming-Status) integration.
- Gaming Status 2026.12.11 or later for choosing a **Player** on invites, approving devices from **Settings → Repairs**, and sharing players with friends.
- A way for remote devices to reach the Server. A **Cloudflare Tunnel** is recommended: it's free, needs no open ports, and works behind CGNAT. It needs a domain name managed by Cloudflare. [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) works too.

## Setup

1. **Install the app** and start it.
2. **Create a tunnel to port 8765.** With the Cloudflared app for Home Assistant, add a public hostname such as `gaming.example.com` with the service `http://homeassistant:8765`. If that doesn't connect, use your Home Assistant machine's IP address in place of `homeassistant`. Point the tunnel at port **8765 only**, never at the app's web UI.
3. **Set the Public URL** option to the tunnel's address, such as `https://gaming.example.com`, and restart the app.
4. **Invite a device.** Open the app's web UI (**Gaming Status Server** in the sidebar). Under **Agents → Invite an Agent**, enter a name for the device. Change the **Expiration (hours)** if you need to, then select **Create invite**. If the device should wait for your approval, select **Requires approval** next to the new invite before you send it. Send the person the invite link. They paste it into the Agent's **Connection Settings**, under **Pair with Invite...**. On a Steam Deck, it's easier to type the server address and the 8-character code.
5. **Assign the sensor.** When the device first connects, its sensor (`sensor.gsa_<device name>`) appears in Home Assistant. Select it for the right player in Gaming Status, just as for an Agent at home.

Each invite works once, and only until it expires (after 24 hours unless you change it). Invites that haven't been used yet are listed under **Open Invites** in the same section. There, you can select **Show** to see an invite's code, link, and QR code again, cancel it, or, for an Agent, change **Requires approval**. After the Server restarts, **Show** becomes **New Code**, which replaces the invite's code and link, because codes are never saved.

## Options

| Option | What it does |
|---|---|
| **Public URL** | The address remote devices use, such as `https://gaming.example.com`. Invite links and QR codes are built from it, and friends' Servers connect to it. Without it, device invites show only a code, and you can't create friend invites. |
| **Visitor address header** | How the Server finds each visitor's real address behind your tunnel, for its limits on each visitor: wrong invite codes, unfinished connections, and public page requests. `cloudflare` (the default) for a Cloudflare Tunnel; `x_forwarded_for` for Tailscale Funnel or a reverse proxy such as nginx, Caddy, or Traefik; `none` if nothing is in front of the Server. With the wrong setting, every visitor can look like the same address, or a visitor can pretend to be many. |
| **Public page** | Serve Gaming Status's public page at the Server's public URL. Off by default. See [Public page](https://adamjthompson.github.io/Gaming-Status-Server/public-page/). |
| **Home Assistant URL** | Where the Server fetches the public page from. Leave blank for Home Assistant on this machine (`http://homeassistant:8123`). Set it only if Home Assistant uses HTTPS itself (`https://homeassistant:8123`) or a different port. |
| **Log level** | How much the app writes to its log. |

## Security

- Only port 8765 should be reachable from the internet, and only through your tunnel. It accepts pairing requests, paired devices, and friends' Servers, and answers `/healthz`. With **Public page** on, it also serves the public page. Nothing else is reachable on it. Don't forward it on your router.
- The web UI is only reachable through Home Assistant, which handles login.
- With **Public page** on, only the public page's own addresses are passed on to Home Assistant, and only for reading. Images opened directly can't run scripts.
- Each device may only report its own sensor and update entity, using exactly the topics and template Gaming Status Agent uses. It can't add other entities, change other devices' sensors, or reach any other part of Home Assistant.
- Codes and device keys are stored only as hashes. Wrong codes are rate limited, so guessing one isn't practical. Device codes, friend codes, and friend leave requests each have their own limit, so filling one doesn't lock out the others.
- **An invite link works like a password until it's used.** Send it only to the person it's for, not to a group chat. If a link may have been seen by others, cancel it under **Open Invites** and create a new one. If you can't be sure who'll see a link, set a short **Expiration** when you create it, or select **Requires approval** before you send it.
- A device can't take over a sensor Home Assistant already has unless the invite named it, or you approve it.
- Devices can't add links or pictures to what Home Assistant shows, and each device has limits on message size, sending speed, how many messages can wait for it, and how much it stores on your broker.
- Friends' Servers can only send the players you've added from them, within size and speed limits. Links in what they send are kept only for known game image services and Gaming Status's own artwork; anything else is removed. Images they send are accepted only if one of those players uses them, and only as PNG, JPEG, GIF, or WebP files of at most 512 KiB that match what the player's sensor says. A child's gaming activity you share is visible to that friend's household.
- Connections that haven't identified themselves yet are limited, per address and overall, and dropped after 10 seconds, so idle connections can't tie the Server up. A home's IPv6 addresses count as one address. Pairing, devices, and friends each have their own slots.
- A friend's Server must show its key before its connection may send more than a few KB, so someone who isn't your friend can't make the Server use up memory.
- Visitors to the public page can only cause so many requests to Home Assistant, each on their own and all together, so one visitor can't use up Home Assistant's limit for everyone.
- **Your MQTT broker is trusted.** Anything that can log in to it can already create and change Home Assistant entities directly. It can also act for the Server and Gaming Status, for example approving waiting devices or taking a sensor off a player. Give broker accounts only to apps you trust, and don't make the broker reachable from the internet.
- To report a security problem, see [SECURITY.md](https://github.com/adamjthompson/Gaming-Status-Server/blob/main/SECURITY.md). Please don't open a public issue for it.

## More

- [How it works](https://adamjthompson.github.io/Gaming-Status-Server/how-it-works/)
- [Agents](https://adamjthompson.github.io/Gaming-Status-Server/agents/server/): approving, pausing, and revoking devices, [Agents on your MQTT broker](https://adamjthompson.github.io/Gaming-Status-Server/agents/mqtt-broker/), and [updates and diagnostics](https://adamjthompson.github.io/Gaming-Status-Server/agents/updates-diagnostics/)
- [Public page](https://adamjthompson.github.io/Gaming-Status-Server/public-page/)
- [Sharing players with friends](https://adamjthompson.github.io/Gaming-Status-Server/friends/)
- [Running it with Docker](https://adamjthompson.github.io/Gaming-Status-Server/docker/)
- [Troubleshooting](https://adamjthompson.github.io/Gaming-Status-Server/troubleshooting/)
