# Security policy

## Reporting a problem

Please report security problems privately, through GitHub: open the
[Security tab](https://github.com/adamjthompson/Gaming-Status-Server/security)
and select **Report a vulnerability**. Don't open a public issue, pull request,
or discussion for it.

Include what you found, how to reproduce it, and which version you used.
Reports are handled on a best-effort basis. Once a fix is released, the
advisory is published, with credit to you unless you'd rather not.

## Supported versions

Only the latest release gets fixes. Update before reporting, if you can.

## What's in scope

- The public port (8765): pairing, invite codes, the device WebSocket, and the
  rules on which topics and payloads a device may send.
- The public page pass-through: which Home Assistant addresses and query
  parameters it passes on, its copies of responses, and its request limits.
  What the page itself shows is decided by the Gaming Status integration;
  report that to [Gaming Status](https://github.com/adamjthompson/Gaming-Status/security),
  or here if unsure.
- Friend links: friend invite codes and keys, the invite page
  (`/friend/<code>`), `/api/v1/friend/pair`, `/api/v1/friend/leave`, the
  `/api/v1/friend` WebSocket, and the checks on what a friend's Server may
  send.
- The web UI (port 8097), including its login under Docker Compose.
- How invite codes, device keys, and friend keys are made and stored.
- The app image and the Docker Compose example.

Not in scope: problems in Home Assistant, your MQTT broker, Cloudflare, or
Tailscale themselves, and setups that go against the documentation, such as
putting the web UI on the internet.
