![Gaming Status Server Logo](assets/logo.png)

# Gaming Status Server

Gaming Status Server lets [Gaming Status Agent](https://adamjthompson.github.io/Gaming-Status-Agent/), including its [Steam Deck plugin](https://adamjthompson.github.io/Gaming-Status-Agent/steam-deck/), report games from outside your home network: a laptop on the road, a Steam Deck at a friend's house, or a friend's PC in another city. It works even when your internet provider gives you no public address (CGNAT). It can also serve Gaming Status's [public page](public-page.md), so Home Assistant itself never has to be reachable from the internet.

Devices need Gaming Status Agent 2026.12.5 or later (Windows 1.7.0, Linux 1.4.0) or its Steam Deck plugin 0.3.0 or later.

It can also [share players with friends](friends.md) who run Gaming Status Server, both ways.

![The Agents section of the web UI, listing Agents that report through the Server and through the MQTT broker](images/agents.png)

## Start Here

1. See [how it works](how-it-works.md).
2. Follow the [setup steps](setup.md). Home Assistant Container or Core users can [run it with Docker](docker.md).
3. Read the [security notes](security.md) before you share anything.

The screenshots on this site use made-up names and addresses.
