# How It Works

- Devices at home keep connecting to your MQTT broker directly, as they do today. Nothing changes for them, and the web UI lists them too, under [MQTT Broker](agents/mqtt-broker.md).
- A remote device connects to the Server over HTTPS instead, through a tunnel such as Cloudflare Tunnel. The Server passes its reports to your MQTT broker on the same topics the Agent uses, so the Gaming Status integration sees the same sensor either way.
- You connect a device by sending it an **invite**: a link (or a short code) that works once. There's no broker address or password to share, and you can cut off any device on its own.
- If a device loses its connection, the Server marks it Offline, as the broker does for a directly connected Agent.
- If you turn on **Public page**, visitors open Gaming Status's public page at the Server's address. The page is still built by Gaming Status in Home Assistant; the Server passes each request to Home Assistant on your network.

See also [How It Fits Together](https://adamjthompson.github.io/Gaming-Status/getting-started/how-it-fits-together/), which shows all six Gaming Status projects.
