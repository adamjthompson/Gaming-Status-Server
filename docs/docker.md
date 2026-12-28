# Docker

For Home Assistant Container or Core, which have no app store.

Run the Server with Docker Compose: copy [docker-compose.example.yml](https://github.com/adamjthompson/Gaming-Status-Server/blob/main/docker-compose.example.yml) next to this repository's `gaming_status_server` folder, fill in your MQTT broker and public URL, and start it. To serve the public page, set `PUBLIC_PAGE` to `true` and `HOME_ASSISTANT_URL` to Home Assistant's address on your network, such as `http://192.168.1.10:8123`. The file includes an optional Cloudflare Tunnel service. Its version is pinned, so updating it is your choice: the file says how.

The web UI is at `http://localhost:8097` on the computer running it. It has no login of its own, so by default it only answers on that computer. To open it from another device, follow the comments in the file and set `ADMIN_PASSWORD`. Until a password or `ADMIN_ALLOWED_CLIENTS` is set, the Server's log reminds you at startup that the web UI has no password.
