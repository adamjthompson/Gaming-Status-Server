# MQTT Broker

In the web UI, below [**Server**](server.md), **MQTT Broker** lists the Agents that report straight to your MQTT broker instead of through the Server, usually computers at home. You don't need to set anything up: the Server reads their sensors from the broker it already uses, so it finds every Agent that reports to that broker, whether or not it belongs to a player. An Agent that reports to a different broker isn't listed. The list appears only when there's an Agent to show.

- **Online**: the Agent is running.
- **Offline**: the Agent has quit, or lost its connection to the broker.
- **Unknown**: the Agent is too old to say whether it's running. It needs Gaming Status Agent 2026.12.8 or later (Windows 1.7.3, Linux 1.4.3) or its Steam Deck plugin 0.3.3 or later, which add an `Agent Status` attribute to the sensor. A game it's playing still shows behind the ⓘ.

**Last seen** is **Now** while the Agent is online, and otherwise when the Server last saw it change. The broker doesn't keep that time, so it shows **—** for an Agent that hasn't changed since the Server started. Select the ⓘ next to the status to open a line below the Agent with more about it: what it's playing (or **Not playing**), an available update, and the computer's name.

**Move to Server** fills in **Invite an Agent** with the Agent's name and its **Current device name**, so it keeps its sensor, player, and play history, and takes over the sensor without needing your approval. Select **Create invite** and send the link to that computer. Once it's paired and approved, it's listed under **Server** instead.

**Remove** (the trash icon) appears for an Agent that isn't online. Use it for a sensor that's no longer used, such as one from a computer you've replaced. Gaming Status 2026.12.11 or later takes the sensor off its player and keeps the player's play history. Then the Server removes the sensor, its update entity, and its Ubisoft data from your broker, and so from Home Assistant. If that Agent runs again, its sensor comes back. To stop it reporting for good, uninstall it on that computer.

A computer that's paired with the Server but now reports over MQTT is listed here too, and shows **Using MQTT** under **Server**. The ⓘ next to its status says it's still paired. It has no **Move to Server** or **Remove** button: it can go back to the Server without a new invite, and to remove it you'd revoke it under **Server** first. See [Switching between the Server and MQTT](server.md#switching-between-the-server-and-mqtt). This needs an Agent new enough to show **Online** here.

![The MQTT Broker list, with one Agent's details open](../images/mqtt-agents.png)
