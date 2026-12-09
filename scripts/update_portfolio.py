"""
Updates the portfolio page (bitesterxbeast.com/portfolio) from portfolio.txt.

- Reads the sections and video links in portfolio.txt (best first).
- Looks up each video's title, channel and views with the YouTube Data API.
- Looks up each channel ("client") for its name, subscriber count and profile picture.
- Writes portfolio.json (the page reads it).
- Draws portfolio/embed.png, the link-preview image Discord / Twitter / iMessage show.
  It's only redrawn when something on it would change.

Runs on GitHub Actions (see .github/workflows/update-portfolio.yml).
Needs the YOUTUBE_API_KEY repository secret (the same one update_videos.py uses) and Pillow.
Quota: about 3 units per run.
"""

import hashlib
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TXT_FILE = ROOT / "portfolio.txt"
OUT_FILE = ROOT / "portfolio.json"
PAGE_DIR = ROOT / "portfolio"
EMBED_FILE = PAGE_DIR / "embed.png"
FONT_DIR = PAGE_DIR / "fonts"

API = "https://www.googleapis.com/youtube/v3/"
API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()


# ---------- reading portfolio.txt ----------

VIDEO_ID_PATTERNS = [
    r"[?&]v=([\w-]{11})",
    r"youtu\.be/([\w-]{11})",
    r"/shorts/([\w-]{11})",
    r"/embed/([\w-]{11})",
    r"^([\w-]{11})$",
]


def extract_video_id(text):
    text = text.strip()
    for pattern in VIDEO_ID_PATTERNS:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    return None


def read_portfolio():
    settings, sections, current = {}, [], None
    for raw in TXT_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or (line.startswith("#") and not line.startswith("##")):
            continue
        if line.startswith("##"):
            current = {"name": line.lstrip("#").strip(), "videos": []}
            sections.append(current)
            continue
        m = re.match(r"^review\s*:\s*(.*)$", line, re.I)
        if m and current is None:
            # review: @handle | who said it | their message | screenshot file
            parts = [x.strip() for x in m.group(1).split("|")]
            if len(parts) >= 3:
                settings.setdefault("reviews", []).append({
                    "channel": parts[0], "from": parts[1], "text": parts[2],
                    "proof": parts[3] if len(parts) > 3 else "",
                })
            continue
        m = re.match(r"^(name|role|avatar|embed|hide)\s*:\s*(.*)$", line, re.I)
        if m and current is None:
            settings[m.group(1).lower()] = m.group(2).strip()
            continue
        vid = extract_video_id(line)
        if vid and current is not None and vid not in [v["id"] for v in current["videos"]]:
            current["videos"].append({"id": vid, "short": "/shorts/" in line})
    return settings, sections


# ---------- YouTube Data API ----------

def api(endpoint, **params):
    params["key"] = API_KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try:
            msg = json.loads(body)["error"]["message"]
        except Exception:
            msg = body[:300]
        raise RuntimeError(f"YouTube API {e.code}: {msg}") from None


def parse_duration(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def video_details(ids):
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 50):
        data = api("videos", part="snippet,contentDetails,statistics", id=",".join(ids[i:i + 50]))
        for item in data.get("items", []):
            sn = item["snippet"]
            out[item["id"]] = {
                "title": sn.get("title", ""),
                "channel": sn.get("channelTitle", ""),
                "channelId": sn.get("channelId", ""),
                "published": sn.get("publishedAt", ""),
                "seconds": parse_duration(item["contentDetails"].get("duration", "")),
                "views": int(item.get("statistics", {}).get("viewCount", 0) or 0),
            }
    return out


def _channel(item):
    sn, st = item["snippet"], item.get("statistics", {})
    th = sn.get("thumbnails", {})
    best = th.get("high") or th.get("medium") or th.get("default") or {}
    handle = sn.get("customUrl", "")
    return {
        "id": item["id"],
        "title": sn.get("title", ""),
        "handle": handle,
        "subs": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0) or 0),
        "avatar": best.get("url", ""),
        "url": f"https://www.youtube.com/{handle}" if handle else f"https://www.youtube.com/channel/{item['id']}",
    }


