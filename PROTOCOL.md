# Gaming Status Server protocol, version 1

How Gaming Status Agent, Gaming Status for Decky, and any other client talk to a Gaming Status Server. In short, the Server relays MQTT publish and subscribe over a WebSocket, limited to the device's own topics. A client that already speaks MQTT to Home Assistant keeps its payloads and topics exactly as they are; only the transport changes.

[scripts/try_client.py](scripts/try_client.py) is a complete, working client.

## Pairing

The user pastes an invite link such as `https://gaming.example.com/pair/7K4M-2QXP`. The server address is everything before `/pair/`, and the code is everything after it. Users may also type the server address and the code separately. Send the code as typed: the Server ignores case, spaces, and dashes, and reads O as 0 and I and L as 1.

```http
POST /api/v1/pair
Content-Type: application/json

{
  "code": "7K4M-2QXP",
  "device": {
    "name": "Bob",            // shown to the user; optional
    "profile": "bob",         // the profile this device reports as (see Topics)
    "agent": "windows",       // windows, linux, decky, ...
    "version": "2026.12.1"
  }
}
```

**Success: `200`**

```json
{
  "protocol": 1,
  "token": "gss_…",
  "device": {"id": "…", "label": "Bob's laptop", "profile": "bob", "approved": true},
  "websocket": "/api/v1/agent"
}
```

Store the token encrypted (Windows: DPAPI, as the MQTT password is stored today). It doesn't expire; the Server's owner can revoke it.

**`approved` can be `false`.** The device is then paired but waits for the Server's owner. Connecting closes with 4003 until they approve it. This happens when:

- the owner selected **Requires approval** on the invite (before 0.9.0, the **Approve new devices** option applied to every invite);
- Home Assistant already has a sensor for this profile (`homeassistant/sensor/gsa_<profile>/config` is on the broker), and the invite didn't name this device. A leaked invite then can't take over someone's existing sensor without the owner noticing;
- the Server couldn't check the broker for an existing sensor.

Tell the user it's waiting for approval, and keep the token.

**Errors:** every error is JSON, `{"error": "<code>", "message": "<text to show the user>"}`.

| Status | `error` | Meaning |
|---|---|---|
| 400 | `invalid_code` | Wrong, used, or expired code. These are deliberately indistinguishable. |
| 409 | `profile_in_use` | Another active device reports as this profile. |
| 408 | `timeout` | The request body took more than 10 seconds to arrive. Try again. |
| 409 | `profile_mismatch` | The invite names a device (`sensor.gsa_<profile>`), and this device reports as another one. The invite isn't used up: show the message, which names the expected sensor, and let the user change the device name and try again. |
| 429 | `too_many_attempts` | Too many wrong codes. Wait for `Retry-After` seconds. |
| 503 | `busy` | Too many unfinished requests from this address or overall. Wait for `Retry-After` seconds, then try again. |
| 415 / 400 | `bad_request` | Not a JSON object. |

## The WebSocket

Connect to `wss://<server>/api/v1/agent` (`ws://` for `http://` servers). All messages are JSON text frames.

### Hello and welcome

The first message must be `hello`, within 10 seconds. Connections that haven't sent it are limited per address and overall: past the limit, the upgrade is refused with HTTP 503 and `Retry-After`. Treat that like network trouble and retry with backoff.

```json
{
  "type": "hello",
  "protocol": 1,
  "token": "gss_…",
  "agent": "windows",
  "version": "2026.12.1",
  "will": {
    "topic": "homeassistant/sensor/gsa_bob/state",
    "payload": "{\"Game Title\": \"Offline\", …}",
    "retain": true
  }
}
```

