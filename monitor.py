#!/usr/bin/env python3
"""
Tank level monitor for a Node-RED dashboard (e.g. AquaCloud / Solestial).

Opens the dashboard in a headless browser (with your username/password),
reads the live widget values the dashboard pushes over its socket connection,
picks out the tank levels, and sends a phone notification (ntfy app, or
Telegram) the first time each tank drops below 70%, 60%, 55%, 50%, 45% ... 5%.

Settings come from environment variables (GitHub Actions secrets/variables):

  DASHBOARD_URL       e.g. https://solestial.live/aquacloud/soetvallei/ui/
  DASHBOARD_USER      dashboard username
  DASHBOARD_PASS      dashboard password
  NTFY_TOPIC          your private ntfy channel name (subscribe to it in the ntfy app)
  NTFY_SERVER         optional, default https://ntfy.sh
  TELEGRAM_BOT_TOKEN  optional alternative: bot token from @BotFather
  TELEGRAM_CHAT_ID    optional alternative: chat id(s), comma-separated
  TANK_LABELS         optional: comma-separated widget labels to watch, e.g.
                      "Tank 1,Tank 2". If empty, any widget whose label contains
                      "tank" (or "level") and holds a 0-100 value is used.
  THRESHOLDS          optional: override, e.g. "70,60,55,50,45,40,35,30,25,20,15,10,5"
  RESET_MARGIN        optional: % above a mark a tank must recover before that
                      mark can alert again (default 3)
  STATE_FILE          optional: where alert state is kept (default state.json)
  MODE                "check" (default), "report" (check + send both levels as a
                      status message) or "test" (sends a notification listing every
                      value found, so you can confirm notifications + the readings)
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

DEFAULT_THRESHOLDS = [70, 60, 55, 50, 45, 40, 35, 30, 25, 20, 15, 10, 5]
SAST = timezone(timedelta(hours=2))
FAIL_ALERT_AFTER = 3  # consecutive failed reads before warning you


def env(name, default=""):
    return os.environ.get(name, default).strip()


# ----------------------------------------------------------- notifications --

def send_ntfy(text, title="Tank monitor", priority=3, tags=""):
    topic = env("NTFY_TOPIC")
    server = env("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    def hdr(v):  # headers must be latin-1; ntfy accepts RFC 2047 for anything else
        try:
            v.encode("latin-1")
            return v
        except UnicodeEncodeError:
            import base64
            return "=?UTF-8?B?" + base64.b64encode(v.encode("utf-8")).decode() + "?="
    headers = {"Title": hdr(title), "Priority": str(priority)}
    if tags:
        headers["Tags"] = tags
    if env("NTFY_TOKEN"):
        headers["Authorization"] = "Bearer " + env("NTFY_TOKEN")
    req = urllib.request.Request(f"{server}/{topic}", data=text.encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001
        print("!! ntfy send failed:", e)
        return False


def send_telegram(text):
    token = env("TELEGRAM_BOT_TOKEN")
    chats = [c.strip() for c in env("TELEGRAM_CHAT_ID").split(",") if c.strip()]
    api = env("TELEGRAM_API_BASE", "https://api.telegram.org")
    ok = True
    for chat in chats:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        try:
            with urllib.request.urlopen(f"{api}/bot{token}/sendMessage", data=data, timeout=30) as r:
                body = json.loads(r.read().decode())
                if not body.get("ok"):
                    print("!! Telegram error:", body)
                    ok = False
        except Exception as e:  # noqa: BLE001
            print("!! Telegram send failed:", e)
            ok = False
    return ok


def notify(text, title="Tank monitor", priority=3, tags=""):
    """Send via ntfy (if NTFY_TOPIC is set) and/or Telegram (if configured)."""
    sent_any, ok = False, True
    if env("NTFY_TOPIC"):
        sent_any = True
        ok = send_ntfy(text, title, priority, tags) and ok
    if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"):
        sent_any = True
        ok = send_telegram(f"{title}\n{text}") and ok
    if not sent_any:
        print("!! No notification method set (NTFY_TOPIC or Telegram). Message was:\n"
              + title + "\n" + text)
        return False
    return ok


# ------------------------------------------------------- reading the page --

def _iter_socketio_events(payload):
    """Yield (event_name, data) from raw socket.io / engine.io traffic.

    Works for websocket frames ('42["ev",{...}]') and long-polling bodies that
    pack several packets together, for socket.io v2, v3 and v4.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            return
    dec = json.JSONDecoder()
    for m in re.finditer(r'42(?:/[^,\[]*,)?\d*\[', payload):
        start = m.end() - 1
        try:
            obj, _ = dec.raw_decode(payload, start)
        except ValueError:
            continue
        if isinstance(obj, list) and obj and isinstance(obj[0], str):
            yield obj[0], (obj[1] if len(obj) > 1 else None)