def channel_details(ids):
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 50):
        data = api("channels", part="snippet,statistics", id=",".join(ids[i:i + 50]))
        for item in data.get("items", []):
            out[item["id"]] = _channel(item)
    return out


def channel_by_handle(handle):
    data = api("channels", part="snippet,statistics", forHandle="@" + handle.lstrip("@"))
    items = data.get("items") or []
    return _channel(items[0]) if items else None


# ---------- building portfolio.json ----------

def build():
    settings, sections = read_portfolio()
    all_ids = {v["id"] for s in sections for v in s["videos"]}
    details = video_details(all_ids)

    out_sections, seen = [], set()
    for s in sections:
        vids = []
        for rank, v in enumerate(s["videos"], 1):
            d = details.get(v["id"])
            if not d:
                print(f"WARNING: {v['id']} not found (private or deleted?), skipping", file=sys.stderr)
                continue
            short = v["short"] or s["name"].lower() == "shorts" or d["seconds"] <= 60
            vids.append({
                "id": v["id"], "rank": rank, "title": d["title"], "channel": d["channel"],
                "channelId": d["channelId"], "views": d["views"], "published": d["published"],
                "type": "short" if short else "long",
            })
            seen.add(v["id"])
        # renumber so ranks stay 1, 2, 3... even if a video went missing
        for i, v in enumerate(vids, 1):
            v["rank"] = i
        out_sections.append({"name": s["name"], "videos": vids})

    chan_ids = {v["channelId"] for s in out_sections for v in s["videos"] if v["channelId"]}
    chans = channel_details(chan_ids)

    # each client's portfolio views, so the page can show them
    for s in out_sections:
        for v in s["videos"]:
            c = chans.get(v["channelId"])
            if c:
                c["portfolioViews"] = c.get("portfolioViews", 0) + v["views"]
                c["portfolioVideos"] = c.get("portfolioVideos", 0) + 1
    # "hide:" leaves channels (like your own) off the client list; their videos still show
    hidden = [h.strip().lower() for h in settings.get("hide", "").split(",") if h.strip()]

    def matches(c, h):
        """Does h (an @handle, channel link/ID or channel name) mean channel c?"""
        h = h.strip().lower()
        m = re.search(r"(uc[\w-]{22})", h)
        if m and m.group(1) == c["id"].lower():
            return True
        m = re.search(r"(@[\w.-]+)", h)
        if m and m.group(1) == (c["handle"] or "").lower():
            return True
        return h == c["title"].lower()

    def is_hidden(c):
        return any(matches(c, h) for h in hidden)

    # "review:" lines: a client's message about your editing, shown when you hover their picture
    for r in settings.get("reviews", []):
        found = [c for c in chans.values() if matches(c, r["channel"])]
        if not found:
            print(f"WARNING: review for {r['channel']} has no matching client, skipping", file=sys.stderr)
            continue
        proof = r["proof"]
        if proof and not proof.startswith(("http://", "https://", "/")):
            proof = "/portfolio/reviews/" + proof
        found[0]["review"] = {"from": r["from"], "text": r["text"], "proof": proof}

    all_clients = sorted(chans.values(), key=lambda c: (c["subs"] or 0), reverse=True)
    clients = [c for c in all_clients if not is_hidden(c)]

    avatar = ""
    if settings.get("avatar"):
        a = settings["avatar"]
        if a.startswith("http"):
            avatar = a
        else:
            try:
                c = channel_by_handle(a)
                avatar = c["avatar"] if c else ""
            except Exception as e:
                print(f"WARNING: avatar lookup failed: {e}", file=sys.stderr)
    if not avatar and all_clients:
        avatar = all_clients[0]["avatar"]

    embed_ids = []
    if settings.get("embed"):
        embed_ids = [i for i in (extract_video_id(x) for x in settings["embed"].split(",")) if i in seen]

    # a video listed in two sections only counts once toward total views
    uniq = {v["id"]: v["views"] for s in out_sections for v in s["videos"]}
    return {
        "profile": {"name": settings.get("name", "Bite"), "role": settings.get("role", "Video Editor"),
                    "avatar": avatar},
        "stats": {"clients": len(clients), "videos": len(uniq), "views": sum(uniq.values())},
        "clients": clients,
        "sections": out_sections,
        "embedPicks": embed_ids,
    }


