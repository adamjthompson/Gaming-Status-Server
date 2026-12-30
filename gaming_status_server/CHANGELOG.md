# Changelog

## 1.0.1

Computers that switch from the Server back to your MQTT broker now show up where you'd expect. There's nothing to change in your settings, and Agents and friends' Servers don't need an update.

- **A paired computer that switches to MQTT is listed under MQTT Broker** automatically, with its real status and its **Diagnostics** and **Install update** buttons. It stays there while it's turned off. Before, it looked Offline, and was listed there only after you revoked it.
- **Using MQTT** is its new status under **Server**, instead of **Offline**. It's still paired, so it can switch back without a new invite. See [Switching between the Server and MQTT](https://adamjthompson.github.io/Gaming-Status-Server/agents/server/#switching-between-the-server-and-mqtt).
- **Revoking a computer that uses MQTT keeps its sensor** unless you choose to remove it. Before, removing the sensor could already be selected.
- **Needs a recent Agent:** Windows 1.7.3, Linux 1.4.3, or the Steam Deck plugin 0.3.3, or later. Older ones still show Offline under **Server**.
- **The Steam Deck plugin is now part of Gaming Status Agent,** so the web UI and messages no longer call it Gaming Status for Decky.

## 1.0.0

Gaming Status Server is now 1.0. Updating works the same as before, and nothing you've set up stops working.

Open invites can be shown again, plus security, reliability, and performance fixes from a review of the Server. There's nothing to change in your settings, and Agents and friends' Servers don't need an update.

- **See an open invite's code and link again.** Select **Show** next to an invite under **Open Invites** to see its code, link, and QR code, for Agents and friends. Codes are still never saved to disk, so after the Server restarts the button is **New Code**, which replaces the invite's code and link and keeps its other settings.
- **One damaged message can't interrupt the link to Home Assistant.** The Server now skips a message it can't read. Before, certain malformed messages made it disconnect and reconnect.
- **The public page stays available when someone tries made-up links.** Requests with a wrong key can use only part of the page's request limit, so visitors with the right link still get in. "Not found" answers are kept for 10 seconds.
- **The public page is lighter on your Home Assistant computer.** Images aren't compressed a second time, the cards' script is compressed once instead of for every visitor, and a large game library no longer pushes the script out of the Server's copies.
- **Friends' images are checked more strictly.** Addresses written in unusual ways, such as with hidden characters, can no longer get past the list of allowed image services.
- **Unused images from friends are cleared** from your MQTT broker the next time that friend connects. The first connection after this update receives your friends' sensors again, so the Server learns which images they use.
- **Other people's wrong invite codes can't lock you out.** When there are too many wrong codes overall, an address that hasn't entered one can still try.
- **Update notes from an Agent can't contain links** in any form, including `www.` addresses.
- **Backups are smaller and safer.** The Server prepares its database just before Home Assistant copies it, without stopping, and leaves out artwork copies that Gaming Status sends again anyway.
- **Watchdog:** turn on **Watchdog** on the app's **Info** tab to have Home Assistant restart the Server if it stops answering.
- **The Server stops faster** when several devices are connected.
- **Docker Compose:** wrong web UI passwords are now limited to 10 in 15 minutes. The example file adds a health check and removes system rights the Server doesn't need. To get those, copy the new `cap_drop`, `cap_add`, `security_opt`, and `healthcheck` lines into your file.

## 0.9.2

- **See when an update is waiting for a game to end.** If you select **Install update** while a game is running on that computer, the ⓘ next to its status now says "The update installs when the current game ends." This needs Gaming Status Agent 2026.12.10 or later (Windows 1.7.5).
- **The ⓘ opens when you select Install update,** so you can see whether the update is waiting or installing.

## 0.9.1

- **Choose approval after creating an invite.** **Requires approval** moved from the **Invite an Agent** form to the new invite, next to its code and link. It's saved as soon as you select it. It's still off by default, so select it before you send the invite.
- **Change it later.** **Open Invites** has the same checkbox for each Agent invite, until the invite is used.
- **The invite forms fit on one line.** Labels are now above the fields, and they stay visible while you type.

## 0.9.0

