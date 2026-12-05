"""
Updates gd-followers/data.json and gd-followers/history.json for bitesterxbeast.com/gd-followers.

- Reads the player list from gd-followers/players.txt (one GD username per line).
- Fetches each player's in-game follower count, icon and colours from GDBrowser.
  If GDBrowser can't be reached, it falls back to Geometry Dash's own servers for the
  follower counts (and keeps the last known icon).
- Level counts barely change, so they're refreshed once every 24 hours.
- Saves one snapshot per hour to history.json (last 8 days) so the page can show
  real "+N in the last hour" and "+N today" gains.

Geometry Dash itself only updates follower counts once an hour (about 10 past the hour),
so this runs on GitHub Actions at :12 and again at :40 as a backup
(see .github/workflows/update-gd-followers.yml). Uses only the Python standard library.
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "gd-followers"
PLAYERS_FILE = DIR / "players.txt"
DATA_FILE = DIR / "data.json"
HISTORY_FILE = DIR / "history.json"

GDBROWSER = "https://gdbrowser.com"
BOOMLINGS = "https://www.boomlings.com/database/"
SECRET = "Wmfd2893gb7"  # Geometry Dash's public "common secret", not a password
LEVELS_EVERY = timedelta(hours=24)
HISTORY_DAYS = 8
WORKERS = 3

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 (bitesterxbeast.com gd-followers)",
}


def get(url, data=None, headers=HEADERS, tries=3):
    body = urllib.parse.urlencode(data).encode() if data else None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return "-1"
            if attempt == tries - 1:
                raise
        except Exception:
            if attempt == tries - 1:
                raise
        time.sleep(2 * (attempt + 1))


# ---------- GDBrowser (main source) ----------

def from_gdbrowser(name):
    txt = get(f"{GDBROWSER}/api/profile/{urllib.parse.quote(name)}")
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


def levels_from_gdbrowser(player_id):
    txt = get(f"{GDBROWSER}/api/search/{urllib.parse.quote(player_id)}?user&count=10")
    if txt == "-1":
        return 0
    arr = json.loads(txt)
    for lvl in arr:
        if isinstance(lvl, dict) and lvl.get("results") is not None:
            return int(lvl["results"])
    return len(arr)


# ---------- Geometry Dash servers (fallback) ----------

def parse_gd(txt):
    parts = txt.split(":")
    return {parts[i]: parts[i + 1] for i in range(0, len(parts) - 1, 2)}


def from_boomlings(name, known):
    """Follower count straight from GD. Needs the account ID (looked up by name if unknown)."""
    gd_headers = {"User-Agent": ""}  # GD's servers reject normal browser user agents
    account_id = (known or {}).get("accountID")
    if not account_id:
        txt = get(BOOMLINGS + "getGJUsers20.php", {"secret": SECRET, "str": name}, gd_headers)
        if txt.startswith("-1"):
            return None
        u = parse_gd(txt.split("|")[0].split("#")[0])
        account_id = u.get("16")
    txt = get(BOOMLINGS + "getGJUserInfo20.php",
              {"secret": SECRET, "targetAccountID": account_id}, gd_headers)
    if txt.startswith("-1"):
        return None
    u = parse_gd(txt)
    out = dict(known or {})
    out.update({
        "name": u.get("1") or name,
        "accountID": str(account_id),
        "playerID": u.get("2") or out.get("playerID"),
        "followers": int(u["67"]),
    })
    out.setdefault("icon", {"cube": int(u.get("21") or 1), "col1": None, "col2": None,
                            "glow": u.get("28") == "1", "colG": None})
    return out


# ---------- main ----------

def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def main():
    names = [l.strip() for l in PLAYERS_FILE.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.strip().startswith("#")]
    old = load(DATA_FILE, {"players": []})
    known = {p["key"]: p for p in old.get("players", [])}
    now = datetime.now(timezone.utc)

    def fetch(name):
        prev = known.get(name)
        source = "gdbrowser"
        try:
            p = from_gdbrowser(name)
        except Exception as e:
            print(f"  GDBrowser failed for {name}: {e}", file=sys.stderr)
            try:
                p, source = from_boomlings(name, prev), "boomlings"
            except Exception as e2:
                print(f"  GD servers failed for {name}: {e2}", file=sys.stderr)
                return name, prev, "failed"   # keep last known numbers
        if p is None:
            return name, None, "not found"
        p["key"] = name
        # level counts: reuse unless it's been a day
        last = prev.get("levelsChecked") if prev else None
        stale = not last or now - datetime.fromisoformat(last) > LEVELS_EVERY
        if prev and not stale:
            p["levels"], p["levelsChecked"] = prev.get("levels"), last
        elif source == "gdbrowser" and p.get("playerID"):
            try:
                p["levels"], p["levelsChecked"] = levels_from_gdbrowser(p["playerID"]), now.isoformat()
            except Exception:
                p["levels"], p["levelsChecked"] = (prev or {}).get("levels"), last
        return name, p, source

    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(fetch, names))

    players, counts = [], {}
    for name, p, source in results:
        counts[source] = counts.get(source, 0) + 1
        if p:
            players.append(p)
        else:
            players.append({"key": name, "name": name, "notFound": True})
    print("Sources:", counts)
    if counts.get("failed", 0) + counts.get("not found", 0) == len(names):
        sys.exit("Couldn't reach any data source - keeping the old files.")

    DATA_FILE.write_text(json.dumps({"updated": now.isoformat(timespec="seconds"),
                                     "players": players}, separators=(",", ":")), encoding="utf-8")

    # one history snapshot per hour slot (GD updates at ~:10, so slots start at :10)
    hist = load(HISTORY_FILE, {"slots": [], "f": {}})
    slot = (now - timedelta(minutes=10)).replace(minute=10, second=0, microsecond=0).isoformat()
    if hist["slots"] and hist["slots"][-1] == slot:
        idx = len(hist["slots"]) - 1          # a backup run in the same hour overwrites it
    else:
        hist["slots"].append(slot)
        idx = len(hist["slots"]) - 1
    for p in players:
        if p.get("notFound"):
            continue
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
