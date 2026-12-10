"""
Viral Shorts Niche Finder
-------------------------
For every niche in niches.json (3D animation, Roblox, Minecraft, ...) this finds
the channels whose Shorts are pulling the most views right now, measures each
channel's Shorts views for the last 7 and 30 days, and writes results/latest.json
for the dashboard (index.html).

Runs on GitHub Actions. Needs one secret: YT_API_KEY (YouTube Data API v3).
Only the Python standard library is required; OpenCV is optional and only used
for the "faceless" guess.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = "https://www.googleapis.com/youtube/v3/"


def env_int(name, default):
    v = os.environ.get(name, "").strip()
    return int(v.replace("_", "").replace(",", "")) if v else default


API_KEY = os.environ.get("YT_API_KEY", "").strip()
CANDIDATES = env_int("CANDIDATES", 30)          # channels per niche to measure in full (dashboard shows top 20)
MAX_SHORT_SECONDS = env_int("MAX_SHORT_SECONDS", 180)
QUOTA_BUDGET = env_int("QUOTA_BUDGET", 9500)    # free daily quota is 10,000 units
REGION = os.environ.get("REGION", "").strip()
FACE_CHECK = os.environ.get("FACE_CHECK", "on").strip().lower() != "off"

NOW = datetime.now(timezone.utc)
SINCE_7 = NOW - timedelta(days=7)
SINCE_30 = NOW - timedelta(days=30)
quota_used = 0


class QuotaExhausted(Exception):
    pass


def api(endpoint, cost, **params):
    global quota_used
    if quota_used + cost > QUOTA_BUDGET:
        raise QuotaExhausted()
    params["key"] = API_KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    quota_used += cost
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        if "quotaExceeded" in body or "dailyLimitExceeded" in body:
            raise QuotaExhausted()
        print(f"  ! API error {e.code} on {endpoint}: {body[:300]}", file=sys.stderr)
        return {}
    except Exception as e:  # network hiccup: skip this call
        print(f"  ! {endpoint}: {e}", file=sys.stderr)
        return {}


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 10**9
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def chunks(seq, n=50):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fmt(n):
    n = int(n or 0)
    return f"{n/1e9:.2f}B" if n >= 1e9 else f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.0f}K" if n >= 1e3 else str(n)


def get_videos(ids):
    out = []
    for batch in chunks(ids):
        out += api("videos", 1, part="snippet,statistics,contentDetails", id=",".join(batch), maxResults=50).get("items", [])
    return out


# ------------------------------------------------------------ 1. search each niche
def search_niches(niches):
    """Returns {video_id: niche_id}. First keyword searches 30 days, the rest 7 days."""
    hits = {}
    for n in niches:
        for i, q in enumerate(n["keywords"]):
            since = SINCE_30 if i == 0 else SINCE_7
            params = dict(part="snippet", type="video", videoDuration="short", order="viewCount",
                          maxResults=50, q=q, publishedAfter=since.strftime("%Y-%m-%dT%H:%M:%SZ"))
            if REGION:
                params["regionCode"] = REGION
            for it in api("search", 100, **params).get("items", []):
                hits.setdefault(it["id"]["videoId"], n["id"])
        print(f"  searched {n['name']:<22} quota {quota_used}")
    return hits


# ------------------------------------------------------------ 2. measure a channel
def recent_uploads(playlist):
    ids, token = [], None
    for _ in range(6):  # up to 300 uploads in 30 days
        p = dict(part="contentDetails", playlistId=playlist, maxResults=50)
        if token:
            p["pageToken"] = token
        data = api("playlistItems", 1, **p)
        older = False
        for it in data.get("items", []):
            pub = it["contentDetails"].get("videoPublishedAt")
            if pub and ts(pub) >= SINCE_30:
                ids.append(it["contentDetails"]["videoId"])
            elif pub:
                older = True
        token = data.get("nextPageToken")
        if older or not token:
            break
    return ids


_cascade = None


def frame_has_face(url):
    global _cascade
    try:
        import cv2
        import numpy as np
        if _cascade is None:
            _cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        with urllib.request.urlopen(url, timeout=15) as r:
            img = cv2.imdecode(np.frombuffer(r.read(), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return None
        side = max(24, int(min(img.shape[:2]) * 0.12))
        return len(_cascade.detectMultiScale(img, scaleFactor=1.1, minNeighbors=7, minSize=(side, side))) > 0
    except Exception as e:
        global _face_err
        if not _face_err:
            _face_err = True
            print(f"  ! face check failed: {type(e).__name__}: {e}", flush=True)
        return None


_face_err = False


def faceless(short_ids):
    if not FACE_CHECK:
        return "Not checked"
    seen = faces = 0
    for vid in short_ids[:2]:
        for f in ("hq1", "hq2", "hqdefault"):
            r = frame_has_face(f"https://i.ytimg.com/vi/{vid}/{f}.jpg")
            if r is not None:
                seen += 1
                faces += r
    if not seen:
        return "Not checked"
    ratio = faces / seen
    return "Faceless" if ratio <= 0.15 else "Has face" if ratio >= 0.4 else "Unclear"


STOP = set("""the and for with you your this that are was from how what why who not but all new vs shorts short youtube video
viral trending fyp foryou subscribe like comment part episode ke ki ka hai se ko me mein aur""".split())


def keywords(videos, n=6):
    c = Counter()
    for v in videos:
        text = v["snippet"].get("title", "") + " " + " ".join(v["snippet"].get("tags", [])[:15])
        for w in re.findall(r"[#\w']+", text.lower()):
            w = w.strip("#'")
            if len(w) > 2 and w not in STOP and not w.isdigit():
                c[w] += 1
    return [w for w, _ in c.most_common(n)]


def measure(c):
    uploads = c.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not uploads:
        return None
    shorts = [v for v in get_videos(recent_uploads(uploads))
              if seconds(v["contentDetails"].get("duration")) <= MAX_SHORT_SECONDS]
    if not shorts:
        return None
    for v in shorts:
        v["_views"] = int(v.get("statistics", {}).get("viewCount", 0))
        v["_week"] = ts(v["snippet"]["publishedAt"]) >= SINCE_7
    shorts.sort(key=lambda v: v["_views"], reverse=True)
    week = [v for v in shorts if v["_week"]]
    sn, st = c["snippet"], c.get("statistics", {})
    th = sn.get("thumbnails", {})
    return {
        "channel": sn["title"],
        "handle": sn.get("customUrl", ""),
        "avatar": (th.get("medium") or th.get("high") or th.get("default") or {}).get("url", ""),
        "channel_url": f"https://www.youtube.com/channel/{c['id']}",
        "channel_created": sn["publishedAt"][:10],
        "channel_age_days": (NOW - ts(sn["publishedAt"])).days,
        "subscribers": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)),
        "channel_total_views": int(st.get("viewCount", 0)),
        "views_7d": sum(v["_views"] for v in week),
        "views_30d": sum(v["_views"] for v in shorts),
        "shorts_7d": len(week),
        "shorts_30d": len(shorts),
        "best_7d": week[0]["_views"] if week else 0,
        "best_30d": shorts[0]["_views"],
        "faceless": faceless([v["id"] for v in shorts]),
        "keywords": keywords(shorts[:15]),
        "top_shorts": [{"title": v["snippet"]["title"], "id": v["id"], "views": v["_views"],
                        "published": v["snippet"]["publishedAt"][:10], "week": v["_week"],
                        "url": f"https://www.youtube.com/shorts/{v['id']}",
                        "thumb": f"https://i.ytimg.com/vi/{v['id']}/hqdefault.jpg"} for v in shorts[:8]],
    }


# ------------------------------------------------------------ main
def main():
    if not API_KEY:
        sys.exit("YT_API_KEY is missing. Add it under Settings -> Secrets and variables -> Actions.")
    niches = json.loads((ROOT / "niches.json").read_text(encoding="utf-8"))
    out = {n["id"]: {"id": n["id"], "name": n["name"], "keywords": n["keywords"], "channels": []} for n in niches}
    partial = False
    try:
        hits = search_niches(niches)
        print(f"{len(hits)} Shorts found across {len(niches)} niches")

        # views of the searched Shorts -> which niche each channel belongs to, and who to measure
        score = defaultdict(Counter)  # channel -> niche -> views
        for v in get_videos(hits):
            if seconds(v["contentDetails"].get("duration")) <= MAX_SHORT_SECONDS:
                score[v["snippet"]["channelId"]][hits[v["id"]]] += int(v.get("statistics", {}).get("viewCount", 0))
        per_niche = defaultdict(list)
        for ch, by_niche in score.items():
            nid, views = by_niche.most_common(1)[0]
            per_niche[nid].append((views, ch))
        todo = {nid: [ch for _, ch in sorted(lst, reverse=True)[:CANDIDATES]] for nid, lst in per_niche.items()}

        info = {}
        for batch in chunks([c for lst in todo.values() for c in lst]):
            for c in api("channels", 1, part="snippet,statistics,contentDetails", id=",".join(batch), maxResults=50).get("items", []):
                info[c["id"]] = c
        print(f"Measuring {len(info)} channels")

        # measure round-robin so every niche gets filled even if quota runs out
        queues = {nid: list(lst) for nid, lst in todo.items()}
        while any(queues.values()):
            for nid, q in queues.items():
                if q:
                    ch = q.pop(0)
                    if ch in info:
                        m = measure(info[ch])
                        if m:
                            out[nid]["channels"].append(m)
    except QuotaExhausted:
        partial = True
        print("Quota budget reached; saving what was measured")

    for n in out.values():
        n["channels"].sort(key=lambda c: c["views_7d"], reverse=True)
        n["views_7d"] = sum(c["views_7d"] for c in n["channels"][:20])
        n["views_30d"] = sum(c["views_30d"] for c in n["channels"][:20])
    result = {
        "meta": {"run_at": NOW.isoformat(timespec="seconds"), "quota_used": quota_used, "partial": partial,
                 "region": REGION or "worldwide", "candidates_per_niche": CANDIDATES,
                 "note": "views_7d / views_30d = current views of the Shorts the channel uploaded in that window"},
        "niches": sorted(out.values(), key=lambda n: n["views_7d"], reverse=True),
    }
    write(result)
    print(f"Done. Quota used ~{quota_used}" + (" (partial)" if partial else ""))


def write(result):
    out = ROOT / "results"
    (out / "history").mkdir(parents=True, exist_ok=True)
    stamp = NOW.strftime("%Y-%m-%d")
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    (out / "latest.json").write_text(text, encoding="utf-8")
    (out / "history" / f"{stamp}.json").write_text(text, encoding="utf-8")
    dates = sorted((p.stem for p in (out / "history").glob("*.json")), reverse=True)
    (out / "index.json").write_text(json.dumps({"dates": dates}), encoding="utf-8")

    md = [f"# Shorts niches — {stamp}", "", "Open `index.html` (the dashboard) for thumbnails and filters.", "",
          "| Niche | Top-20 views (7d) | Top-20 views (30d) | #1 channel |", "|---|---:|---:|---|"]
    for n in result["niches"]:
        top = n["channels"][0] if n["channels"] else None
        md.append(f"| {n['name']} | {fmt(n['views_7d'])} | {fmt(n['views_30d'])} | "
                  + (f"[{top['channel'].replace('|', '/')}]({top['channel_url']}) ({fmt(top['views_7d'])})" if top else "–") + " |")
    if result["meta"]["partial"]:
        md += ["", "_Stopped early on API quota: some niches are only partly measured._"]
    (out / "latest.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