def _to_number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r'-?\d+(?:[.,]\d+)?', v)
        if m:
            return float(m.group(0).replace(",", "."))
    return None


def _clean_label(s):
    if not isinstance(s, str):
        return ""
    s = re.sub(r"<[^>]+>", " ", s)          # strip html
    s = re.sub(r"\{\{.*?\}\}", "", s)        # strip angular templates
    return re.sub(r"\s+", " ", s).strip()


class DashboardCapture:
    def __init__(self):
        self.widgets = {}   # id -> {"label":..., "group":..., "tab":..., "type":...}
        self.values = {}    # id -> latest raw value
        self.msg_labels = {}

    def handle(self, payload):
        for ev, data in _iter_socketio_events(payload):
            if ev == "ui-controls" and isinstance(data, dict):
                self._read_controls(data)
            elif ev in ("update-value", "ui-control") and isinstance(data, dict):
                self._read_update(data)
            elif ev == "ui-replay-state" and isinstance(data, dict):
                for v in data.values():
                    if isinstance(v, dict):
                        self._read_update(v)

    def _read_controls(self, data):
        for tab in data.get("menu", []) or []:
            tab_name = _clean_label(tab.get("header") or tab.get("name") or "")
            for group in tab.get("items", []) or []:
                gh = group.get("header")
                gname = _clean_label(gh.get("name") if isinstance(gh, dict) else gh or "")
                for w in group.get("items", []) or []:
                    if not isinstance(w, dict) or "id" not in w:
                        continue
                    self.widgets[w["id"]] = {
                        "label": _clean_label(w.get("label") or w.get("name") or ""),
                        "group": gname, "tab": tab_name, "type": w.get("type", ""),
                    }
                    if "value" in w and w["value"] is not None:
                        self.values.setdefault(w["id"], w["value"])

    def _read_update(self, msg):
        wid = msg.get("id")
        if wid is None:
            return
        if "value" in msg:
            self.values[wid] = msg["value"]
        elif "payload" in msg:
            self.values[wid] = msg["payload"]
        lab = _clean_label(msg.get("label") or "")
        if lab:
            self.msg_labels[wid] = lab

    def readings(self):
        """List of dicts: name, value (float), raw, type, group."""
        out = []
        for wid, raw in self.values.items():
            num = _to_number(raw)
            if num is None:
                continue
            w = self.widgets.get(wid, {})
            label = self.msg_labels.get(wid) or w.get("label") or ""
            group = w.get("group", "")
            out.append({"id": wid, "name": label or group or wid, "label": label, "group": group,
                        "type": w.get("type", ""), "value": num, "raw": raw})
        # If two widgets share a label, add their group name to tell them apart.
        counts = {}
        for r in out:
            counts[r["name"]] = counts.get(r["name"], 0) + 1
        for r in out:
            if counts[r["name"]] > 1 and r["group"] and r["group"] != r["name"]:
                r["name"] = f"{r['group']} - {r['name']}"
        return out