# ---------- number formatting (same rules as the page) ----------

def _trim(txt):
    # 1.50 -> 1.5, 2.00 -> 2, but 500 stays 500
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def fmt_views(n):
    for size, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= size:
            return _trim(f"{n / size:.2f}") + suf
    return str(n)


def fmt_subs(n):
    if n is None:
        return "Hidden"
    for size, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= size:
            v = n / size
            dec = 2 if v < 10 else 1 if v < 100 else 0
            return _trim(f"{v:.{dec}f}") + suf
    return str(n)


# ---------- embed image ----------

def embed_thumbs(data):
    """The 6 thumbnails on the preview: your picks, else each section's #1, then most viewed.
    Long-forms first, since Shorts thumbnails don't fit a 16:9 box well."""
    by_id = {v["id"]: v for s in data["sections"] for v in s["videos"]}
    picks = list(data.get("embedPicks") or [])
    longs = [v for v in by_id.values() if v["type"] == "long"]
    for s in data["sections"]:
        for v in s["videos"]:
            if v["type"] == "long":
                if v["id"] not in picks:
                    picks.append(v["id"])
                break
    for v in sorted(longs, key=lambda v: v["views"], reverse=True):
        if v["id"] not in picks:
            picks.append(v["id"])
    for v in sorted(by_id.values(), key=lambda v: v["views"], reverse=True):
        if v["id"] not in picks:
            picks.append(v["id"])
    return picks[:6]


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def thumb_image(vid):
    from PIL import Image
    for name in ("maxresdefault", "sddefault", "hqdefault"):
        try:
            im = Image.open(io.BytesIO(download(f"https://i.ytimg.com/vi/{vid}/{name}.jpg"))).convert("RGB")
            if name == "maxresdefault" and im.width < 200:  # YouTube's grey "no image" placeholder
                continue
            return im
        except Exception:
            continue
    return None


def avatar_image(url):
    from PIL import Image
    if not url:
        return None
    try:
        return Image.open(io.BytesIO(download(url))).convert("RGBA")
    except Exception:
        return None


