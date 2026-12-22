# Gaming Status Server

A Home Assistant app that lets [Gaming Status Agent](https://github.com/adamjthompson/Gaming-Status-Agent) and [Gaming Status for Decky](https://github.com/adamjthompson/Gaming-Status-Decky) report games from outside your home network, through a tunnel such as Cloudflare Tunnel, even behind CGNAT. Devices connect with a one-time invite link instead of MQTT broker details, and [Gaming Status](https://github.com/adamjthompson/Gaming-Status) sees the same sensors as for an Agent at home. It can also serve Gaming Status's public page, so Home Assistant itself doesn't have to be reachable from the internet. And it can share players with friends who also run Gaming Status Server, both ways: yours appear in their Home Assistant, and theirs in yours (needs Gaming Status 2026.12.11 or later).

Devices need Gaming Status Agent 2026.12.5 or later, or Gaming Status for Decky 0.3.0 or later.

See [the app's documentation](gaming_status_server/DOCS.md) for setup, options, and security notes.

## Install

In Home Assistant, go to **Settings → Apps → App store → ⋮ → Repositories** and add `https://github.com/adamjthompson/Gaming-Status-Server`. Then install **Gaming Status Server**.

Home Assistant Container or Core users can run it with Docker: see [docker-compose.example.yml](docker-compose.example.yml).

## For maintainers

- **Releasing:** change `version` in `gaming_status_server/config.yaml` and `__version__` in `gaming_status_server/server/gss/__init__.py` (a test checks that they match), add a `CHANGELOG.md` entry, and push to `main`. The **Build app images** workflow runs the tests, then publishes `ghcr.io/adamjthompson/gaming-status-server-amd64` and `-aarch64` with that version's tag. Home Assistant offers the update as soon as it sees the new version, so wait for the workflow to finish before updating. A push that doesn't change the version doesn't rebuild the image; run the workflow by hand with **force** to replace one.
- **GHCR packages must be public:** Home Assistant can't download a private image. After the first build, open **Your profile → Packages**, and for each package choose **Package settings → Change visibility → Public**.
- **Dependencies:** direct dependencies are in `gaming_status_server/server/requirements.in`. After changing it, run `scripts/update-requirements.sh` (needs [uv](https://docs.astral.sh/uv/)), which pins exact versions and hashes for Python 3.13 on Linux. The image installs with `--require-hashes`.
- **Tests:** `pip install -r gaming_status_server/server/requirements.txt pytest pytest-aiohttp`, then `python -m pytest` (Python 3.13).
- **Protocol:** [PROTOCOL.md](PROTOCOL.md) describes what clients send. [scripts/try_client.py](scripts/try_client.py) is a working client, handy for testing a tunnel without an Agent.

## Security

To report a security problem, see [SECURITY.md](SECURITY.md). Please don't open a public issue for it.

## License

MIT. See [LICENSE.md](LICENSE.md).