- **Choose approval for each invite.** **Invite an Agent** has a **Requires approval** checkbox, off by default. When it's selected, the Agent waits for your approval after pairing. An Agent that would take over an existing sensor still always needs approval, unless the invite has its current device name.
- **Choose when each invite expires.** Agent and friend invites have an **Expiration (hours)** field: 24 by default, and at most 168.
- **The Invite lifetime and Approve new devices options are gone,** along with the `INVITE_HOURS` and `APPROVE_NEW_DEVICES` variables for Docker Compose. If you had **Approve new devices** on, select **Requires approval** on new invites instead.
- **Agent invites still open when you update require approval,** because they were created without the choice. They keep their expiration.

## 0.8.0

- **Clearer names for the lists.** **Devices** is now **Agents**, with two lists named for how each Agent reports: **Server** (paired with this Server) and **MQTT Broker** (reporting straight to your broker, called Agents on MQTT in 0.7.0). **Invite a device** is now **Invite an Agent**. Under **Friends**, **Add a Friend** offers **Invite a Friend** and **Accept an Invite** (were **Invite someone** and **Use an invite you received**), and both sections' invite lists are now **Open Invites**.
- **Details behind the ⓘ.** What an Agent in the MQTT Broker list is playing moved from under its status to behind the ⓘ, with its update and computer name, so each row takes one line.
- **Install Agent updates from the web UI.** When an Agent has an update, including a Steam Deck, the ⓘ next to its status turns amber and pulses until you open it, in both lists. For a Windows Agent that can update itself, **Install update** installs it, as the Install button in Home Assistant's **Settings → Updates** does.
- **See an Agent's diagnostics.** **Diagnostics** asks an online Agent for its Run Diagnostics report and shows it, ready to copy. It isn't saved. Needs Gaming Status Agent 2026.12.9 (Windows 1.7.4, Linux 1.4.4) or Gaming Status for Decky 0.3.4. Each computer can turn it off.
- **Remove unused Agents.** An Agent in the MQTT Broker list that isn't online has a **Remove** button. Gaming Status takes its sensor off its player and keeps the play history. Then the Server removes the sensor, its update entity, and its Ubisoft data.
- **The Steam Deck's update entity works through the Server.** Gaming Status for Decky 0.3.4 links its update entity to its own releases, which the Server now accepts.

## 0.7.0

- **See your Agents on MQTT.** The web UI now also lists the Agents that report straight to your MQTT broker, usually computers at home, under **Devices → Agents on MQTT**. Each shows whether it's online, what it's playing, its Agent version, and whether an update is available. There's nothing to set up: the Server reads them from the broker it already uses.
- **Online or Offline needs a newer Agent.** Gaming Status Agent 2026.12.8 (Windows 1.7.3, Linux 1.4.3) and Gaming Status for Decky 0.3.3 say whether they're running. Older ones show as **Unknown**, with the game they're playing if there is one.
- **Move to Server.** Each Agent on MQTT has a **Move to Server** button that fills in an invite for it, so it keeps its sensor and doesn't need your approval.
- **A paired device reporting over MQTT instead** gets a note behind the ⓘ next to its status.

## 0.6.5

Performance and clean-up changes from the same review. Nothing changes in how the Server looks or what it shares.

- **Stays responsive on slower storage.** The database no longer waits for the disk after every stored message, and each device's storage totals are kept in memory instead of being added up for every message. Large updates, such as a full set of Ubisoft icons, no longer hold up other devices on an SD card.
- **Uses less memory with friends.** Images you share with friends are kept on disk instead of in memory, so they no longer need up to 1 GiB. Each shared sensor is prepared once for all your friends instead of once for each friend, and Gaming Status can share at most 5,000 sensors through the Server.
- **Stops quickly.** Friend connections close at the same time when the Server stops, so it stops within a few seconds even when a friend's Server doesn't answer.
- **Keeps less in the database and logs.**
  - Invites used or expired more than 30 days ago are removed.
  - With debug logging on, the access log no longer shows invite codes or the public page's key.
  - Messages from a friend's Server are shortened and kept to one line in the log and the web UI.
  - A friend's answer to an invite link is limited to 16 KiB.