def render_embed(data, thumbs, avatars, out_path):
    """Draws the preview at 1910x1000 (Discord's large-image shape, 1.91:1)."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    W, H = 1910, 1000
    # same colors as the website: dark see-through panels on the yellow-to-red bolt background
    PANEL, LINE = (18, 10, 8, 190), (255, 255, 255, 40)
    RED, WHITE, MUTED, YELLOW = (255, 42, 0), (255, 255, 255), (232, 217, 207), (255, 230, 0)

    def nunito(size, weight="ExtraBold"):
        f = ImageFont.truetype(str(FONT_DIR / "Nunito.ttf"), size)
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
        return f

    # the site's 135deg gradient: #ffff00 -> #ff9a00 (45%) -> #ff1a00
    stops = [(0.0, (255, 255, 0)), (0.45, (255, 154, 0)), (1.0, (255, 26, 0))]

    def grad(t):
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                k = (t - t0) / (t1 - t0)
                return tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))
        return stops[-1][1]

    sw, sh = 382, 200  # drawn small, then smoothly scaled up
    small = Image.new("RGB", (sw, sh))
    small.putdata([grad((x / (sw - 1) * W + y / (sh - 1) * H) / (W + H)) for y in range(sh) for x in range(sw)])
    img = small.resize((W, H), Image.BICUBIC).convert("RGBA")

    # lightning bolts tiled over it, like the site (2x size because this image is 2x)
    try:
        bolt = Image.open(ROOT / "bolts.png").convert("RGBA").resize((128, 124), Image.LANCZOS)
        for y in range(0, H, 124):
            for x in range(0, W, 128):
                img.alpha_composite(bolt, (x, y))
    except Exception:
        pass

    # panels: see-through dark boxes drawn on their own layer, then blended in
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    px0, px1 = 52, 808
    cy0, cy1 = 360, 952
    for box in ((px0, 48, px1, 328), (px0, cy0, px1, cy1)):
        sd.rounded_rectangle(box, 28, fill=PANEL, outline=LINE, width=4)
    img.alpha_composite(shade)
    img = img.convert("RGB")

    d = ImageDraw.Draw(img)

    def circle(im, size):
        im = ImageOps.fit(im, (size, size), Image.LANCZOS)
        mask = Image.new("L", (size * 4, size * 4), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
        im.putalpha(mask.resize((size, size), Image.LANCZOS))
        return im

    def rounded(im, size, r):
        im = ImageOps.fit(im.convert("RGB"), size, Image.LANCZOS).convert("RGBA")
        mask = Image.new("L", (size[0] * 2, size[1] * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] * 2 - 1, size[1] * 2 - 1), r * 2, fill=255)
        im.putalpha(mask.resize(size, Image.LANCZOS))
        return im

    def text_w(t, f):
        return d.textlength(t, font=f)

    # --- profile panel ---
    p = data["profile"]
    f_name, f_role, f_stat = nunito(44), nunito(34, "SemiBold"), nunito(33)
    av_size = 92
    group_w = av_size + 24 + max(text_w(p["name"], f_name), text_w(p["role"], f_role))
    gx = int((px0 + px1) / 2 - group_w / 2)
    if avatars.get("_profile"):
        d.ellipse((gx - 4, 98 - 4, gx + av_size + 4, 98 + av_size + 4), fill=WHITE)
        img.paste(circle(avatars["_profile"], av_size), (gx, 98), circle(avatars["_profile"], av_size))
    d.text((gx + av_size + 24, 144), p["name"], font=f_name, fill=WHITE, anchor="ls")
    d.text((gx + av_size + 24, 188), p["role"], font=f_role, fill=MUTED, anchor="ls")

    st = data["stats"]
    parts = [f"{st['clients']} Client{'s' if st['clients'] != 1 else ''}",
             f"{st['videos']} Video{'s' if st['videos'] != 1 else ''}",
             f"{fmt_views(st['views'])} Views"]
    sep = 52
    total = sum(text_w(t, f_stat) for t in parts) + sep * (len(parts) - 1)
    x = (px0 + px1) / 2 - total / 2
    for i, t in enumerate(parts):
        d.text((x, 262), t, font=f_stat, fill=YELLOW if i == 2 else WHITE, anchor="lm")
        x += text_w(t, f_stat)
        if i < len(parts) - 1:
            d.line((x + sep / 2, 244, x + sep / 2, 280), fill=(120, 100, 90), width=3)
            x += sep

    # --- clients panel ---
    d.text(((px0 + px1) / 2, 432), "Some of my previous clients...", font=nunito(33), fill=WHITE, anchor="mm")
    clients = data["clients"][:8]
    tw, th, gap = 148, 162, 32
    per_row = 4
    rows = [clients[i:i + per_row] for i in range(0, len(clients), per_row)]
    block_h = len(rows) * th + (len(rows) - 1) * gap
    top = int(484 + max(0, (cy1 - 40 - 484) - block_h) / 2) if len(rows) <= 1 else 484
    f_sub = nunito(28)
    for r, row in enumerate(rows):
        row_w = len(row) * tw + (len(row) - 1) * gap
        x = int((px0 + px1) / 2 - row_w / 2)
        y = top + r * (th + gap)
        for c in row:
            d.rounded_rectangle((x, y, x + tw, y + th), 16, fill=(40, 28, 22), outline=(110, 90, 80), width=2)
            d.rounded_rectangle((x + 2, y + th - 44, x + tw - 2, y + th - 2), 14, fill=RED)
            d.rectangle((x + 2, y + th - 44, x + tw - 2, y + th - 30), fill=RED)
            av = avatars.get(c["id"])
            size = 88
            ax, ay = x + (tw - size) // 2, y + 16
            d.ellipse((ax - 3, ay - 3, ax + size + 3, ay + size + 3), fill=WHITE)
            if av:
                ci = circle(av, size)
                img.paste(ci, (ax, ay), ci)
            d.text((x + tw / 2, y + th - 23), fmt_subs(c["subs"]), font=f_sub, fill=WHITE, anchor="mm")
            x += tw + gap

    # --- thumbnails, 2 columns x 3 rows ---
    tsize = (496, 279)
    spots = [(834, 48), (1362, 48), (834, 360), (1362, 360), (834, 673), (1362, 673)]
    for (x, y), im in zip(spots, thumbs):
        if im is None:
            d.rounded_rectangle((x, y, x + tsize[0], y + tsize[1]), 16, fill=(42, 28, 20))
            continue
        # dark outline + drop shadow so thumbnails pop off the bright background
        d.rounded_rectangle((x - 2, y + 4, x + tsize[0] + 2, y + tsize[1] + 10), 20, fill=(120, 40, 0))
        d.rounded_rectangle((x - 4, y - 4, x + tsize[0] + 4, y + tsize[1] + 4), 20, fill=(26, 13, 5))
        r = rounded(im, tsize, 16)
        img.paste(r, (x, y), r)

    img.save(out_path, optimize=True)


def make_embed(data, cache):
    pick_ids = embed_thumbs(data)
    shown = {
        "profile": data["profile"],
        "stats": [data["stats"]["clients"], data["stats"]["videos"], fmt_views(data["stats"]["views"])],
        "clients": [[c["id"], c["avatar"], fmt_subs(c["subs"])] for c in data["clients"][:8]],
        "thumbs": pick_ids,
        "v": 2,
    }
    sig = hashlib.sha1(json.dumps(shown, sort_keys=True).encode()).hexdigest()
    if sig == cache.get("embed_sig") and EMBED_FILE.exists():
        print("Embed image unchanged.")
        return sig
    try:
        thumbs = [thumb_image(i) for i in pick_ids]
        avatars = {c["id"]: avatar_image(c["avatar"]) for c in data["clients"][:8]}
        avatars["_profile"] = avatar_image(data["profile"]["avatar"])
        render_embed(data, thumbs, avatars, EMBED_FILE)
        print("Drew portfolio/embed.png")
        return sig
    except Exception as e:
        print(f"WARNING: embed image failed: {e}", file=sys.stderr)
        return cache.get("embed_sig")


def stamp_page(sig):
    """Puts the image's version on the page's preview links (embed.png?v=...).
    Discord and others save a copy of a preview picture by its link, so a new
    link makes them download the new picture instead of showing the old one."""
    page = PAGE_DIR / "index.html"
    if not sig or not page.exists():
        return
    html = page.read_text(encoding="utf-8")
    new = re.sub(r"(/portfolio/embed\.png)(\?v=\w+)?", rf"\g<1>?v={sig[:8]}", html)
    if new != html:
        page.write_text(new, encoding="utf-8")
        print("Updated the preview link on the page.")


def main():
    if not API_KEY:
        sys.exit("ERROR: the YOUTUBE_API_KEY secret is missing. "
                 "Add it under Settings > Secrets and variables > Actions.")
    existing = {}
    if OUT_FILE.exists():
        try:
            existing = json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    try:
        data = build()
    except Exception as e:
        sys.exit(f"ERROR: {e}")

    data["_cache"] = {"embed_sig": make_embed(data, existing.get("_cache", {}))}
    stamp_page(data["_cache"]["embed_sig"])

    def comparable(x):
        return {k: x.get(k) for k in ("profile", "stats", "clients", "sections", "embedPicks", "_cache")}

    if comparable(data) != comparable(existing):
        out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), **data}
        OUT_FILE.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {data['stats']['videos']} videos in {len(data['sections'])} sections.")
    else:
        print("No changes.")


if __name__ == "__main__":
    main()
