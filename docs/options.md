# Options

| Option | What it does |
|---|---|
| **Public URL** | The address remote devices use, such as `https://gaming.example.com`. Invite links and QR codes are built from it, and friends' Servers connect to it. Without it, device invites show only a code, and you can't create friend invites. |
| **Visitor address header** | How the Server finds each visitor's real address behind your tunnel, for its limits on each visitor: wrong invite codes, unfinished connections, and public page requests. `cloudflare` (the default) for a Cloudflare Tunnel; `x_forwarded_for` for Tailscale Funnel or a reverse proxy such as nginx, Caddy, or Traefik; `none` if nothing is in front of the Server. With the wrong setting, every visitor can look like the same address, or a visitor can pretend to be many. |
| **Public page** | Serve Gaming Status's public page at the Server's public URL. Off by default. See [Public page](public-page.md). |
| **Home Assistant URL** | Where the Server fetches the public page from. Leave blank for Home Assistant on this machine (`http://homeassistant:8123`). Set it only if Home Assistant uses HTTPS itself (`https://homeassistant:8123`) or a different port. |
| **Log level** | How much the app writes to its log. |