- **Without the Home Assistant app store:** the log warns at startup when the web UI has no password.
- **Docs:** the Security section explains that anything that can log in to your MQTT broker is trusted.

## 0.6.4

Security fixes from a review of the Server. Update both Servers of a friend link: friends need 0.6.4 or later on both sides.

- **A device can only create its own two entities.** A paired device could publish a discovery config under a longer topic, such as `homeassistant/update/gsa_<name>/x/config`. Home Assistant read that as another entity, and the Server didn't check it. Such topics are now refused. The sensor's and update entity's configs may only use exactly the topics and template Gaming Status Agent uses.
- **Someone who isn't your friend can't use up the Server's memory.** A friend's Server now sends its key before the connection opens, and connections without a valid key may only send a few KB. Before, anyone could send a large compressed first message that the Server read before checking the key. A device's first message is limited to 160 KiB for the same reason. Because of this change, a friend's Server on 0.6.3 or earlier can't connect until it's updated.
- **Removing a friend always removes their players.** If the Server restarted, or the broker was down, right after you removed a friend, their players could stay in Home Assistant. What's left to remove is now saved, and removed once the broker is back.
- **Pairing can't be blocked as easily.** Device codes, friend codes, and friend leave requests each have their own limit on wrong attempts, and pairing has its own connection slots, separate from devices and friends reconnecting. A home's IPv6 addresses count as one address. A request body that takes more than 10 seconds to arrive is refused.
- **A device's last will can only mark its own sensor Offline.** Before, it could name another of its topics, which wasn't counted toward its storage limit or cleared when it was revoked.
- **Revoking or pausing always disconnects.** A device or friend that reconnected at that moment could stay connected.
- **One visitor can't take the public page down.** Requests Home Assistant has to answer are limited for each visitor and for all visitors together, below Home Assistant's own limit.
- **Friends' messages stay quick to check.** Each friend can store at most 5,000 images, and checking a message against a friend's limits no longer reads everything they've stored.
- **A friend's Server can't connect again after it removed you.**
- **Discord pictures are removed more thoroughly** when you don't share gamertags with a friend, including server avatars, which also carry the Discord account's ID.

## 0.6.3

- **Clearer device invites.** The invite fields' hints are shorter, so they fit: **Example: Sam's Laptop** and **Current device name (optional)**. While a device name is filled in, a note says that only a device already using that name can use the invite, and to leave it blank for a new device.
- **The Sensor column** replaces **Reports as**, and shows the sensor's name, such as `gsa_voidbox`.
- **A device's ⓘ notes open in a row below it,** so the columns no longer move when you select the ⓘ.

## 0.6.2

- **Friends can't knock the Server off the MQTT broker.** Mosquitto 2.1 disconnects a client that sends a message over 2,000,000 bytes, which also drops everything else that client was sending. The Server accepted shared sensors of up to 4 MiB and images of up to 2 MiB, from Gaming Status and from friends. It now stores at most 1 MiB for each sensor and 512 KiB for each image, with at most 20 images sent as files for each sensor. Gaming Status 2026.12.11 shortens larger sensors to fit. A friend's sensor that's still too large is logged and not stored.
- A friend's sensor with accented letters or other non-English characters no longer grows when the Server stores it, so one that fit in Gaming Status also fits here.

## 0.6.1

- **Clearer web UI.** It now has two sections, **Devices** and **Friends**, each with its own invite form and its own **Open invites** list.
- **Friend cards show each direction separately.** Each friend's card has a **↑ Sending to** line and a **↓ Receiving from** line, each with its own **Choose…** button, so choosing what you send and what you receive are separate steps. The card also says who invited whom, and shows the friend's Server version.
- **Adding a friend is two clear choices:** **Invite someone**, when their Server connects to yours, or **Use an invite you received**, when yours connects to theirs.
- **Links to this same Server are labeled.** When you link your Server to itself for testing, both cards are marked **This Server (test)**.

## 0.6.0

