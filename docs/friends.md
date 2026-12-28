# Friends

Share your Gaming Status players with friends who also run Gaming Status Server, and add theirs to your Home Assistant. It works both ways over one connection, and only one of you needs a public URL: a friend behind CGNAT without a tunnel can still connect to you. Two friends who both have no public URL can't link.

This needs Gaming Status 2026.12.11 or later on both sides, sharing the Server's MQTT broker.

## Adding a Friend

Only one of you needs a public URL: the one who sends the invite.

1. Under **Friends → Add a Friend → Invite a Friend**, enter your friend's name, change the **Expiration (hours)** if you need to, and select **Create invite**. Send them the link. It works once, and only until it expires. Until it's used, it's listed under **Open Invites** in the Friends section, where you can [show the link again](agents/server.md#showing-an-invite-again).
2. Your friend pastes it under **Accept an Invite** in their Server's web UI, with your name, and selects **Connect**.

![Add a Friend, with Invite a Friend and Accept an Invite](images/add-friend.png)

Each friend then has a card showing whether they're **Online**, who invited whom, and two lines: what you're sending them (**↑**) and what you're receiving from them (**↓**). While they're offline, the card also says when they last connected (**Last connected**). **Rename** changes the name you gave them.

![A friend's card, with what you send and what you receive](images/friends.png)

## Choosing What You Send

Select **Choose…** on the **↑ Sending to** line:

- **Your players:** different friends can get different players. Nothing is shared until you select a player. A player your friend hasn't added yet shows "(not added by them yet)".
- **Share gamertags:** off by default. When it's off, account names on each platform and Discord pictures are removed.

![The Sending dialog, with a checkbox for each of your players](images/friend-send.png)

## Choosing What You Receive

Select **Choose…** on the **↓ Receiving from** line:

- **Their players:** a player they've just started sharing is marked **New**, and isn't added to your Home Assistant until you select it.
- **Include their game libraries:** libraries are the largest part. Leave this off to add their players without their libraries. Libraries are sent again only when they change, and a library's artwork is shown from its public address, not downloaded.

![The Receiving dialog, with a new player to choose](images/friend-receive.png)

## What's Shared

What's shared for each player is what Gaming Status shows for them: their current game, each platform's sensor, play history, achievements, and artwork, with the same filtering as the public page. Your friend's Gaming Status downloads game artwork from where yours got it, or uses its own copy; custom artwork and avatars are sent through the Servers. Credentials, account IDs, and parental controls are never shared. Your friends' players are never passed on to your other friends, and never appear on your public page.

**Only what changed is sent.** A sensor is sent again only when it changes. After either Server restarts or the connection drops, only what changed meanwhile is sent. Each friend can store at most 128 MiB on your broker; past that, nothing new from them is stored, and the Server's log says so. Each friend can also store at most 5,000 images, and 200 sensors for each player; past those, new ones aren't stored.

## Online or Offline

Each friend's card shows whether their Server is connected to yours right now. In Home Assistant, Gaming Status adds a connectivity sensor for each friend, such as `binary_sensor.gaming_status_friend_alex`, for dashboards and automations. While a friend is offline, their players' sensors are unavailable.

## Pause and Remove

**Pause** stops sharing both ways for now and keeps your choices. If your friend connects to you, their Server reconnects within about a minute after you resume. **Remove** ends it on both sides: each of you stops receiving the other's players, and sharing again needs a new invite. If your friend removes you, their card shows **Removed you** and says "They removed you as a friend. Remove them here too." Select **Remove** to clear the card.

## Testing on Your Own

You can link your Server to itself: create a friend invite, then paste it under **Accept an Invite** on the same Server. You get two cards labeled **This Server (test)**, one for each end of the link: "You invited them" is the end that sent the invite, and "They invited you" is the end that used it. Send a test player on one card, and select it under **Receiving from** on the other. While the test link exists, that player also counts a second time in Players Online.
