"""
Updates gd-followers/data.json and gd-followers/history.json for bitesterxbeast.com/gd-followers.

- Reads the player list from gd-followers/players.txt (one GD username per line).
- Fetches each player's in-game follower count, icon and colours from GDBrowser.
- Saves one snapshot per hour to history.json (last 8 days) so the page can show
  real "+N in the last hour" and "+N today" gains.

Rate limits: GDBrowser allows about 300 requests per window and tells us how many are
left (x-ratelimit-remaining / x-ratelimit-reset headers). This script goes one request
at a time, watches those headers, and waits for the window to reset instead of getting
blocked. A 429 just means "wait and retry", never "player not found".

Geometry Dash only updates follower counts once an hour (about 10 past). A run that starts
just before :10 waits for that update; if the saved data is already newer than the last :10
update, an automatic run exits without fetching.
Runs on GitHub Actions (see .github/workflows/update-gd-followers.yml).
Uses only the Python standard library.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "gd-followers"
PLAYERS_FILE = DIR / "players.txt"
DATA_FILE = DIR / "data.json"
HISTORY_FILE = DIR / "history.json"

GDBROWSER = "https://gdbrowser.com"
HISTORY_DAYS = 8
GAP = 0.35                   # seconds between requests, even when the limit has room
KEEP_SPARE = 10              # stop this many requests short of the limit, then wait for the reset
MAX_RUNTIME = 25 * 60        # give up (and save what we have) after 25 minutes

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 (bitesterxbeast.com gd-followers)",
}

START = time.time()
stats = {"requests": 0, "waited": 0.0}


class OutOfTime(Exception):
    pass


def wait_for_reset(reset_header, retry_after=None):
    """Sleep until GDBrowser's rate-limit window resets."""
    now = time.time()
    if retry_after:
        delay = float(retry_after)
    elif reset_header:
        reset = float(reset_header)
        delay = reset - now if reset > 1e9 else reset   # epoch seconds or seconds-left
    else:
        delay = 60
    delay = min(max(delay, 1), 310) + 2
    if time.time() + delay - START > MAX_RUNTIME:
        raise OutOfTime()
    print(f"  rate limit: waiting {delay:.0f}s", flush=True)
    stats["waited"] += delay
    time.sleep(delay)


def get(path, tries=4):
    """GET a GDBrowser API path, staying under the rate limit. Returns text, or '-1' if not found."""
    url = GDBROWSER + path
    for attempt in range(tries):
        if time.time() - START > MAX_RUNTIME:
            raise OutOfTime()
        time.sleep(GAP)
        stats["requests"] += 1
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read().decode("utf-8", "replace").strip()
                left = r.headers.get("x-ratelimit-remaining")
                if left is not None and int(left) <= KEEP_SPARE:
                    wait_for_reset(r.headers.get("x-ratelimit-reset"))
                return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return "-1"
            if e.code == 429:
                wait_for_reset(e.headers.get("x-ratelimit-reset"), e.headers.get("retry-after"))
                continue          # a rate limit is never the player's fault - just retry
            if attempt == tries - 1:
                raise
        except OutOfTime:
            raise
        except Exception:
            if attempt == tries - 1:
                raise
        time.sleep(3 * (attempt + 1))
    raise RuntimeError("gave up after retries")


def fetch_profile(name):
    txt = get(f"/api/profile/{urllib.parse.quote(name)}")
    if txt == "-1":
        return None
    d = json.loads(txt)
    # GDBrowser sometimes answers a name it can't find with a different account
    # (e.g. "Zeroniumm" -> Zeronium). Only accept the account with this exact name.
    norm = lambda n: " ".join(str(n).split()).lower()
    if d.get("username") and norm(d["username"]) != norm(name):
        print(f"  {name}: GDBrowser returned {d['username']!r} instead - treating as not found", file=sys.stderr)
        return None
    return {
        "name": d.get("username") or name,
        "accountID": str(d.get("accountID")),
        "playerID": str(d.get("playerID")),
        "followers": int(d["followers"]),
        "icon": {
            "cube": d.get("cube") or d.get("icon") or 1,
            "col1": d.get("col1RGB"),
            "col2": d.get("col2RGB"),
            "glow": bool(d.get("glow")),
            "colG": d.get("colGRGB") or d.get("col2RGB"),
        },
    }


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def last_gd_update(now):
    """The most recent :10 past the hour (when GD refreshes follower counts)."""
    t = now.replace(minute=10, second=0, microsecond=0)
    return t if t <= now else t - timedelta(hours=1)