- **Share players with friends.** A new **Friends** section links your Server with a friend's, so each of you can add the other's Gaming Status players to your own Home Assistant. It works both ways over one connection, and only one of you needs a public URL. You choose which players each friend gets, and whether to include gamertags. Your friend chooses which of yours to add, and whether to include game libraries. A player they've just started sharing is marked **New** and isn't added until you select it. **Pause** stops sharing both ways for now, and **Remove** ends it on both sides. Credentials, account IDs, and parental controls are never shared, and links in what a friend sends are kept only for known game image services. This needs Gaming Status 2026.12.11 or later on both sides. See **Friends** in the documentation.
- **Shared players keep their artwork.** Your friend's Gaming Status uses its own copy of a game's artwork if it has one, and downloads it from where yours got it otherwise. Custom artwork and avatars, which have no public source, are sent through the Servers, checked to be images that one of the shared players uses.
- **Friends' players count like your own.** With Gaming Status 2026.12.11 or later, they count in Players Online and Anyone Gaming, can send notifications with their own settings, and each friend gets a connectivity sensor in Home Assistant. Each friend's row shows **Online** or **Offline**.
- **Only what changed is sent.** A sensor, game libraries included, is sent to a friend again only when it changes, including after a restart or a dropped connection. Each friend can store at most 128 MiB on your broker.
- You can link a Server to itself, to try sharing without a second Server.

## 0.5.1

- **Revoke can remove the device's sensor.** When you revoke a device, you can choose to also remove its sensor, its update entity, and its Ubisoft data from Home Assistant. With Gaming Status 2026.12.11 or later, the sensor is also taken off the player it belonged to; the player's play history is kept. The option is selected by default, except for a device that replaced an existing sensor, since that computer may have gone back to MQTT.
- **Approve all waiting devices from Home Assistant.** With Gaming Status 2026.12.11 or later, the Repairs issue for devices waiting for approval links straight to this app's web UI, whether or not it's in the sidebar. Select **Submit** in the issue to approve all the devices it lists.
- **Tidier device list.** For a revoked device, the date it leaves the list is now behind the ⓘ, like the note for a device that replaced an existing sensor. That note is now shorter: "Replaced gsa_<name>". **Pause**, **Resume**, **Rename**, and **Revoke** are now icon buttons, with their names shown on hover and read by screen readers.

## 0.5.0

- **Choose a player for an invite.** When Gaming Status 2026.12.11 or later shares the Server's MQTT broker, the invite form lists your Gaming Status players, plus **New player…**. Once the device is approved and its sensor appears in Home Assistant, Gaming Status adds the sensor to that player, or creates the new player with it. If the sensor already belongs to someone else, or the player was removed in the meantime, Gaming Status leaves it alone and explains why in **Settings → Repairs**. With an older Gaming Status, or none, the form looks as before.
- **Alerts for devices waiting for approval.** The Server adds a **Devices waiting for approval** sensor to Home Assistant, under a **Gaming Status Server** device, that you can use in automations. Its `devices` attribute lists their names. Gaming Status 2026.12.11 or later also lists them in **Settings → Repairs**, and clears the issue once none are waiting.
- **Pairing a new device is quicker.** The Server waits at most half a second, instead of 2 seconds, for the broker to say whether the device's name belongs to an existing sensor.
- **Gaming Status Agent can send status changes ahead of Ubisoft icons.** The welcome message now includes the Server's sending limits, and Agent 2026.12.7 or later paces its icons a little under them, so a game you start mid-burst shows up right away.
- Stopping the app no longer waits for an unresponsive broker for more than 2 seconds.

## 0.4.3

- **The "Took over an existing sensor" note is behind an ⓘ.** In 0.4.2 it moved into a tooltip, which only appeared after hovering, and never in Home Assistant's apps or on touch screens. Now an ⓘ next to the device's status shows the note when you select it, and hides it when you select it again. The device list keeps its normal height until you open it.

## 0.4.2

- **Open public page button.** With **Public page** on and a public URL set, the web UI has a button that opens the page in a new tab. If the page needs its private link, which the Server doesn't have, the web UI says to use the link in Gaming Status's public page settings instead.
- **"Took over an existing sensor" no longer stays under the device's status.** Once you approve the device, the note moves into the status's tooltip, so the device list keeps its layout. While a device waits for approval, the warning still shows in full.

## 0.4.1

