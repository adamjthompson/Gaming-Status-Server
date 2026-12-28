# Setup

## Requirements

- Home Assistant with an MQTT broker app (such as Mosquitto) and the [Gaming Status](https://adamjthompson.github.io/Gaming-Status/) integration.
- Gaming Status 2026.12.11 or later for choosing a **Player** on invites, approving devices from **Settings → Repairs**, and sharing players with friends.
- A way for remote devices to reach the Server. A **Cloudflare Tunnel** is recommended: it's free, needs no open ports, and works behind CGNAT. It needs a domain name managed by Cloudflare. [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) works too.

## Set Up

1. **Install the app** and start it. In Home Assistant, go to **Settings → Apps → App store → ⋮ → Repositories** and add `https://github.com/adamjthompson/Gaming-Status-Server`. Then install **Gaming Status Server**.
2. **Create a tunnel to port 8765.** With the Cloudflared app for Home Assistant, add a public hostname such as `gaming.example.com` with the service `http://homeassistant:8765`. If that doesn't connect, use your Home Assistant machine's IP address in place of `homeassistant`. Point the tunnel at port **8765 only**, never at the app's web UI.
3. **Set the Public URL** option to the tunnel's address, such as `https://gaming.example.com`, and restart the app.
4. **Invite a device.** Open the app's web UI (**Gaming Status Server** in the sidebar). Under **Agents → Invite an Agent**, enter a name for the device. Change the **Expiration (hours)** if you need to, then select **Create invite**. If the device should wait for your approval, select **Requires approval** next to the new invite before you send it. Send the person the invite link. They paste it into the Agent's **Connection Settings**, under **Pair with Invite...** (see [Connecting from Anywhere](https://adamjthompson.github.io/Gaming-Status-Agent/using/connecting-from-anywhere/)). On a Steam Deck, it's easier to type the server address and the 8-character code.
    ![Invite an Agent, with a name and a player filled in](images/invite-form.png)

    ![A new invite, with its code, link, and QR code](images/invite-created.png)

5. **Assign the sensor.** When the device first connects, its sensor (`sensor.gsa_<device name>`) appears in Home Assistant. Select it for the right player in Gaming Status, just as for an Agent at home.

Each invite works once, and only until it expires (after 24 hours unless you change it). Invites that haven't been used yet are listed under **Open Invites** in the same section. There, you can select **Show** to see an invite's code, link, and QR code again, cancel it, or, for an Agent, change **Requires approval**. After the Server restarts, **Show** becomes **New Code**, which replaces the invite's code and link, because codes are never saved.
