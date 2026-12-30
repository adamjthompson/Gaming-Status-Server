![Gaming Status Server Logo](docs/assets/logo.png)

# Gaming Status Server

A Home Assistant app that lets [Gaming Status Agent](https://github.com/adamjthompson/Gaming-Status-Agent), including its [Steam Deck plugin](https://adamjthompson.github.io/Gaming-Status-Agent/steam-deck/), report games from outside your home network, through a tunnel such as Cloudflare Tunnel, even behind CGNAT. Devices connect with a one-time invite link instead of MQTT broker details, and [Gaming Status](https://github.com/adamjthompson/Gaming-Status) sees the same sensors as for an Agent at home. It can also serve Gaming Status's public page, so Home Assistant itself doesn't have to be reachable from the internet. And it can share players with friends who also run Gaming Status Server, both ways: yours appear in their Home Assistant, and theirs in yours (needs Gaming Status 2026.12.11 or later).

Devices need Gaming Status Agent 2026.12.5 or later, or its Steam Deck plugin 0.3.0 or later.

![The Agents section of the web UI, listing Agents that report through the Server and through the MQTT broker](docs/images/agents.png)

![A friend's card, with what you send and what you receive](docs/images/friends.png)

## Documentation

Setup, options, Agents, the public page, friends, security, and troubleshooting are covered at **[adamjthompson.github.io/Gaming-Status-Server](https://adamjthompson.github.io/Gaming-Status-Server/)**.

## Install

In Home Assistant, go to **Settings → Apps → App store → ⋮ → Repositories** and add `https://github.com/adamjthompson/Gaming-Status-Server`. Then install **Gaming Status Server**.

Home Assistant Container or Core users can run it with Docker: see [docker-compose.example.yml](docker-compose.example.yml).

Then follow the [setup steps](https://adamjthompson.github.io/Gaming-Status-Server/setup/), and read the [security notes](https://adamjthompson.github.io/Gaming-Status-Server/security/).

For releasing, tests, and the protocol, see [For Maintainers](https://adamjthompson.github.io/Gaming-Status-Server/development/maintainers/).

## Security

To report a security problem, see [SECURITY.md](SECURITY.md). Please don't open a public issue for it.

## License

MIT. See [LICENSE.md](LICENSE.md).