- **The Server's bare address opens the public page.** With **Public page** on, `https://gaming.example.com/` now takes visitors to `https://gaming.example.com/gaming_status/public`, so there's a shorter link to share. A private link's key is kept: `https://gaming.example.com/?key=…` works too. The full address keeps working. With **Public page** off, the bare address shows only the Server's name, as before.

## 0.4.0

- **The Server can serve Gaming Status's public page.** Turn on the new **Public page** option, and the page opens at the Server's public URL, through the tunnel you already have, so Home Assistant itself no longer has to be reachable from the internet. Gaming Status still builds the page in Home Assistant, with the same players, filtering, layout, and private link; the Server passes on only the page's own addresses, its artwork, and gamerpics. It limits each visitor's requests and keeps short-lived copies, so Home Assistant sees only a few requests however many people are watching. A new **Home Assistant URL** option is for setups where Home Assistant uses HTTPS itself or a port other than 8123. Under Docker Compose, use `PUBLIC_PAGE` and `HOME_ASSISTANT_URL`. Set Gaming Status's **Public page URL** to the Server's public URL, so notification links and link previews point there.
- The web UI shows **Public page on** next to the version, and a warning when the Server can't reach Home Assistant.
- The documentation no longer says the Agent and Decky can't connect yet: they can, from Gaming Status Agent 2026.12.5 and Gaming Status for Decky 0.3.0.

## 0.3.0

- **Pause and Resume a device.** **Pause** stops a device reporting right away, and its sensor shows Offline, but it keeps its pairing and its name. **Resume** lets it report again: it reconnects by itself within about a minute, without a new invite. One button switches between the two. Devices running Gaming Status Agent 2026.12.5 or later, or Gaming Status for Decky 0.3.0 or later, handle this without an update.
- **Revoked devices are removed automatically 30 days after revoking.** The device list shows the date each one leaves. **Remove** still clears one sooner.
- The Revoke confirmation suggests Pause for stopping a device only for a while.

## 0.2.1

- **Unfinished connections are limited.** Pairing requests and device connections that haven't identified themselves yet are limited per address and overall, so idle connections can't tie the Server up. Past the limit, the Server answers "busy" and the device tries again shortly.
- **New option: Visitor address header.** Choose how the Server finds each visitor's real address behind your tunnel: `cloudflare` (the default, as before), `x_forwarded_for` for Tailscale Funnel or a reverse proxy, or `none`. Before, a visitor behind anything other than Cloudflare could pretend to be many addresses to get around the limit on wrong codes.
- The Docker Compose example pins the Cloudflare Tunnel image to a version instead of `latest`.
- Added a security policy that says how to report a problem privately.

## 0.2.0

Security improvements, before Gaming Status Agent and Gaming Status for Decky support the Server.

- **Invites can name the device.** The optional **Device name** fixes the sensor the device must report as. A device with another name is told which name to use, and the invite stays valid.
- **Taking over an existing sensor needs your approval,** unless the invite named that device. The device list warns that such a device uses the name of an existing sensor.
- **Each device can only use its own exact sensor and update IDs.** Before, a device named `steam` could also claim `sensor.gsa_steam_deck`.
- **Devices can't add links or pictures** to their sensors or update entities. Update links must point to Gaming Status Agent's GitHub releases.
- **Limits on each device:** message size by topic, sending speed (a fast device is slowed down, not disconnected), and how much it stores on your broker.
- The web UI confirms when the invite link has been copied. If the browser won't allow copying, it selects the link and says how to copy it.
- The device list names each device's platform properly: Windows, Linux, or Decky.
- The invite screen says that an invite link works like a password until it's used.

## 0.1.2

- For Gaming Status Agent's upcoming Server support: the Server tells a device whether a command was stored on the broker or sent just now, so a leftover Install command can't update the Agent, and it reports its version to connected devices.

## 0.1.1

- The web UI shows "Now" as a connected device's last seen time, instead of when it connected.

## 0.1.0

- First release. Remote devices connect through your tunnel with a one-time invite link or code, and report to your MQTT broker on the same topics as Gaming Status Agent, so Gaming Status sees the same sensors.
- A web UI to create invites (with a QR code) and to approve, rename, or revoke devices.
- Devices that lose their connection are shown Offline, including when the Server itself stops.
- Gaming Status Agent and Gaming Status for Decky support is coming in their next releases.
