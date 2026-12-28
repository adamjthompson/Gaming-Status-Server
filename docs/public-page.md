# Public Page

Gaming Status has an optional public page that anyone with the link can view without logging in. Normally, Home Assistant must be reachable from the internet for that. With **Public page** on, the Server serves the page at its own public URL instead, through the tunnel you already have.

1. In Gaming Status, set up the page: turn on **Enable public page**, and **Show on public page** for each player you want to share.
2. Here, turn on **Public page** and restart the app.
3. In Gaming Status's public page settings, set **Public page URL** to this Server's public URL, such as `https://gaming.example.com`. Notification links and link previews then point here.
4. Open `https://gaming.example.com/gaming_status/public`. If **Require private link** is on in Gaming Status, add the key: the link at the top of Gaming Status's public page settings has it.

The Server's bare address, `https://gaming.example.com/`, also opens the page, so it's a shorter link to share. With a private link, add the key to it: `https://gaming.example.com/?key=…`. Without one, anyone who opens the bare address sees the page.

Gaming Status still decides everything about the page: which players appear, what's filtered out, the layout, the theme, and the private link key. The Server passes on only the page's own addresses: the page, its data and scripts, cached artwork in `/local/gaming_status_cache/`, image overrides in `/local/gaming_status/`, and gamerpics. The rest of Home Assistant, including the rest of `/local/`, isn't reachable through the Server. Artwork paths must be image files.

The Server limits each visitor to 120 requests a minute for the page, its data, and its scripts, and 1,200 a minute for images, since a game library can show hundreds of covers. It keeps short-lived copies of the page (10 seconds), its data (30 seconds), scripts and versioned artwork (a day), other artwork (10 minutes), and avatars and gamerpics (30 seconds), so Home Assistant sees only a few requests, however many people are watching. Requests for the page and its data that those copies can't answer go to Home Assistant, and are limited to 30 a minute for each visitor and 90 a minute for all visitors together. Of those 90, requests with a key that has never worked, or for a file that has never been found, can use 45. "Not found" answers are kept for 10 seconds, so after you turn the page on or change its key, it can take that long to appear. The web UI shows **Public page on** next to the version, an **Open public page** button, and a warning if the Server can't reach Home Assistant. If Gaming Status's page needs its private link, the Server doesn't have the key, so the web UI asks you to use the link in Gaming Status's settings instead of showing the button.

![The public page, showing who's online, weekly stats, a leaderboard, and gamercards](images/public-page.png)