def read_dashboard(url, user, password, wait_s=20):
    from playwright.sync_api import sync_playwright

    cap = DashboardCapture()
    dom_cards = []
    parsed = urllib.parse.urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    with sync_playwright() as p:
        launch_kw = {"args": ["--no-sandbox"]}
        if env("BROWSER_CHANNEL"):
            launch_kw["channel"] = env("BROWSER_CHANNEL")  # e.g. "chrome" to use an installed Chrome
        browser = p.chromium.launch(**launch_kw)
        ctx_kwargs = {}
        if user:
            ctx_kwargs["http_credentials"] = {"username": user, "password": password, "origin": origin}
        ctx = browser.new_context(**ctx_kwargs)
        page = ctx.new_page()

        def on_ws(ws):
            ws.on("framereceived", lambda payload: cap.handle(payload))
        page.on("websocket", on_ws)

        def on_response(resp):
            if "socket.io" in resp.url and "transport=polling" in resp.url:
                try:
                    cap.handle(resp.text())
                except Exception:  # noqa: BLE001
                    pass
        page.on("response", on_response)

        # Many dashboards (incl. Solestial) use a login form that sets a cookie.
        if user:
            login_url = env("LOGIN_URL") or origin + "/"
            page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
            pw = page.locator("input[type=password]")
            if pw.count() > 0:
                page.locator("input[name=username], input[type=email], "
                             "input[type=text]").first.fill(user)
                pw.first.fill(password)
                submit = page.locator("input[type=submit], button[type=submit], button").first
                try:
                    with page.expect_navigation(timeout=20000):
                        submit.click()
                except Exception:  # noqa: BLE001
                    page.wait_for_timeout(3000)
                print("Logged in via form at", login_url,
                      "- cookies:", ", ".join(c["name"] for c in ctx.cookies()) or "none")

        resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if resp is not None and resp.status == 401:
            browser.close()
            raise RuntimeError("Dashboard refused the username/password (HTTP 401). "
                               "Check DASHBOARD_USER and DASHBOARD_PASS.")
        if resp is not None and resp.status >= 400:
            browser.close()
            raise RuntimeError(f"Dashboard returned HTTP {resp.status}.")

        # Wait until values arrive and stop changing (or time out).
        deadline = time.time() + wait_s
        last_n, stable_since = -1, time.time()
        while time.time() < deadline:
            page.wait_for_timeout(1000)
            n = len(cap.readings())
            if n != last_n:
                last_n, stable_since = n, time.time()
            elif n > 0 and time.time() - stable_since >= 4:
                break

        # Fallback / cross-check: visible widget cards on the page.
        try:
            dom_cards = page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('md-card').forEach(c => {
                    const t = (c.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (t) out.push(t);
                });
                return out;
            }""")
        except Exception:  # noqa: BLE001
            dom_cards = []
        browser.close()
    return cap.readings(), dom_cards


def readings_from_dom(cards):
    out = []
    for i, text in enumerate(cards):
        m = re.search(r'(-?\d+(?:[.,]\d+)?)\s*%', text)
        if not m:
            continue
        label = text[:m.start()].strip(" :-") or f"Widget {i+1}"
        out.append({"id": f"dom{i}", "name": label, "label": label, "group": "",
                    "type": "dom", "value": float(m.group(1).replace(",", ".")), "raw": text})
    return out


def pick_tanks(readings):
    """Choose which readings are tank levels.

    TANK_LABELS (optional): comma-separated widget names, matched exactly
    (case-insensitive). "Widget name=Display name" renames it in alerts, e.g.
    "Tank 3 Reservoir=Valley Tank,Nursery Tank".
    Default: every gauge widget with a 0-100 value; if there are no gauges,
    widgets whose name contains "tank" or "level".
    """
    spec = [w.strip() for w in env("TANK_LABELS").split(",") if w.strip()]
    tanks = []
    if spec:
        for item in spec:
            src, _, show = item.partition("=")
            src = src.strip().lower()
            for r in readings:
                if src in (r["label"].lower(), r["name"].lower()):
                    tanks.append(dict(r, name=show.strip() or r["name"]))
                    break
            else:
                print(f"!! TANK_LABELS: no widget called {item.partition('=')[0].strip()!r} found")
    else:
        tanks = [r for r in readings if r["type"] == "gauge" and 0 <= r["value"] <= 100]
        if not tanks:
            tanks = [r for r in readings
                     if any(k in r["name"].lower() for k in ("tank", "level"))
                     and 0 <= r["value"] <= 100]
    seen, uniq = set(), []
    for t in tanks:
        if t["name"] not in seen:
            seen.add(t["name"])
            uniq.append(t)
    return uniq


# ------------------------------------------------------------ alert logic --

def thresholds():
    raw = env("THRESHOLDS")
    if raw:
        return sorted({float(x) for x in raw.split(",") if x.strip()}, reverse=True)
    return [float(x) for x in DEFAULT_THRESHOLDS]


def evaluate(tank_state, level, ths, margin):
    """Return (new_state, alert_threshold_or_None).

    tank_state["alerted"] is the lowest mark already announced (None = none).
    A new alert fires only when the level is below a mark lower than that.
    When the level recovers to (mark + margin) the announced mark moves back up,
    so the next drop through it alerts again.
    """
    alerted = tank_state.get("alerted")
    below = [t for t in ths if level < t]
    lowest_below = min(below) if below else None

    # Recovery: a mark stays "announced" until the level is clearly back above
    # it (mark + margin). Recovery can only move the announced mark upwards.
    if alerted is not None:
        still = [t for t in ths if t >= alerted and level < t + margin]
        alerted = min(still) if still else None

    alert = None
    if lowest_below is not None and (alerted is None or lowest_below < alerted):
        alert = lowest_below
        alerted = lowest_below
    new_state = dict(tank_state, alerted=alerted, last_level=level)
    return new_state, alert


def fmt(v):
    return f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"


# ------------------------------------------------------------------ main --

def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_state(path, state):
    with open(path, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)


def main():
    url = env("DASHBOARD_URL")
    if not url:
        print("DASHBOARD_URL is not set"); return 2
    mode = env("MODE", "check").lower()
    state_path = env("STATE_FILE", "state.json")
    state = load_state(state_path)
    tanks_state = state.setdefault("tanks", {})
    now = datetime.now(SAST).strftime("%Y-%m-%d %H:%M")

    try:
        readings, dom_cards = read_dashboard(url, env("DASHBOARD_USER"), env("DASHBOARD_PASS"))
        if not readings:
            readings = readings_from_dom(dom_cards)
        tanks = pick_tanks(readings)
        print(f"Found {len(readings)} numeric widget(s):")
        for r in readings:
            print(f"   {r['name']!r:50} = {r['raw']!r}  (type {r['type']})")
        if not tanks:
            raise RuntimeError("Read the dashboard but could not find tank levels. "
                               "Set TANK_LABELS to the tank names shown on the page.")
    except Exception as e:  # noqa: BLE001
        print("!! Read failed:", e)
        if mode == "report":
            notify(str(e), title="Tank level report: could not read the dashboard",
                   priority=4, tags="warning")
            return 1
        fails = state.get("consecutive_failures", 0) + 1
        state["consecutive_failures"] = fails
        if mode == "test":
            notify(str(e), title="Tank monitor test: could not read the dashboard", priority=4, tags="warning")
        elif fails == FAIL_ALERT_AFTER:
            notify(str(e), title=f"Tank monitor: dashboard unreadable ({fails} checks in a row)", priority=4, tags="warning")
        save_state(state_path, state)
        return 1

    if mode == "report":  # status message only; leaves alert memory untouched
        stamp = datetime.now(SAST).strftime("%H:%M")
        body = "\n".join(f"{t['name']}: {fmt(t['value'])}%" for t in tanks)
        return 0 if notify(body, title=f"Tank levels at {stamp}", tags="bar_chart") else 1

    if state.get("consecutive_failures", 0) >= FAIL_ALERT_AFTER and mode != "test":
        notify("Tank readings are coming through again.", title="Tank monitor: back online", tags="white_check_mark")
    state["consecutive_failures"] = 0
    state["last_check"] = now

    if mode == "test":
        lines = ["Tanks being watched:"]
        lines += [f"  • {t['name']}: {fmt(t['value'])}%" for t in tanks]
        tank_ids = {t["id"] for t in tanks}
        others = [r for r in readings if r["id"] not in tank_ids and r["type"] in ("gauge", "numeric")]
        if others:
            lines.append("Other numbers on the page (not watched):")
            lines += [f"  • {r['name']}: {r['raw']}" for r in others[:12]]
        ok = notify("\n".join(lines), title=f"Tank monitor test ({now})", tags="test_tube")
        save_state(state_path, state)
        return 0 if ok else 1

    ths = thresholds()
    margin = float(env("RESET_MARGIN", "3") or 3)
    for t in tanks:
        old = tanks_state.get(t["name"], {})
        new, alert = evaluate(old, t["value"], ths, margin)
        if alert is not None:
            if alert <= 20:
                prio, tag = 5, "rotating_light"
            elif alert <= 50:
                prio, tag = 4, "warning"
            else:
                prio, tag = 3, "droplet"
            title = f"{t['name']} below {fmt(alert)}%"
            body = f"Current level: {fmt(t['value'])}%  ({now})"
            others = [f"{o['name']}: {fmt(o['value'])}%" for o in tanks if o is not t]
            if others:
                body += "\n" + "\n".join(others)
            print("ALERT:", title, "|", body.replace("\n", " | "))
            if not notify(body, title=title, priority=prio, tags=tag):
                new = dict(new, alerted=old.get("alerted"))  # retry next run
        tanks_state[t["name"]] = new
        print(f"{t['name']}: {fmt(t['value'])}%  (announced down to: {new.get('alerted')})")

    save_state(state_path, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