The token can be sent as `Authorization: Bearer gss_…` on the upgrade request instead. The hello may be at most 160 KiB; a larger one is refused with `bad_request` before it's parsed. `will` is the same last will the client would give an MQTT broker, and its topic must be the device's sensor state, `homeassistant/sensor/gsa_<profile>/state` (0.6.4). The Server publishes it whenever the connection ends without a `bye`: a dropped network, a missed heartbeat, a revoke without **Also remove** (with it, the device's topics are cleared instead), a Server restart, the Server process dying (the broker then publishes it itself), or the owner pausing the device. To change the will, reconnect.

The Server answers:

```json
{"type": "welcome", "protocol": 1, "server": {"version": "0.5.0"},
 "device": {"id": "…", "label": "Bob's laptop", "profile": "bob"}, "heartbeat": 30, "max_message": 1048576,
 "limits": {"messages_per_second": 20, "message_burst": 500, "bytes_per_second": 524288, "byte_burst": 16777216}}
```

`limits` (from 0.5.0) are the sending limits under [Sending speed](#sending-speed). Ignore fields you don't know.

If the Server refuses the hello, it sends `{"type": "error", "code": "…", "message": "…"}` instead, then closes with one of the codes below. Show the message to the user. The codes are `unauthorized`, `pending_approval`, `paused`, `unsupported_protocol`, `bad_request`, `forbidden` (a will that isn't the device's sensor state, or that breaks one of the rules under Topics), and `broker_unavailable`.

**After every welcome**, publish your discovery configs and current state again, and subscribe again, as you would after an MQTT reconnect. The Server keeps nothing between connections.

### Messages from the client

| `type` | Fields | Reply |
|---|---|---|
| `publish` | `topic`, `payload` (string), `encoding` (`"utf-8"`, the default, or `"base64"` for binary such as Ubisoft icons), `retain` (default `false`), `qos` (0 or 1, default 1), optional `id` | `ack` with the `id`, once the broker has it (only when `id` is given) |
| `subscribe` | `topic` (no wildcards), optional `id` | `ack`; then `message`s for that topic |
| `unsubscribe` | `topic`, optional `id` | `ack` |
| `ping` | | `pong` |
| `bye` | | The Server closes the connection **without** publishing the will. Send it after publishing your own Offline state on a clean exit. |

`ack` looks like `{"type": "ack", "id": 7}`. A refused message gets `{"type": "error", "id": 7, "code": "forbidden", "message": "…"}`, and the connection stays open. Error codes:

- `forbidden`: the topic isn't the device's own, the payload is over the size limit for that topic, or the payload breaks one of the rules under Topics.
- `quota`: the device has stored too much on the broker (see Topics).
- `bad_request`, `too_many_subscriptions` (at most 16).

### Sending speed

The Server relays at most about 20 messages and 512 KiB a second from each device, after an allowance of 500 messages and 16 MiB. A device that sends faster isn't disconnected: the Server waits before reading its next message, so sends and `ack`s slow down. The allowances cover the Agent's bursts, such as a full set of Ubisoft icons after connecting.

Messages from one device are relayed in order, so a status change sent during a burst waits behind everything sent before it. To keep status changes prompt, send bulk messages such as Ubisoft icons only while nothing else is waiting to go, and pace them a little under `limits` from the welcome (the Agent uses 90% of the rates and 80% of the allowances), so the Server never has to slow the device down. Servers before 0.5.0 have the same limits but don't send them.

### Messages from the Server

```json
{"type": "message", "topic": "homeassistant/update/gsa_bob/install", "payload": "install", "encoding": "utf-8", "retain": false}
```

`retain` is true for a message the broker had stored, rather than one sent just now. Ignore retained commands: they're leftovers, not someone selecting a button. Servers before 0.1.2 don't send `retain` (or `server` in the welcome); treat a missing `retain` as false.

### Heartbeat

The Server sends a WebSocket ping every 30 seconds (`heartbeat` in the welcome) and drops a client that doesn't answer, which publishes its will. Standard WebSocket libraries answer pings on their own. This also keeps tunnels from closing the connection as idle (Cloudflare closes connections idle for about 100 seconds).

### Close codes

| Code | Meaning | What the client should do |
|---|---|---|
| 4001 | Unknown or revoked token | Stop. Tell the user to pair again. |
| 4003 | Waiting for approval | Retry every minute or so. |
| 4004 | Replaced by a newer connection from the same device | Don't reconnect from this one. |
| 4005 | Revoked | Stop. Tell the user to pair again. |
| 4006 | Protocol error (no or bad hello, unsupported protocol, or a will that isn't the device's sensor state) | Stop and log it. Retrying won't help. |
| 4007 | Paused by the Server's owner. The device keeps its token. | Retry every minute or so. It connects again once the owner resumes it. |
| 4010 | The Server can't reach the MQTT broker | Retry with backoff. |
| 1001 | The Server is shutting down | Retry with backoff. |
| anything else | Network trouble | Retry with backoff (for example 1 s doubling to 60 s). |

While disconnected, keep the latest state and send it after the next welcome. Retained publishes make it safe to send just the latest.

## One connection at a time

A device reports over **one** connection: its MQTT broker or the Server, never both at once. Both use the same topics (that's what lets a device switch without losing its sensor), so running both would cause:

- **False Offline states.** Each connection has its own last will. When one drops (say, a laptop leaves home and loses its broker connection), its Offline will overwrites the state the other connection just reported, even though the game is still running.
- **Stale states winning.** The two routes deliver at different speeds, so an older message can arrive after a newer one.
- **Commands acted on twice.** Both connections receive the update entity's install command.
- **Everything sent twice**, including the Ubisoft library and icons.

So clients should:

- **Offer a choice** between "MQTT broker" and "Gaming Status Server", not both. Keep the settings of the one not in use, so switching back is easy.
- **Switch cleanly.** Disconnect from the old connection first: a clean MQTT `DISCONNECT`, or `bye` to the Server, so its will isn't published. Then connect with the new one and send the discovery configs, current state, and subscriptions. The sensor keeps its last state through the gap.
- **Keep the same device name**, so the profile, and with it the Home Assistant sensor, player assignment, and history, carry over.
- **Warn when pairing** that no other computer may use the same device name. The Server knows only its own devices, so it can't refuse a name that another Agent uses over direct MQTT, and two Agents with one name overwrite each other's sensor.

**Don't fail over automatically between MQTT and the Server.** A connection that drops without warning has its will published later (up to 1.5 times the MQTT keepalive, about 90 seconds for the Agent), and that Offline lands after the state the client sent over the other connection. To have a fallback, use two addresses for the Server instead (below).

## Two addresses for one Server (optional)

A client may store two addresses for the same Server: an address at home, such as `http://192.168.1.24:8765`, and the public one from the invite link, such as `https://gaming.example.com`. That keeps reporting working when the home internet connection is down, and keeps traffic on the home network while at home. The Server needs no setup for this: it answers on both, and the same token works on both.

Because both addresses reach the same Server, switching between them can't produce a false Offline. A new connection from the same device replaces the old one without publishing its will (the old one closes with 4004).

Clients should:

- **Ask for the home address separately.** It's optional, and the invite link carries only the public address. Use only addresses the user entered.
- **Try the home address first**, with a short connect timeout (about 3 seconds), then the public one.
- **Move back to the home address once it answers again.** While on the public address, check the home address every few minutes. Switch only after it answers twice in a row, so an unreliable network doesn't flip back and forth. To switch, open the new connection and wait for its welcome. The old connection then closes with 4004; that's expected, not an error, so don't reconnect it.
- **Use the same retry backoff for both** when neither answers. If the Server itself is down, both fail.

The home address is usually plain HTTP, so the device's token crosses the home network unencrypted, as a plain MQTT password does today. Clients should say so next to the setting.

## Topics

A device may publish and subscribe only under its profile's topics, the ones Gaming Status Agent already uses:

```
homeassistant/sensor/gsa_<profile>/…
homeassistant/update/gsa_<profile>/…
gaming_status_agent/<profile>/…
```

`<profile>` is the device name, sanitized the way the Agent's `sanitize_topic_part` does it: lower case, characters other than `a-z`, `0-9`, and `_` replaced with `_`, leading and trailing `_` removed, and `user` if empty. The Server applies the same rule to `device.profile` when pairing. Use the same device name as before, and an Agent that switches from direct MQTT keeps its Home Assistant sensor.

The Server also checks discovery configs (`homeassistant/sensor/gsa_<profile>/config` and `homeassistant/update/gsa_<profile>/config`). They're the only two a device may publish: Home Assistant would read a topic such as `homeassistant/update/gsa_<profile>/x/config` as another entity, so any other `homeassistant/…/config` topic is refused, even empty (0.6.4).

- Each config may set only the topics the Agent uses, each to exactly the device's own (after `~` substitution, and in abbreviated forms too). Availability and other topic keys aren't allowed (0.6.4):

  | | Sensor config | Update config |
  |---|---|---|
  | `state_topic` | `homeassistant/sensor/gsa_<profile>/state` | `homeassistant/update/gsa_<profile>/state` |
  | `json_attributes_topic` | `homeassistant/sensor/gsa_<profile>/state` | not allowed |
  | `command_topic` | not allowed | `homeassistant/update/gsa_<profile>/install` |

- The only template allowed is the Agent's own, `value_template` set to `{{ value_json['Game Title'] }}`. Home Assistant renders templates, so no other `*_template` key is allowed (0.6.4).
- IDs must be exactly the device's own. A longer ID isn't allowed, so device `steam` can't claim `sensor.gsa_steam_deck`:

  | | Sensor config | Update config |
  |---|---|---|
  | `unique_id` | `gsa_<profile>` | `gsa_<profile>_update` |
  | `default_entity_id` | `sensor.gsa_<profile>` | `update.gsa_<profile>` |
  | `object_id` | `gsa_<profile>` | `gsa_<profile>` |
  | `device.identifiers` | `gsa_client_<profile>` | `gsa_client_<profile>` |

- No links or pictures: `entity_picture`, `release_url`, `device.configuration_url`, `device.via_device`, and their abbreviated forms aren't allowed, nor is `device.connections`.

State payloads are checked too:

- **Sensor state** (`homeassistant/sensor/gsa_<profile>/state`, and any other topic under `homeassistant/sensor/gsa_<profile>/` but its config): if it's a JSON object, it can't set a link or a picture: `entity_picture`, `configuration_url`, `release_url`, `via_device`, `via_device_id`, and their abbreviated forms are refused, whatever their case.
- **Update state** (`homeassistant/update/gsa_<profile>/state`): a JSON object with only `installed_version`, `latest_version`, `title`, `release_summary`, `release_url`, `in_progress`, and `update_percentage`. `release_url` must start with `https://github.com/adamjthompson/Gaming-Status-Agent/` or, from 0.8.0, `https://github.com/adamjthompson/Gaming-Status-Decky/` (where Gaming Status for Decky was released up to 0.4.0), and `title` and `release_summary` can't contain links. From 0.9.2, the web UI shows the first 100 characters of `release_summary` with an available update. The Windows Agent uses it to say that an install is waiting for a game to end.

Size limits per payload: 16 KiB for discovery configs, 64 KiB for other `homeassistant/…` topics, 256 KiB for Ubisoft icons, and 1 MiB for anything else under `gaming_status_agent/<profile>/`.

Retained messages stay on the broker, so each device may keep at most 20,000 retained topics and 256 MiB in all. A retained empty payload removes a topic and frees its space.

Topics may be at most 256 characters, and can't contain `+`, `#`, or NUL, in publishes and subscriptions alike.

An empty payload (removing an entity) is always allowed.

## The Server and Gaming Status

These topics are between the Server and the Gaming Status integration, through the broker they share. Devices can't use them. All are retained.

| Topic | From | Payload |
|---|---|---|
| `gaming_status/players` | Gaming Status | `{"players": ["Sam", …]}`: the player names, for the invite form. Published whenever Gaming Status starts or reloads. |
| `gaming_status_server/availability` | Server | `online`, or `offline` (also its MQTT will). |
| `gaming_status_server/state` | Server | `{"version": "…", "waiting": [{"id", "label", "profile", "takes_over"}], "app_slug": "…"}`: devices waiting for approval. `app_slug` (0.5.1, only under Home Assistant) is the app's Supervisor slug, for a link to its web UI. Published when it changes. |
| `gaming_status_server/approve` | Gaming Status | `{"ids": ["…"]}`: approve these devices, if they're still waiting (0.5.1). The Server clears the topic once it's handled. |
| `gaming_status_server/removed/<profile>` | Server | `{"sensor_unique_id": "gsa_<profile>", "sensor": "sensor.gsa_<profile>"}`: sent when a device is revoked with **Also remove** selected, just before the Server clears that device's topics (0.5.1). Gaming Status takes the sensor off any player that uses it, keeps the player's play history, and clears this topic. |
| `gaming_status_server/assign/<profile>` | Server | `{"sensor_unique_id": "gsa_<profile>", "sensor": "sensor.gsa_<profile>", "player": "Sam", "new_player": false}`: an approved device whose invite named a player. Gaming Status adds the sensor to the player once the sensor exists, then clears the topic with an empty retained message. It ignores a message whose `sensor_unique_id` doesn't match the topic's profile. |

The Server also publishes a discovery config, `homeassistant/sensor/gaming_status_server/waiting_for_approval/config`, for its **Devices waiting for approval** sensor.

To list Agents that report straight to the broker (0.7.0), the Server reads `homeassistant/sensor/+/config`, `homeassistant/sensor/+/state`, and `homeassistant/update/+/state`, and keeps only the `gsa_<profile>` ones. It takes the device name from the sensor config's `device.name`, the game and the following fields from the sensor state, and the installed and latest versions from the update state:

| Sensor state field | Value |
|---|---|
| `Agent` | The client, as in `hello`: `windows`, `linux`, `decky`, … |
| `Agent Version` | The client's version |
| `Agent Status` | `Running` in every state the client sends while connected, and `Stopped` in its last will and in the final state it sends before disconnecting on purpose. Clients should send it: the state is `Offline` both while idle and once stopped, so without it the Server shows the Agent as **Unknown**. |

Gaming Status Agent 2026.12.8 (Windows 1.7.3, Linux 1.4.3) and Gaming Status for Decky 0.3.3 send these fields, over MQTT and through the Server alike.

The web UI's Agent tools (0.8.0) use the Agent's own topics, for Agents in both of its lists, Server and MQTT Broker, alike:

| Topic | From | Payload |
|---|---|---|
| `homeassistant/update/gsa_<profile>/install` | Server | `install`, not retained: **Install update**, the same command as Home Assistant's Install button. The Server reads `homeassistant/update/+/config` to offer it only where the update entity has a `command_topic`. |
| `gaming_status_agent/<profile>/diagnostics/request` | Server | `{"id": "<16 hex digits>"}`, not retained: send the Run Diagnostics report. |
| `gaming_status_agent/<profile>/diagnostics` | Agent | `{"id": "…", "report": "…"}`, not retained, with the request's `id`. The report is at most 256 KiB. Instead of a report, `{"id": "…", "error": "turned_off"}` when the user turned remote diagnostics off, or `"busy"` while a report is being prepared or within 30 seconds of the last. The Server waits 30 seconds for an answer. |

Clients should subscribe to the request topic after every connect, ignore retained requests, and send the report on a thread of their own. Gaming Status Agent 2026.12.9 (Windows 1.7.4, Linux 1.4.4) and Gaming Status for Decky 0.3.4 do.

**Remove** clears an Agent on MQTT the way revoking with **Also remove** clears a paired device: `gaming_status_server/removed/<profile>` first, then empty retained messages on the sensor and update configs, their states, and every retained topic under `gaming_status_agent/<profile>/`, which the Server finds by subscribing to `gaming_status_agent/<profile>/#` for 2 seconds.

Sharing players with friends (0.6.0) adds these, also retained:

| Topic | From | Payload |
|---|---|---|
| `gaming_status_server/sharing` | Server | `{"players": ["Sam", …]}`: the players shared with at least one friend. Gaming Status publishes the sensors of these players only. |
| `gaming_status/share/<slug>/<object_id>` | Gaming Status | One sensor of a shared player: `{"player": "Sam", "object_id": "sensor.master", "state": "…", "attributes": {…}, "last_changed": "…", "last_updated": "…"}`. `<slug>` is the player's name in lower case with other characters replaced by `_`. `object_id` is the entity ID with the player's `gaming_status_<slug>_` prefix removed, such as `sensor.master` or `sensor.library_steam`. Attributes are filtered the way Gaming Status filters its public page: no credentials, account IDs, or parental controls. An empty payload means the sensor is gone. |
| `gaming_status_server/friends` | Server | `{"friends": [{"ref": "1a2b3c4d", "label": "Alex", "connected": true, "players": ["Sam"], "libraries": false}]}`: each friend, and the players of theirs being added to this Home Assistant. `ref` is a short ID that stays the same for as long as the two are friends. |
| `gaming_status_server/friends/<ref>/<slug>/<object_id>` | Server | One sensor of a friend's player, in the same form as `gaming_status/share/…`. An empty payload means it's gone. |
| `gaming_status/share_art/<sha256>` | Gaming Status | An image a shared sensor uses that has no public source, such as custom artwork or an avatar: the image file itself, at most 512 KiB, PNG, JPEG, GIF, or WebP. An empty payload means no shared sensor uses it anymore. |
| `gaming_status_server/friend_art/<ref>/<sha256>` | Server | Such an image from a friend's player, checked to match its hash. |

A shared sensor's message can include `art`: for each of its own artwork paths (`/local/gaming_status_cache/…` or `/local/gaming_status/…`, without `?v=`), either `{"source": "https://…"}`, the public address the image was downloaded from, or `{"hash": "<sha256>", "ext": "png"}`, for an image published at `gaming_status/share_art/<sha256>`. The receiving Gaming Status uses its own cached copy of the same game's artwork if it has one, downloads the source otherwise, and uses an image sent over the link last.

## Friends (0.6.0, protocol 2 since 0.6.4)

Two Servers can share their owners' Gaming Status players with each other. Only one of them needs a public address.

### Linking

1. The host's web UI creates a friend invite: a code like device invites, as a link `https://<host>/friend/XXXX-XXXX`. It works once and expires after the hours set under **Expiration** (24 by default).
2. The guest's Server sends `POST /api/v1/friend/pair` to the host with `{"code": "XXXX-XXXX", "version": "0.6.0"}`. The host answers `{"protocol": 2, "key": "gssf_…", "websocket": "/api/v1/friend"}` (`1` before 0.6.5, which nothing reads). The guest reads at most 16 KiB of the answer. Wrong codes are rate limited the same way as device pairing, with a limit of their own. The host stores only the key's hash, and the guest stores the key.
3. The guest opens the WebSocket at `/api/v1/friend` with the header `Authorization: Bearer gssf_…`, and sends `{"type": "hello", "protocol": 2, "version": "…"}`. The host answers `{"type": "welcome", "protocol": 2, "version": "…"}`. The guest reconnects by itself, with backoff, whenever the link drops.
   - The host checks the key before it accepts the connection. Without a valid key, the connection may only carry messages of up to 4 KiB, without compression, so it can't make the host hold or read megabytes. A protocol 1 hello, which carried the key in the hello, is answered with `unsupported_protocol`.
   - A friend that left (removed this side) can't connect again with its old key.
4. If the guest removes the host while their link is down, it sends `POST /api/v1/friend/leave` with `{"key": "gssf_…"}`, so the host finds out.

### Messages, both ways

| Type | Fields | Meaning |
|---|---|---|
| `offer` | `players` | The players I share with you. |
| `accept` | `players`, `libraries`, `have` | Which of your offered players I add, whether with their game libraries, and what I already hold: `have` maps `"<player slug>/<object_id>"` to that sensor's `digest`. |
| `sensor` | `player`, `object_id`, `data`, `digest` | One sensor, in full. `data` holds `state`, `attributes`, `last_changed`, and `last_updated`. `digest` is the SHA-256 of `state`, `attributes`, and `art`, as compact JSON with sorted keys. |
| `drop_sensor` | `player`, `object_id` | That sensor is gone. |
| `art` | `hash`, `data` | An image a sensor already sent names in its `art` map, base64. Sent after that sensor, once for each connection. |
| `bye` | `reason: "removed"` | I removed you as a friend. |

Each side sends `offer` and `accept` when the link opens and whenever its owner changes them. It then sends each granted sensor in full, followed by changes only. A sensor whose digest matches the friend's `have` isn't sent, so a reconnect sends only what changed meanwhile; a sensor in `have` that's no longer granted gets a `drop_sensor`. A copy that differs only in its timestamps isn't sent either. A sensor is granted when the owner shares that player with the friend, the friend accepted that player, and, for `object_id`s starting with `library`, the friend asked for libraries.

Each side enforces its own choices and doesn't rely on the other to filter anything. The receiving side also checks everything it gets:
- names and IDs must follow the patterns above;
- at most 200 sensors for each player, 1 MiB for each sensor, and 8 MiB for each message. Gaming Status keeps a shared sensor under 1,000,000 bytes by shortening its longest lists, so it stays well under Mosquitto 2.1's default limit of 2,000,000 bytes for one message, which disconnects the client that sends more;
- at most 128 MiB stored for each friend, sensors and images together, and at most 5,000 images. Past that, new sensors and images are refused, and sensors already held can still change if they don't grow past it;
- a friend sending faster than 50 messages a second, or 1 MiB a second, is slowed down, not cut off;
- addresses in attributes are kept only for game image services (Steam, Xbox, PlayStation, SteamGridDB, Epic Games, GOG, Ubisoft, Nintendo, and Discord's image servers) and for Gaming Status's own cached artwork paths (`/local/gaming_status_cache/…` and `/local/gaming_status/…`). Any other address is removed;
- unless the owner turned on **Share gamertags** for that friend, gamertags, display names, and Discord pictures are removed before sending;
- `art` maps keep only well-formed entries, with sources from the same game image services: up to 10,000 with a source (a game library names up to four images for each game), and up to 20 sent as bytes. An `art` message is accepted only for an image a received sensor names, and only if it's a PNG, JPEG, GIF, or WebP image of at most 512 KiB whose SHA-256 matches.

### Close codes

| Code | Meaning | The guest |
|---|---|---|
| 4001 | Unknown key: the host removed this friend. | Stops, and shows **Removed you**. |
| 4004 | Replaced by a newer connection from the same friend. | Reconnects. |
| 4005 | Removed by the other side. | Stops, and shows **Removed you**. |
| 4006 | No hello in time, or an unsupported protocol (the `error` message says which). | Reconnects, with backoff. |
| 4007 | Paused by the host. | Retries about once a minute. |
| 1001 | The host is shutting down. | Reconnects, with backoff. |
