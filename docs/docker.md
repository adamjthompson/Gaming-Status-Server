# Docker

For Home Assistant Container or Core, which have no app store.

Run the Server with Docker Compose: copy [docker-compose.example.yml](https://github.com/adamjthompson/Gaming-Status-Server/blob/main/docker-compose.example.yml) next to this repository's `gaming_status_server` folder, fill in your MQTT broker and public URL, and start it. To serve the public page, set `PUBLIC_PAGE` to `true` and `HOME_ASSISTANT_URL` to Home Assistant's address on your network, such as `http://192.168.1.10:8123`. The file includes an optional Cloudflare Tunnel service. Its version is pinned, so updating it is your choice: the file says how.

The web UI is at `http://localhost:8097` on the computer running it. It has no login of its own, so by default it only answers on that computer. To open it from another device, follow the comments in the file and set `ADMIN_PASSWORD`. After 10 wrong passwords in 15 minutes, an address has to wait. Until a password or `ADMIN_ALLOWED_CLIENTS` is set, the Server's log reminds you at startup that the web UI has no password.

## Health and permissions

The example file checks every minute that the Server answers, and `docker ps` shows the result as **healthy** or **unhealthy**. It also removes the system rights the Server doesn't need. If your file is from before these were added, copy the `cap_drop`, `cap_add`, `security_opt`, and `healthcheck` lines from the example.

## Backups

Back up the `data` folder. It holds the paired devices and friends in `server.db`. The copies of artwork in `shared_art` aren't needed: Gaming Status sends them again. To copy the folder while the Server is running, first run `docker compose -f docker-compose.example.yml exec gaming-status-server python -m gss.checkpoint`, which makes `server.db` complete by itself.
