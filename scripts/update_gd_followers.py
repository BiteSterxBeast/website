"""
Updates gd-followers/data.json and gd-followers/history.json for bitesterxbeast.com/gd-followers.

- Reads the player list from gd-followers/players.txt (one GD username per line).
- Fetches each player's in-game follower count, icon and colours from GDBrowser.
- Level counts barely change, so only a slice of players get theirs refreshed each run
  (everyone is refreshed about once a day).
- Saves one snapshot per hour to history.json (last 8 days) so the page can show
  real "+N in the last hour" and "+N today" gains.

Rate limits: GDBrowser allows about 300 requests per window and tells us how many are
left (x-ratelimit-remaining / x-ratelimit-reset headers). This script goes one request
at a time, watches those headers, and waits for the window to reset instead of getting
blocked. A 429 just means "wait and retry", never "player not found".

Geometry Dash only updates follower counts once an hour (about 10 past), so if the saved
data is already newer than the last :10 update, a scheduled run exits without fetching.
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
LEVELS_PER_RUN = 40          # level counts refreshed per run (~24 runs a day covers everyone)
LEVELS_EVERY = timedelta(hours=24)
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


def fetch_levels(player_id):
    txt = get(f"/api/search/{urllib.parse.quote(player_id)}?user&count=10")
    if txt == "-1":
        return 0
    arr = json.loads(txt)
    for lvl in arr:
        if isinstance(lvl, dict) and lvl.get("results") is not None:
            return int(lvl["results"])
    return len(arr)


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def last_gd_update(now):
    """The most recent :10 past the hour (when GD refreshes follower counts)."""
    t = now.replace(minute=10, second=0, microsecond=0)
    return t if t <= now else t - timedelta(hours=1)


def main():
    names = [l.strip() for l in PLAYERS_FILE.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.strip().startswith("#")]
    old = load(DATA_FILE, {"players": []})
    known = {p["key"]: p for p in old.get("players", [])}
    now = datetime.now(timezone.utc)

    # Scheduled runs skip if we already have this hour's GD numbers for everyone.
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    try:
        fresh = datetime.fromisoformat(old["updated"]) > last_gd_update(now)
    except Exception:
        fresh = False
    missing = [n for n in names if n not in known]
    if fresh and not missing and event not in ("push", "workflow_dispatch"):
        print("Already have this hour's counts - nothing to do.")
        return

    # Level counts: refresh the stalest ones first, a limited number per run.
    def lv_age(n):
        c = (known.get(n) or {}).get("levelsChecked")
        return datetime.fromisoformat(c) if c else datetime.min.replace(tzinfo=timezone.utc)
    level_queue = set(sorted((n for n in names if now - lv_age(n) > LEVELS_EVERY), key=lv_age)[:LEVELS_PER_RUN])

    # Newly added players first so they show up as soon as possible, then everyone else.
    order = missing + [n for n in names if n in known]
    results, counts, out_of_time = {}, {}, False
    for name in order:
        prev = known.get(name)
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
        p["levels"], p["levelsChecked"] = (prev or {}).get("levels"), (prev or {}).get("levelsChecked")
        if name in level_queue and p.get("playerID"):
            try:
                p["levels"], p["levelsChecked"] = fetch_levels(p["playerID"]), now.isoformat()
            except OutOfTime:
                out_of_time = True
            except Exception:
                pass
        results[name] = p
        counts["ok"] = counts.get("ok", 0) + 1
        if out_of_time:
            break

    # Anyone we didn't get to this run keeps their last known numbers.
    players = []
    for name in names:
        if name in results:
            players.append(results[name])
        elif name in known:
            players.append(known[name])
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
