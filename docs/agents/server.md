# Server

The web UI's **Agents** section has two lists, named for how each Agent reports to Home Assistant: **Server** and **MQTT Broker**.

![The Agents section, with the Server list at the top](../images/agents.png)

**Server** lists every device paired with this Server, with its status:

- **Online** or **Offline**: whether it's connected right now.
- **Waiting for approval**: paired, but waiting for you to select **Approve**. This happens when its invite had **Requires approval** selected, or when the device takes over an existing sensor (see below).
- **Using MQTT**: paired, but reporting straight to your MQTT broker for now. See [Switching between the Server and MQTT](#switching-between-the-server-and-mqtt).
- **Paused**: stopped for now with the **Pause** button. Its sensor shows Offline, and it keeps its pairing and its name. **Resume** lets it report again: it reconnects by itself within about a minute, with no new invite. The same button switches between **Pause** and **Resume**.
- **Revoked**: cut off for good. Revoking takes effect right away, and the device needs a new invite to reconnect. You can also choose to remove its sensor, its update entity, and its Ubisoft data from Home Assistant. With Gaming Status 2026.12.11 or later, the sensor is also taken off its player, and the player's play history is kept. Leave that off if the computer now reports over MQTT. Use it when a device is lost or its pairing can't be trusted; use **Pause** to stop a device for a while. A revoked device stays listed for 30 days, then is removed automatically. **Remove** clears it sooner.
- **Uses the name of an existing sensor**: shown with **Waiting for approval** when the device reports as a sensor Home Assistant already has, such as a computer that used to connect over MQTT. Approve it only if that's the computer you expect. After approval, selecting the ⓘ next to its status opens a line below the device saying it replaced that sensor.

**Pause** (or **Resume**), **Rename**, and **Revoke** are icon buttons: hover over one to see its name. **Approve** and **Remove** are text buttons.

**Sensor** is the device's sensor, such as `gsa_maya_laptop` for `sensor.gsa_maya_laptop`. Two devices can't use the same sensor.

![The Revoke confirmation, with a checkbox to remove the sensor too](../images/revoke.png)

## Switching between the Server and MQTT

An Agent reports either through the Server or straight to your MQTT broker, never both. You choose which in the Agent, on that computer. Either way, it keeps its device name, sensor, player, and play history.

**From the Server to MQTT:**

1. In the Agent's tray menu, open **Connection Settings**, select **Connect to my MQTT broker (at home)**, check the broker's address and login, and select **Save & Apply**. On a Steam Deck, switch off **Use a Gaming Status Server** under **Connection**, then select **Save Settings**.
2. In the Server's web UI, the computer is now listed under [**MQTT Broker**](mqtt-broker.md) as **Online**, with its **Diagnostics** and **Install update** buttons. Under **Server**, its status is **Using MQTT**. There's nothing to change here.

![An Agent that switched to MQTT: Using MQTT under Server, and Online under MQTT Broker](../images/using-mqtt.png)

The pairing is kept, so the computer stays in both lists, even while it's turned off. That lets it switch back.

**Back to the Server:** select **Connect through a Gaming Status Server (works anywhere)** in the same window, and then **Save & Apply**. On a Steam Deck, switch **Use a Gaming Status Server** back on and select **Save Settings**. It doesn't need a new invite, unless you've revoked it or selected **Forget Pairing** in the Agent.

**If it won't use the Server again,** you can select **Revoke** to take it off the **Server** list. Leave **Also remove … from Home Assistant** deselected, because the computer still uses that sensor. It then stays only under **MQTT Broker**, and needs a new invite to use the Server again.

An Agent that has never been paired needs an invite first: see **Move to Server** under [MQTT Broker](mqtt-broker.md).

!!! note "Server 1.0.0 and earlier"
    These versions show a computer that switched to MQTT as **Offline** under **Server**, with a note behind the ⓘ. They list it under **MQTT Broker** only after you revoke it, as described above.

## Invites

![Invite an Agent, with a name and a player filled in](../images/invite-form.png)

**Expiration (hours)** on an invite is how long it works if nobody uses it: 24 hours unless you change it, and at most 168 (a week). Friend invites have it too.

**Requires approval** on an invite makes the device wait after pairing until you approve it. It's off unless you select it, either next to the invite you just created or under **Open Invites**. It's saved right away, and you can change it until the invite is used, so select it before you send the invite. Use it when the link might reach someone else. A device that would take over an existing sensor waits for approval either way, unless the invite has its **Current device name**.

**Player** on an invite (optional) names the Gaming Status player the device belongs to. The list appears once Gaming Status 2026.12.11 or later shares this broker. Choose a player, or **New player…** and a name. Once you've approved the device and its sensor appears in Home Assistant, Gaming Status adds the sensor to that player's **Gaming Status Agent Sensors**, or creates the new player with it. If the sensor already belongs to someone else, or the player was removed in the meantime, nothing changes, and **Settings → Repairs** says why.

**Current device name** on an invite (optional) fixes the name the device must report as, and a note under the form says so while it's filled in. Use it when you know the name, especially to move an existing device over: the device can then take over its sensor without waiting for approval (unless you also select **Requires approval** once the invite is created), and the invite can't be used for any other sensor. To move a device that's already connected at home over to the Server, keep its device name in the Agent the same: its sensor, player assignment, and history carry over.

![A new invite, with its code, link, QR code, and Requires approval checkbox](../images/invite-created.png)

### Showing an Invite Again

An invite that hasn't been used yet is listed under **Open Invites**. Select **Show** to see its code, link, and QR code again.

After the Server restarts, the button is **New Code** instead, because codes are kept only in memory. It gives the invite a new code, link, and QR code, and keeps its other settings and its expiration. The old code and link stop working, so send the new one. Friend invites work the same way.

![Open Invites, with an invite that can be shown again](../images/open-invites.png)

## Approval Alerts

The Server adds a **Devices waiting for approval** sensor to Home Assistant, under a **Gaming Status Server** device. Its state is how many devices are waiting, and its `devices` attribute lists their names, so you can use it in automations, for example to send a notification to your phone. Gaming Status 2026.12.11 or later also lists waiting devices in **Settings → Repairs** until you've approved or revoked them. From Gaming Status 2026.12.11, the issue links to this app's web UI, and selecting **Submit** in it approves all the devices it lists.
