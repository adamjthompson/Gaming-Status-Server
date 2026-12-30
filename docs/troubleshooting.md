# Troubleshooting

| Problem | What to check |
|---|---|
| "That invite code isn't valid" | Codes work once and expire, and **New Code** replaces the one before it. Under **Open Invites**, select **Show** to check the current code, or create a new invite. |
| "Too many wrong codes" | Wait 15 minutes, then try again with the right code. |
| "…already reports as…" | Another device uses that name. Revoke it in the web UI, or give the new device a different name in the Agent. |
| A device can't connect | Open `https://<your public URL>/healthz` from outside your network (on a phone with Wi-Fi off). It should show `{"ok": true}`. If it doesn't, check the tunnel. |
| A device shows **Using MQTT**, or is Offline after switching to MQTT | It reports straight to your MQTT broker, so look for it under **MQTT Broker**. See [Switching between the Server and MQTT](agents/server.md#switching-between-the-server-and-mqtt). If it isn't there, check the broker's address and login in the Agent. |
| A device keeps disconnecting | The app's log says why. "Can't reach the MQTT broker" means the broker app isn't running. |
| The public page says "The page isn't available right now." | The Server couldn't reach Home Assistant. The web UI's warning and the app's log say why. Check that Home Assistant is running, and the **Home Assistant URL** option if you set one. |
| The public page says "Not found" | Gaming Status's page is off, no player has **Show on public page** on, or the private link key is missing or wrong. Copy the link from Gaming Status's public page settings and change only its address. |
| The public page says "The page is busy. Try again in a minute." | Many visitors at once, or one visitor making many requests the Server can't answer from its copies. Wait a minute, then reload the page. |
| "Set the Server's public URL first: your friend's Server connects to it." | Set the **Public URL** option in the app's configuration, and restart the app. Then create the friend invite again. |
| The app's log says "Your friend's Gaming Status Server is a different version. Update both." | Update both Servers to the latest version. |
| No sensor in Home Assistant | The device must connect once after pairing. Check that it shows **Online** in the web UI. |
