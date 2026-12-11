# Tank level alerts → ntfy phone notifications

This checks the Soetvallei AquaCloud dashboard every 10 minutes, using GitHub's free servers. It sends a notification to the free **ntfy** app on your phone the first time either tank drops below
**70%, 60%, 55%, 50%, 45%, 40%, 35%, 30%, 25%, 20%, 15%, 10% and 5%**.

- You get one message per tank for each mark. A level hovering around a mark doesn't spam you.
- If a tank falls a long way between checks, you get one message for the lowest mark it passed.
- Once a tank refills to 3% above a mark, that mark is armed again for the next drop.
- If the dashboard can't be read three checks in a row (for example after a password change), you get a warning. You get a "readable again" message when it recovers.

Setup takes about 15 minutes in four parts.

The alerts get more urgent as the levels drop:
- At 70%, 60% and 55% you get a normal notification.
- From 50% down to 25% they're high priority.
- At 20% and below they're urgent, so your phone sounds them even more insistently.

---

## Part 1 – Set up the ntfy app (2 min)

1. Install **ntfy** from the Google Play Store or Apple App Store. It's free, and you don't need an account.
2. Open it and tap **+** (Subscribe to topic).
3. For the topic name, enter your private channel name exactly:
   **`soetvallei-tanks-2z7zzfgjstsc`**
   Leave the server as `ntfy.sh` and tap **Subscribe**.
4. **Android:** in the app's settings, allow notifications. Also set battery use for ntfy to **Unrestricted** (Phone Settings → Apps → ntfy → Battery), so alerts aren't delayed.
   **iPhone:** allow notifications when asked.

> Anyone who knows this channel name could read your alerts, so keep it to yourself. Family members can subscribe to the same name in their own ntfy app to get the alerts too.

## Part 2 – Put the code on GitHub (5 min)

1. Create a free account at <https://github.com> if you don't have one.
2. Click **+ → New repository**. Name it `tank-monitor` and choose **Public**. Public repositories get unlimited free running time. Your passwords stay hidden either way, see the notes below. Then click **Create repository**.
3. Click **uploading an existing file**. Drag in `monitor.py`, `requirements.txt` and `README.md`, then click **Commit changes**.
4. Add the schedule file. Click **Add file → Create new file**, and type this exact name:
   `.github/workflows/tank-monitor.yml`
   Open `tank-monitor.yml` from this package in a text editor, copy everything, and paste it into the page. Then click **Commit changes**.

## Part 3 – Add your passwords as secrets (3 min)

In the repository, go to **Settings → Secrets and variables → Actions → New repository secret**. Add these four secrets one at a time:

| Name | Value |
|---|---|
| `DASHBOARD_URL` | `https://solestial.live/aquacloud/soetvallei/ui/` (leave off the `#!/0?socketid=…` part) |
| `DASHBOARD_USER` | your AquaCloud username |
| `DASHBOARD_PASS` | your AquaCloud password |
| `NTFY_TOPIC` | `soetvallei-tanks-2z7zzfgjstsc` |

## Part 4 – Test it (2 min)

1. Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Tank level monitor** on the left, then **Run workflow**. Leave mode on **test** and click the green **Run workflow** button.
3. Within about 2 minutes you should get a notification in ntfy. It lists the tanks being watched with their current levels, and any other values found on the page.

**If the tank list in the message is wrong or empty:**
go to **Settings → Secrets and variables → Actions → Variables tab → New repository variable**. Name it `TANK_LABELS` and set the value to the tank names exactly as shown on the dashboard, separated by a comma (e.g. `Tank 1,Tank 2`). Then run the test again.

**If the test says it "could not read the dashboard":** first check that the dashboard shows the tank gauges in your own browser. If it says "Please add some UI nodes", it's down on Solestial's side and the monitor can't read it until they fix it. Otherwise, check the username, password and web address you entered in Part 3.

That's it. From now on it runs by itself every 10 minutes.

---

## Optional settings (Variables tab, not Secrets)

| Variable | What it does | Default |
|---|---|---|
| `TANK_LABELS` | which widgets count as tanks | anything labelled "tank" or "level" |
| `THRESHOLDS` | the alert marks | `70,60,55,50,45,40,35,30,25,20,15,10,5` |
| `RESET_MARGIN` | how far (in %) above a mark a tank must refill before that mark alerts again | `3` |

To check more or less often, change `*/10` in `.github/workflows/tank-monitor.yml`. For example, `*/15` checks every 15 minutes.

## Good to know

- **Timing:** GitHub runs scheduled jobs on a best-effort basis. At busy times a check can start 5–20 minutes late. For tanks that drain over hours this rarely matters.
- **Privacy:** your username, password and ntfy channel name are stored as encrypted secrets. They are never shown in the code or logs. In a public repository, the run logs (the tank names and levels) can be seen by anyone who finds the repository. If you'd rather keep that private, make the repository **Private**. Then change `*/10` to `0 * * * *` (hourly), so you stay inside the 2,000 free minutes a month.
- **Stopping it:** go to **Actions → Tank level monitor → ⋯ → Disable workflow**.
- **The 60-day rule:** GitHub pauses schedules in repositories with no activity for 60 days. The workflow switches itself back on each run to prevent this. If you ever get an email saying it was disabled, click the link to re-enable it.
