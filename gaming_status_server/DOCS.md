# Gaming Status Server

Gaming Status Server lets [Gaming Status Agent](https://github.com/adamjthompson/Gaming-Status-Agent) and [Gaming Status for Decky](https://github.com/adamjthompson/Gaming-Status-Decky) report games from outside your home network: a laptop on the road, a Steam Deck at a friend's house, or a friend's PC in another city. It works even when your internet provider gives you no public address (CGNAT). It can also serve Gaming Status's [public page](#public-page), so Home Assistant itself never has to be reachable from the internet.

Devices need Gaming Status Agent 2026.12.5 or later (Windows 1.7.0, Linux 1.4.0) or Gaming Status for Decky 0.3.0 or later.

## How it works

- Devices at home keep connecting to your MQTT broker directly, as they do today. Nothing changes for them, and the web UI lists them too, under [MQTT Broker](#mqtt-broker).
- A remote device connects to the Server over HTTPS instead, through a tunnel such as Cloudflare Tunnel. The Server passes its reports to your MQTT broker on the same topics the Agent uses, so the Gaming Status integration sees the same sensor either way.
- You connect a device by sending it an **invite**: a link (or a short code) that works once. There's no broker address or password to share, and you can cut off any device on its own.
- If a device loses its connection, the Server marks it Offline, as the broker does for a directly connected Agent.
- If you turn on **Public page**, visitors open Gaming Status's public page at the Server's address. The page is still built by Gaming Status in Home Assistant; the Server passes each request to Home Assistant on your network.

## Requirements

- Home Assistant with an MQTT broker app (such as Mosquitto) and the [Gaming Status](https://github.com/adamjthompson/Gaming-Status) integration.
- Gaming Status 2026.12.11 or later for choosing a **Player** on invites, approving devices from **Settings → Repairs**, and sharing players with friends.
- A way for remote devices to reach the Server. A **Cloudflare Tunnel** is recommended: it's free, needs no open ports, and works behind CGNAT. It needs a domain name managed by Cloudflare. [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) works too.

## Setup

1. **Install the app** and start it.
2. **Create a tunnel to port 8765.** With the Cloudflared app for Home Assistant, add a public hostname such as `gaming.example.com` with the service `http://homeassistant:8765`. If that doesn't connect, use your Home Assistant machine's IP address in place of `homeassistant`. Point the tunnel at port **8765 only**, never at the app's web UI.
3. **Set the Public URL** option to the tunnel's address, such as `https://gaming.example.com`, and restart the app.
4. **Invite a device.** Open the app's web UI (**Gaming Status Server** in the sidebar). Under **Agents → Invite an Agent**, enter a name for the device. Change the **Expiration (hours)** if you need to, then select **Create invite**. If the device should wait for your approval, select **Requires approval** next to the new invite before you send it. Send the person the invite link. They paste it into the Agent's **Connect to Gaming Status Server** option. On a Steam Deck, it's easier to type the server address and the 8-character code.
5. **Assign the sensor.** When the device first connects, its sensor (`sensor.gsa_<device name>`) appears in Home Assistant. Select it for the right player in Gaming Status, just as for an Agent at home.

Each invite works once, and only until it expires (after 24 hours unless you change it). An invite's code and link are shown only when it's created, so create a new one if it gets lost. Invites that haven't been used yet are listed under **Open Invites** in the same section, where you can cancel them or, for an Agent, change **Requires approval**.

## Options

| Option | What it does |
|---|---|
| **Public URL** | The address remote devices use, such as `https://gaming.example.com`. Invite links and QR codes are built from it, and friends' Servers connect to it. Without it, device invites show only a code, and you can't create friend invites. |
| **Visitor address header** | How the Server finds each visitor's real address behind your tunnel, for its limits on each visitor: wrong invite codes, unfinished connections, and public page requests. `cloudflare` (the default) for a Cloudflare Tunnel; `x_forwarded_for` for Tailscale Funnel or a reverse proxy such as nginx, Caddy, or Traefik; `none` if nothing is in front of the Server. With the wrong setting, every visitor can look like the same address, or a visitor can pretend to be many. |
| **Public page** | Serve Gaming Status's public page at the Server's public URL. Off by default. See [Public page](#public-page). |
| **Home Assistant URL** | Where the Server fetches the public page from. Leave blank for Home Assistant on this machine (`http://homeassistant:8123`). Set it only if Home Assistant uses HTTPS itself (`https://homeassistant:8123`) or a different port. |
| **Log level** | How much the app writes to its log. |

## Agents

The web UI's **Agents** section has two lists, named for how each Agent reports to Home Assistant: **Server** and **MQTT Broker**.

### Server

**Server** lists every device paired with this Server, with its status:

- **Online** or **Offline**: whether it's connected right now.
- **Waiting for approval**: paired, but waiting for you to select **Approve**. This happens when its invite had **Requires approval** selected, or when the device takes over an existing sensor (see below).
- **Paused**: stopped for now with the **Pause** button. Its sensor shows Offline, and it keeps its pairing and its name. **Resume** lets it report again: it reconnects by itself within about a minute, with no new invite. The same button switches between **Pause** and **Resume**.
- **Revoked**: cut off for good. Revoking takes effect right away, and the device needs a new invite to reconnect. You can also choose to remove its sensor, its update entity, and its Ubisoft data from Home Assistant. With Gaming Status 2026.12.11 or later, the sensor is also taken off its player, and the player's play history is kept. Leave that off if the computer now reports over MQTT. Use it when a device is lost or its pairing can't be trusted; use **Pause** to stop a device for a while. A revoked device stays listed for 30 days, then is removed automatically. **Remove** clears it sooner.
- **Uses the name of an existing sensor**: shown with **Waiting for approval** when the device reports as a sensor Home Assistant already has, such as a computer that used to connect over MQTT. Approve it only if that's the computer you expect. After approval, selecting the ⓘ next to its status opens a line below the device saying it replaced that sensor.

**Pause** (or **Resume**), **Rename**, and **Revoke** are icon buttons: hover over one to see its name. **Approve** and **Remove** are text buttons.

**Sensor** is the device's sensor, such as `gsa_voidbox` for `sensor.gsa_voidbox`. Two devices can't use the same sensor.

**Expiration (hours)** on an invite is how long it works if nobody uses it: 24 hours unless you change it, and at most 168 (a week). Friend invites have it too.

**Requires approval** on an invite makes the device wait after pairing until you approve it. It's off unless you select it, either next to the invite you just created or under **Open Invites**. It's saved right away, and you can change it until the invite is used, so select it before you send the invite. Use it when the link might reach someone else. A device that would take over an existing sensor waits for approval either way, unless the invite has its **Current device name**.

**Player** on an invite (optional) names the Gaming Status player the device belongs to. The list appears once Gaming Status 2026.12.11 or later shares this broker. Choose a player, or **New player…** and a name. Once you've approved the device and its sensor appears in Home Assistant, Gaming Status adds the sensor to that player's **Gaming Status Agent Sensors**, or creates the new player with it. If the sensor already belongs to someone else, or the player was removed in the meantime, nothing changes, and **Settings → Repairs** says why.

**Approval alerts:** the Server adds a **Devices waiting for approval** sensor to Home Assistant, under a **Gaming Status Server** device. Its state is how many devices are waiting, and its `devices` attribute lists their names, so you can use it in automations, for example to send a notification to your phone. Gaming Status 2026.12.11 or later also lists waiting devices in **Settings → Repairs** until you've approved or revoked them. From Gaming Status 2026.12.11, the issue links to this app's web UI, and selecting **Submit** in it approves all the devices it lists.

**Current device name** on an invite (optional) fixes the name the device must report as, and a note under the form says so while it's filled in. Use it when you know the name, especially to move an existing device over: the device can then take over its sensor without waiting for approval (unless you also select **Requires approval** once the invite is created), and the invite can't be used for any other sensor. To move a device that's already connected at home over to the Server, keep its device name in the Agent the same: its sensor, player assignment, and history carry over.

### MQTT Broker

Below it, **MQTT Broker** lists the Agents that report straight to your MQTT broker instead of through the Server, usually computers at home. You don't need to set anything up: the Server reads their sensors from the broker it already uses, so it finds every Agent that reports to that broker, whether or not it belongs to a player. An Agent that reports to a different broker isn't listed. The list appears only when there's an Agent to show.

- **Online**: the Agent is running.
- **Offline**: the Agent has quit, or lost its connection to the broker.
- **Unknown**: the Agent is too old to say whether it's running. It needs Gaming Status Agent 2026.12.8 or later (Windows 1.7.3, Linux 1.4.3) or Gaming Status for Decky 0.3.3 or later, which add an `Agent Status` attribute to the sensor. A game it's playing still shows behind the ⓘ.

**Last seen** is **Now** while the Agent is online, and otherwise when the Server last saw it change. The broker doesn't keep that time, so it shows **—** for an Agent that hasn't changed since the Server started. Select the ⓘ next to the status to open a line below the Agent with more about it: what it's playing (or **Not playing**), an available update, and the computer's name.

**Move to Server** fills in **Invite an Agent** with the Agent's name and its **Current device name**, so it keeps its sensor, player, and play history, and takes over the sensor without needing your approval. Select **Create invite** and send the link to that computer. Once it's paired and approved, it's listed under **Server** instead.

**Remove** (the trash icon) appears for an Agent that isn't online. Use it for a sensor that's no longer used, such as one from a computer you've replaced. Gaming Status 2026.12.11 or later takes the sensor off its player and keeps the player's play history. Then the Server removes the sensor, its update entity, and its Ubisoft data from your broker, and so from Home Assistant. If that Agent runs again, its sensor comes back. To stop it reporting for good, uninstall it on that computer.

A paired device that's Offline under **Server** but **Online** on the broker is reporting over MQTT instead of through this Server. The ⓘ next to its status says so.

### Updates & Diagnostics

These work for Agents in both lists.

- **Update available:** when the Agent's update check has found a newer version, the ⓘ next to the status turns amber and pulses, and opening it says **Update x.y.z available**. It stops pulsing once you've opened it in that browser, and pulses again for the next version. It stays amber until the Agent is updated. This is how a Steam Deck's update shows, since it can't be installed from here. It needs the Agent's **Check for Updates Daily** on.
- **Install update** (the download icon) installs it, as the **Install** button on the Agent's update entity in **Settings → Updates** does. It appears only while the Agent is online and can replace itself: the Windows Agent run from a folder it can write to. If a game is running there, the Agent waits until it ends, and the ⓘ says **The update installs when the current game ends.** (Windows Agent 1.7.5 or later). If that computer is turned off or the Agent is closed during the wait, select **Install update** again once it's back online. The ⓘ says **Updating to x.y.z…** while the update installs, until the Agent restarts with the new version. On Linux, download the update yourself. On a Steam Deck, install the new zip as before.
- **Diagnostics** (the clipboard icon) asks an online Agent for its **Run Diagnostics** report and shows it, with a **Copy** button. That's the same report as the Agent's tray menu shows: its settings without passwords, the launchers and games it found, window titles, and launcher processes. The report isn't saved. It needs Gaming Status Agent 2026.12.9 or later (Windows 1.7.4, Linux 1.4.4) or Gaming Status for Decky 0.3.4 or later. Each computer can refuse with **Allow Remote Diagnostics** in the Agent's tray menu, or **Allow remote diagnostics** in the Steam Deck plugin's settings.

Home Assistant shows updates in **Settings → Updates**, not in Repairs, so the Server doesn't add a Repairs issue for them. From Gaming Status for Decky 0.3.4, a Steam Deck has an update entity too, with a link to the new release. Through the Server, that needs Server 0.8.0 or later: earlier versions refuse the Steam Deck's update entity, because its link isn't to a Gaming Status Agent release.

## Public page

Gaming Status has an optional public page that anyone with the link can view without logging in. Normally, Home Assistant must be reachable from the internet for that. With **Public page** on, the Server serves the page at its own public URL instead, through the tunnel you already have.

1. In Gaming Status, set up the page: turn on **Enable public page**, and **Show on public page** for each player you want to share.
2. Here, turn on **Public page** and restart the app.
3. In Gaming Status's public page settings, set **Public page URL** to this Server's public URL, such as `https://gaming.example.com`. Notification links and link previews then point here.
4. Open `https://gaming.example.com/gaming_status/public`. If **Require private link** is on in Gaming Status, add the key: the link at the top of Gaming Status's public page settings has it.

The Server's bare address, `https://gaming.example.com/`, also opens the page, so it's a shorter link to share. With a private link, add the key to it: `https://gaming.example.com/?key=…`. Without one, anyone who opens the bare address sees the page.

Gaming Status still decides everything about the page: which players appear, what's filtered out, the layout, the theme, and the private link key. The Server passes on only the page's own addresses: the page, its data and scripts, cached artwork in `/local/gaming_status_cache/`, image overrides in `/local/gaming_status/`, and gamerpics. The rest of Home Assistant, including the rest of `/local/`, isn't reachable through the Server. Artwork paths must be image files.

The Server limits each visitor to 120 requests a minute for the page, its data, and its scripts, and 1,200 a minute for images, since a game library can show hundreds of covers. It keeps short-lived copies of the page (10 seconds), its data (30 seconds), scripts and versioned artwork (a day), other artwork (10 minutes), and avatars and gamerpics (30 seconds), so Home Assistant sees only a few requests, however many people are watching. Requests for the page and its data that those copies can't answer go to Home Assistant, and are limited to 30 a minute for each visitor and 90 a minute for all visitors together. The web UI shows **Public page on** next to the version, an **Open public page** button, and a warning if the Server can't reach Home Assistant. If Gaming Status's page needs its private link, the Server doesn't have the key, so the web UI asks you to use the link in Gaming Status's settings instead of showing the button.

## Friends

Share your Gaming Status players with friends who also run Gaming Status Server, and add theirs to your Home Assistant. It works both ways over one connection, and only one of you needs a public URL: a friend behind CGNAT without a tunnel can still connect to you. Two friends who both have no public URL can't link.

This needs Gaming Status 2026.12.11 or later on both sides, sharing the Server's MQTT broker.

**Adding a friend**

Only one of you needs a public URL: the one who sends the invite.
1. Under **Friends → Add a Friend → Invite a Friend**, enter your friend's name, change the **Expiration (hours)** if you need to, and select **Create invite**. Send them the link. It works once, and only until it expires. Until it's used, it's listed under **Open Invites** in the Friends section.
2. Your friend pastes it under **Accept an Invite** in their Server's web UI, with your name, and selects **Connect**.

Each friend then has a card showing whether they're **Online**, who invited whom, and two lines: what you're sending them (**↑**) and what you're receiving from them (**↓**). While they're offline, the card also says when they last connected (**Last connected**). **Rename** changes the name you gave them.

**Choosing what you send.** Select **Choose…** on the **↑ Sending to** line:
- **Your players:** different friends can get different players. Nothing is shared until you select a player. A player your friend hasn't added yet shows "(not added by them yet)".
- **Share gamertags:** off by default. When it's off, account names on each platform and Discord pictures are removed.

**Choosing what you receive.** Select **Choose…** on the **↓ Receiving from** line:
- **Their players:** a player they've just started sharing is marked **New**, and isn't added to your Home Assistant until you select it.
- **Include their game libraries:** libraries are the largest part. Leave this off to add their players without their libraries. Libraries are sent again only when they change, and a library's artwork is shown from its public address, not downloaded.

What's shared for each player is what Gaming Status shows for them: their current game, each platform's sensor, play history, achievements, and artwork, with the same filtering as the public page. Your friend's Gaming Status downloads game artwork from where yours got it, or uses its own copy; custom artwork and avatars are sent through the Servers. Credentials, account IDs, and parental controls are never shared. Your friends' players are never passed on to your other friends, and never appear on your public page.

**Only what changed is sent.** A sensor is sent again only when it changes. After either Server restarts or the connection drops, only what changed meanwhile is sent. Each friend can store at most 128 MiB on your broker; past that, nothing new from them is stored, and the Server's log says so. Each friend can also store at most 5,000 images, and 200 sensors for each player; past those, new ones aren't stored.

**Online or Offline.** Each friend's card shows whether their Server is connected to yours right now. In Home Assistant, Gaming Status adds a connectivity sensor for each friend, such as `binary_sensor.gaming_status_friend_alex`, for dashboards and automations. While a friend is offline, their players' sensors are unavailable.

**Pause and Remove.** **Pause** stops sharing both ways for now and keeps your choices. If your friend connects to you, their Server reconnects within about a minute after you resume. **Remove** ends it on both sides: each of you stops receiving the other's players, and sharing again needs a new invite. If your friend removes you, their card shows **Removed you** and says "They removed you as a friend. Remove them here too." Select **Remove** to clear the card.

**Testing on your own.** You can link your Server to itself: create a friend invite, then paste it under **Accept an Invite** on the same Server. You get two cards labeled **This Server (test)**, one for each end of the link: "You invited them" is the end that sent the invite, and "They invited you" is the end that used it. Send a test player on one card, and select it under **Receiving from** on the other. While the test link exists, that player also counts a second time in Players Online.

## Security

- Only port 8765 should be reachable from the internet, and only through your tunnel. It accepts pairing requests, paired devices, and friends' Servers, and answers `/healthz`. With **Public page** on, it also serves the public page. Nothing else is reachable on it. Don't forward it on your router.
- The web UI is only reachable through Home Assistant, which handles login.
- With **Public page** on, only the public page's own addresses are passed on to Home Assistant, and only for reading. Images opened directly can't run scripts.
- Each device may only report its own sensor and update entity, using exactly the topics and template Gaming Status Agent uses. It can't add other entities, change other devices' sensors, or reach any other part of Home Assistant.
- Codes and device keys are stored only as hashes. Wrong codes are rate limited, so guessing one isn't practical. Device codes, friend codes, and friend leave requests each have their own limit, so filling one doesn't lock out the others.
- **An invite link works like a password until it's used.** Send it only to the person it's for, not to a group chat. If a link may have been seen by others, cancel it under **Open Invites** and create a new one. If you can't be sure who'll see a link, set a short **Expiration** when you create it, or select **Requires approval** before you send it.
- A device can't take over a sensor Home Assistant already has unless the invite named it, or you approve it.
- Devices can't add links or pictures to what Home Assistant shows, and each device has limits on message size, sending speed, and how much it stores on your broker.
- Friends' Servers can only send the players you've added from them, within size and speed limits. Links in what they send are kept only for known game image services and Gaming Status's own artwork; anything else is removed. Images they send are accepted only if one of those players uses them, and only as PNG, JPEG, GIF, or WebP files of at most 512 KiB that match what the player's sensor says. A child's gaming activity you share is visible to that friend's household.
- Connections that haven't identified themselves yet are limited, per address and overall, and dropped after 10 seconds, so idle connections can't tie the Server up. A home's IPv6 addresses count as one address. Pairing, devices, and friends each have their own slots.
- A friend's Server must show its key before its connection may send more than a few KB, so someone who isn't your friend can't make the Server use up memory.
- Visitors to the public page can only cause so many requests to Home Assistant, each on their own and all together, so one visitor can't use up Home Assistant's limit for everyone.
- **Your MQTT broker is trusted.** Anything that can log in to it can already create and change Home Assistant entities directly. It can also act for the Server and Gaming Status, for example approving waiting devices or taking a sensor off a player. Give broker accounts only to apps you trust, and don't make the broker reachable from the internet.
- To report a security problem, see [SECURITY.md](https://github.com/adamjthompson/Gaming-Status-Server/blob/main/SECURITY.md). Please don't open a public issue for it.

## Without the Home Assistant app store (Container or Core)

Run the Server with Docker Compose: copy [docker-compose.example.yml](https://github.com/adamjthompson/Gaming-Status-Server/blob/main/docker-compose.example.yml) next to this repository's `gaming_status_server` folder, fill in your MQTT broker and public URL, and start it. To serve the public page, set `PUBLIC_PAGE` to `true` and `HOME_ASSISTANT_URL` to Home Assistant's address on your network, such as `http://192.168.1.10:8123`. The file includes an optional Cloudflare Tunnel service. Its version is pinned, so updating it is your choice: the file says how.

The web UI is at `http://localhost:8097` on the computer running it. It has no login of its own, so by default it only answers on that computer. To open it from another device, follow the comments in the file and set `ADMIN_PASSWORD`. Until a password or `ADMIN_ALLOWED_CLIENTS` is set, the Server's log reminds you at startup that the web UI has no password.

## Troubleshooting

| Problem | What to check |
|---|---|
| "That invite code isn't valid" | Codes work once and expire. Create a new invite. |
| "Too many wrong codes" | Wait 15 minutes, then try again with the right code. |
| "…already reports as…" | Another device uses that name. Revoke it in the web UI, or give the new device a different name in the Agent. |
| A device can't connect | Open `https://<your public URL>/healthz` from outside your network (on a phone with Wi-Fi off). It should show `{"ok": true}`. If it doesn't, check the tunnel. |
| A device keeps disconnecting | The app's log says why. "Can't reach the MQTT broker" means the broker app isn't running. |
| The public page says "The page isn't available right now." | The Server couldn't reach Home Assistant. The web UI's warning and the app's log say why. Check that Home Assistant is running, and the **Home Assistant URL** option if you set one. |
| The public page says "Not found" | Gaming Status's page is off, no player has **Show on public page** on, or the private link key is missing or wrong. Copy the link from Gaming Status's public page settings and change only its address. |
| The public page says "The page is busy. Try again in a minute." | Many visitors at once, or one visitor making many requests the Server can't answer from its copies. Wait a minute, then reload the page. |
| "Set the Server's public URL first: your friend's Server connects to it." | Set the **Public URL** option in the app's configuration, and restart the app. Then create the friend invite again. |
| The app's log says "Your friend's Gaming Status Server is a different version. Update both." | Update both Servers to the latest version. |
| No sensor in Home Assistant | The device must connect once after pairing. Check that it shows **Online** in the web UI. |