def wait_for_gd_update(known):
    """Started a few minutes before :10? Wait for GD's hourly update, then make sure it has
    actually happened (the top players' counts changed) before fetching everyone."""
    global START
    now = datetime.now(timezone.utc)
    if not (0 <= now.minute < 10 or (now.minute == 10 and now.second < 30)):
        return
    target = now.replace(minute=10, second=30, microsecond=0)
    print(f"Waiting {int((target - now).total_seconds())}s for GD's :10 update...")
    time.sleep(max(0, (target - now).total_seconds()))
    # Watch a few of the biggest accounts: once any of them changes, GD has updated.
    probes = sorted((p for p in known.values() if p.get("followers") is not None),
                    key=lambda p: -p["followers"])[:3]
    for attempt in range(12):                      # up to ~6 more minutes
        changed = False
        for p in probes:
            try:
                d = fetch_profile(p["key"])
            except Exception:
                continue
            if d and d["followers"] != p["followers"]:
                changed = True
                break
        if changed or not probes:
            print("GD has updated - fetching everyone.")
            break
        print("GD hasn't updated yet, checking again in 30s...")
        time.sleep(30)
    START = time.time()                            # the runtime limit counts from here


def main():
    names = [l.strip() for l in PLAYERS_FILE.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.strip().startswith("#")]
    old = load(DATA_FILE, {"players": []})
    known = {p["key"]: p for p in old.get("players", [])}
    event = os.environ.get("GITHUB_EVENT_NAME", "")

    # Automatic runs that start just before :10 (the "Update videos" run at :00) wait for
    # GD's hourly update, so the new counts land at about 10 past instead of half past.
    if event in ("schedule", "workflow_run"):
        wait_for_gd_update(known)
    now = datetime.now(timezone.utc)

    # Scheduled runs skip if we already have this hour's GD numbers for everyone.
    try:
        fresh = datetime.fromisoformat(old["updated"]) > last_gd_update(now)
    except Exception:
        fresh = False
    missing = [n for n in names if n not in known]
    if fresh and not missing and event not in ("push", "workflow_dispatch"):
        print("Already have this hour's counts - nothing to do.")
        return

    # Newly added players first so they show up as soon as possible, then everyone else.
    order = missing + [n for n in names if n in known]
    results, counts, out_of_time = {}, {}, False
    for name in order:
        try:
            p = fetch_profile(name)
        except OutOfTime:
            out_of_time = True
            break
        except Exception as e:
            print(f"  failed for {name}: {e}", file=sys.stderr)
            counts["failed"] = counts.get("failed", 0) + 1
            continue                      # keep last known numbers (if any) below
        if p is None:
            results[name] = {"key": name, "name": name, "notFound": True}
            counts["not found"] = counts.get("not found", 0) + 1
            continue
        p["key"] = name
        results[name] = p
        counts["ok"] = counts.get("ok", 0) + 1

    # Anyone we didn't get to this run keeps their last known numbers.
    players = []
    for name in names:
        if name in results:
            players.append(results[name])
        elif name in known:
            players.append({k: v for k, v in known[name].items() if k not in ("levels", "levelsChecked")})
    print("Results:", counts, f"| requests: {stats['requests']}, waited {stats['waited']:.0f}s",
          "| ran out of time" if out_of_time else "")
    if not counts.get("ok"):
        sys.exit("Couldn't fetch anyone - keeping the old files.")

    DATA_FILE.write_text(json.dumps({"updated": now.isoformat(timespec="seconds"),
                                     "players": players}, separators=(",", ":")), encoding="utf-8")

    # one history snapshot per hour slot (GD updates at ~:10, so slots start at :10)
    hist = load(HISTORY_FILE, {"slots": [], "f": {}})
    slot = last_gd_update(now).isoformat()
    if hist["slots"] and hist["slots"][-1] == slot:
        idx = len(hist["slots"]) - 1          # a later run in the same hour overwrites it
    else:
        hist["slots"].append(slot)
        idx = len(hist["slots"]) - 1
    for p in players:
        if p.get("notFound") or p["key"] not in results:
            continue                          # only record numbers fetched this run
        row = hist["f"].setdefault(p["key"], [])
        row.extend([None] * (idx + 1 - len(row)))
        row[idx] = p["followers"]
    cutoff = (now - timedelta(days=HISTORY_DAYS)).isoformat()
    drop = sum(1 for s in hist["slots"] if s < cutoff)
    if drop:
        hist["slots"] = hist["slots"][drop:]
        hist["f"] = {k: v[drop:] for k, v in hist["f"].items()}
    hist["f"] = {k: v for k, v in hist["f"].items() if k in names}
    HISTORY_FILE.write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    print(f"Saved {len(players)} players, {len(hist['slots'])} hourly snapshots.")


if __name__ == "__main__":
    main()
