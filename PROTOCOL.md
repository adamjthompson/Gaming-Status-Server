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

**Errors:** every error is JSON, `{"error": "<code>", "message": "<text to show the user>"}`.

| Status | `error` | Meaning |
|---|---|---|
| 400 | `invalid_code` | Wrong, used, or expired code. These are deliberately indistinguishable. |
| 409 | `profile_in_use` | Another active device reports as this profile. |
| 429 | `too_many_attempts` | Too many wrong codes. Wait for `Retry-After` seconds. |
| 415 / 400 | `bad_request` | Not a JSON object. |

## The WebSocket

Connect to `wss://<server>/api/v1/agent` (`ws://` for `http://` servers). All messages are JSON text frames.

### Hello and welcome

The first message must be `hello`, within 10 seconds:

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

The token can be sent as `Authorization: Bearer gss_…` on the upgrade request instead. `will` is the same last will the client would give an MQTT broker. The Server publishes it whenever the connection ends without a `bye`: a dropped network, a missed heartbeat, a revoke, a Server restart, or the Server process dying (the broker then publishes it itself). To change the will, reconnect.

The Server answers:

```json
{"type": "welcome", "protocol": 1, "device": {"id": "…", "label": "Bob's laptop", "profile": "bob"},
 "heartbeat": 30, "max_message": 1048576}
```

**After every welcome**, publish your discovery configs and current state again, and subscribe again, as you would after an MQTT reconnect. The Server keeps nothing between connections.

### Messages from the client

| `type` | Fields | Reply |
|---|---|---|
| `publish` | `topic`, `payload` (string), `encoding` (`"utf-8"`, the default, or `"base64"` for binary such as Ubisoft icons), `retain` (default `false`), `qos` (0 or 1, default 1), optional `id` | `ack` with the `id`, once the broker has it (only when `id` is given) |
| `subscribe` | `topic` (no wildcards), optional `id` | `ack`; then `message`s for that topic |
| `unsubscribe` | `topic`, optional `id` | `ack` |
| `ping` | | `pong` |
| `bye` | | The Server closes the connection **without** publishing the will. Send it after publishing your own Offline state on a clean exit. |

`ack` looks like `{"type": "ack", "id": 7}`. A refused message gets `{"type": "error", "id": 7, "code": "forbidden", "message": "…"}`, and the connection stays open. Error codes: `forbidden`, `bad_request`, `too_many_subscriptions` (at most 16).

### Messages from the Server

```json
{"type": "message", "topic": "homeassistant/update/gsa_bob/install", "payload": "install", "encoding": "utf-8"}
```

### Heartbeat

The Server sends a WebSocket ping every 30 seconds (`heartbeat` in the welcome) and drops a client that doesn't answer, which publishes its will. Standard WebSocket libraries answer pings on their own. This also keeps tunnels from closing the connection as idle (Cloudflare closes connections idle for about 100 seconds).

### Close codes

| Code | Meaning | What the client should do |
|---|---|---|
| 4001 | Unknown or revoked token | Stop. Tell the user to pair again. |
| 4003 | Waiting for approval | Retry every minute or so. |
| 4004 | Replaced by a newer connection from the same device | Don't reconnect from this one. |
| 4005 | Revoked | Stop. Tell the user to pair again. |
| 4006 | Protocol error (no or bad hello, unsupported protocol, will outside the namespace) | Stop and log it. Retrying won't help. |
| 4010 | The Server can't reach the MQTT broker | Retry with backoff. |
| 1001 | The Server is shutting down | Retry with backoff. |
| anything else | Network trouble | Retry with backoff (for example 1 s doubling to 60 s). |

While disconnected, keep the latest state and send it after the next welcome. Retained publishes make it safe to send just the latest.

## Topics

A device may publish and subscribe only under its profile's topics, the ones Gaming Status Agent already uses:

```
homeassistant/sensor/gsa_<profile>/…
homeassistant/update/gsa_<profile>/…
gaming_status_agent/<profile>/…
```

`<profile>` is the device name, sanitized the way the Agent's `sanitize_topic_part` does it: lower case, characters other than `a-z`, `0-9` and `_` replaced with `_`, leading and trailing `_` removed, and `user` if empty. The Server applies the same rule to `device.profile` when pairing. Use the same device name as before, and an Agent that switches from direct MQTT keeps its Home Assistant sensor.

The Server also checks discovery configs (`homeassistant/sensor/gsa_<profile>/config` and `homeassistant/update/gsa_<profile>/config`):

- Every topic in them (`state_topic`, `command_topic`, `json_attributes_topic`, availability topics, abbreviated forms, and `~` substitutions) must be inside the device's topics.
- `unique_id`, `default_entity_id`, and `object_id` must be `gsa_<profile>` or start with `gsa_<profile>_`.
- `device.identifiers` must be `gsa_client_<profile>` (or start with `gsa_client_<profile>_`), and `device.connections` isn't allowed.

An empty payload (removing an entity) is always allowed.
