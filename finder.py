"""
Viral Shorts Niche Finder
-------------------------
Keeps a growing pool of channels for every niche in niches.json and measures each
channel's Shorts views for the last 7 and 30 days. Writes results/latest.json
for the dashboard (index.html).

Every run:
  1. Discovery: searches the next few keywords of each niche (they rotate, so all
     keywords get searched over a few days) for the most-viewed Shorts of the
     last 30 days (first keyword: last 7 days). New channels join the pool.
  2. Measuring: new channels first, then the pool, longest-unmeasured first,
     until the API quota budget is used.
  3. The pool keeps the best MAX_POOL channels per niche, so it grows day by day.

Runs on GitHub Actions. Needs one secret: YT_API_KEY (YouTube Data API v3).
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
OUT = ROOT / "results"
API = "https://www.googleapis.com/youtube/v3/"


def env_int(name, default):
    v = os.environ.get(name, "").strip()
    return int(v.replace("_", "").replace(",", "")) if v else default


API_KEY = os.environ.get("YT_API_KEY", "").strip()
ONLY = {x.strip() for x in os.environ.get("ONLY", "").split(",") if x.strip()}    # e.g. "anime,roblox"
RESET = {x.strip() for x in os.environ.get("RESET", "").split(",") if x.strip()}  # niches whose old pool is cleared
KEYWORDS_PER_RUN = env_int("KEYWORDS_PER_RUN", 2)  # keywords searched per niche per run (rotating)
PAGES = env_int("PAGES", 1)                        # 50 results per page, 100 quota units per page
NEW_PER_NICHE = env_int("NEW_PER_NICHE", 40)       # new channels measured per niche per run
MAX_POOL = env_int("MAX_POOL", 120)                # channels kept per niche
QUOTA_BUDGET = env_int("QUOTA_BUDGET", 9500)       # free daily quota is 10,000 units
DISCOVERY_SHARE = 0.55                             # part of the budget for searching
MAX_SHORT_SECONDS = env_int("MAX_SHORT_SECONDS", 180)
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
        print(f"  ! API error {e.code} on {endpoint}: {body[:300]}", file=sys.stderr, flush=True)
        return {}
    except Exception as e:
        print(f"  ! {endpoint}: {e}", file=sys.stderr, flush=True)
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


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


# ------------------------------------------------------------ discovery
def discover(niches, cursor):
    """Searches the next KEYWORDS_PER_RUN keywords of each niche. Returns {video_id: niche_id}."""
    hits = {}
    for n in niches:
        kws = n["keywords"]
        start = cursor.get(n["id"], 0) % len(kws)
        picked = [kws[(start + i) % len(kws)] for i in range(min(KEYWORDS_PER_RUN, len(kws)))]
        for j, q in enumerate(picked):
            since = SINCE_7 if j == 0 else SINCE_30
            token = None
            for _ in range(PAGES):
                if quota_used + 100 > QUOTA_BUDGET * DISCOVERY_SHARE:
                    return hits
                p = dict(part="snippet", type="video", videoDuration="short", order="viewCount", maxResults=50,
                         q=q, publishedAfter=since.strftime("%Y-%m-%dT%H:%M:%SZ"))
                if REGION:
                    p["regionCode"] = REGION
                if token:
                    p["pageToken"] = token
                data = api("search", 100, **p)
                for it in data.get("items", []):
                    hits.setdefault(it["id"]["videoId"], n["id"])
                token = data.get("nextPageToken")
                if not token:
                    break
        cursor[n["id"]] = (start + len(picked)) % len(kws)
        print(f"  searched {n['name']:<22} {picked}  quota {quota_used}", flush=True)
    return hits


# ------------------------------------------------------------ measuring
def recent_uploads(playlist):
    ids, token = [], None
    for _ in range(6):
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
_face_err = False


def frame_has_face(url):
    global _cascade, _face_err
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
        if not _face_err:
            _face_err = True
            print(f"  ! face check failed: {type(e).__name__}: {e}", flush=True)
        return None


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


def measure(c, old=None):
    uploads = c.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not uploads:
        return None
    shorts = [v for v in get_videos(recent_uploads(uploads))
              if seconds(v["contentDetails"].get("duration")) <= MAX_SHORT_SECONDS]
    for v in shorts:
        v["_views"] = int(v.get("statistics", {}).get("viewCount", 0))
        v["_week"] = ts(v["snippet"]["publishedAt"]) >= SINCE_7
    shorts.sort(key=lambda v: v["_views"], reverse=True)
    week = [v for v in shorts if v["_week"]]
    sn, st = c["snippet"], c.get("statistics", {})
    th = sn.get("thumbnails", {})
    face = old.get("faceless") if old and old.get("faceless") not in (None, "Not checked") else faceless([v["id"] for v in shorts])
    # keep the strongest Shorts of each window so both filters have thumbnails
    tops = (week[:6] + [v for v in shorts if not v["_week"]][:6])
    tops.sort(key=lambda v: v["_views"], reverse=True)
    return {
        "id": c["id"],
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
        "best_30d": shorts[0]["_views"] if shorts else 0,
        "faceless": face,
        "keywords": keywords(shorts[:15]),
        "measured_at": NOW.isoformat(timespec="seconds"),
        "top_shorts": [{"title": v["snippet"]["title"], "id": v["id"], "views": v["_views"],
                        "published": v["snippet"]["publishedAt"][:10], "week": v["_week"],
                        "url": f"https://www.youtube.com/shorts/{v['id']}",
                        "thumb": f"https://i.ytimg.com/vi/{v['id']}/hqdefault.jpg"} for v in tops[:10]],
    }


def cid_of(ch):
    if ch.get("id"):
        return ch["id"]
    m = re.search(r"/channel/([\w-]+)", ch.get("channel_url", ""))
    return m.group(1) if m else None


# ------------------------------------------------------------ main
def main():
    if not API_KEY:
        sys.exit("YT_API_KEY is missing. Add it under Settings -> Secrets and variables -> Actions.")
    niches = json.loads((ROOT / "niches.json").read_text(encoding="utf-8"))
    active = [n for n in niches if not ONLY or n["id"] in ONLY]
    prev = load_json(OUT / "latest.json", {"niches": []})
    state = load_json(OUT / "state.json", {"cursor": {}})

    # pool from earlier runs: channel id -> (niche id, data)
    pool = {}
    for n in prev.get("niches", []):
        for ch in n.get("channels", []):
            cid = cid_of(ch)
            if cid and cid not in pool:
                pool[cid] = (n["id"], ch)
    pool = {k: v for k, v in pool.items() if v[0] not in RESET}
    print(f"Pool from earlier runs: {len(pool)} channels; active niches: {[n['id'] for n in active]}", flush=True)

    partial = False
    new_by_niche = defaultdict(list)
    try:
        hits = discover(active, state["cursor"])
        score = defaultdict(Counter)
        for v in get_videos(hits):
            if seconds(v["contentDetails"].get("duration")) <= MAX_SHORT_SECONDS:
                score[v["snippet"]["channelId"]][hits[v["id"]]] += int(v.get("statistics", {}).get("viewCount", 0))
        for ch, by in score.items():
            if ch not in pool:
                nid, views = by.most_common(1)[0]
                new_by_niche[nid].append((views, ch))
        for nid in new_by_niche:
            new_by_niche[nid] = [c for _, c in sorted(new_by_niche[nid], reverse=True)[:NEW_PER_NICHE]]
        print(f"Search found {len(hits)} Shorts; new channels: {sum(map(len, new_by_niche.values()))}", flush=True)

        # measuring order: new channels (round-robin over niches), then pool, oldest measurement first
        order, queues = [], {k: list(v) for k, v in new_by_niche.items()}
        while any(queues.values()):
            for nid, q in queues.items():
                if q:
                    order.append((q.pop(0), nid))
        active_ids = {n["id"] for n in active}
        olds = [(cid, nid) for cid, (nid, ch) in pool.items() if nid in active_ids]
        olds.sort(key=lambda x: (pool[x[0]][1].get("measured_at", ""), -(pool[x[0]][1].get("views_30d") or 0)))
        order += olds

        info = {}
        for batch in chunks([cid for cid, _ in order]):
            for c in api("channels", 1, part="snippet,statistics,contentDetails", id=",".join(batch), maxResults=50).get("items", []):
                info[c["id"]] = c
        print(f"Measuring up to {len(order)} channels", flush=True)
        done = 0
        for cid, nid in order:
            if cid not in info:
                continue
            m = measure(info[cid], pool.get(cid, (None, None))[1])
            if m:
                pool[cid] = (pool.get(cid, (nid, None))[0], m)
            done += 1
            if done % 100 == 0:
                print(f"  measured {done}  quota {quota_used}", flush=True)
    except QuotaExhausted:
        partial = True
        print("Quota budget reached; channels not re-measured keep their last numbers", flush=True)

    # build output: every niche keeps its best MAX_POOL channels
    by_niche = defaultdict(list)
    for cid, (nid, ch) in pool.items():
        if ch and ch.get("views_30d", 0) > 0:
            by_niche[nid].append(ch)
    out_niches = []
    for n in niches:
        chans = sorted(by_niche.get(n["id"], []), key=lambda c: c.get("views_30d", 0), reverse=True)[:MAX_POOL]
        chans.sort(key=lambda c: c.get("views_7d", 0), reverse=True)
        out_niches.append({"id": n["id"], "name": n["name"], "keywords": n["keywords"], "channels": chans,
                           "views_7d": sum(c["views_7d"] for c in chans[:20]),
                           "views_30d": sum(c["views_30d"] for c in sorted(chans, key=lambda c: -c["views_30d"])[:20])})
    out_niches.sort(key=lambda n: n["views_7d"], reverse=True)
    result = {"meta": {"run_at": NOW.isoformat(timespec="seconds"), "quota_used": quota_used, "partial": partial,
                       "region": REGION or "worldwide", "channels": sum(len(n["channels"]) for n in out_niches),
                       "note": "views_7d / views_30d = current views of the Shorts the channel uploaded in that window"},
              "niches": out_niches}
    write(result, state)
    print(f"Done. {result['meta']['channels']} channels in the pool. Quota used ~{quota_used}" + (" (partial)" if partial else ""), flush=True)


def write(result, state):
    (OUT / "history").mkdir(parents=True, exist_ok=True)
    stamp = NOW.strftime("%Y-%m-%d")
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    (OUT / "latest.json").write_text(text, encoding="utf-8")
    (OUT / "history" / f"{stamp}.json").write_text(text, encoding="utf-8")
    (OUT / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")
    dates = sorted((p.stem for p in (OUT / "history").glob("*.json")), reverse=True)
    (OUT / "index.json").write_text(json.dumps({"dates": dates}), encoding="utf-8")

    md = [f"# Shorts niches — {stamp}", "", "Open the dashboard for thumbnails and filters.", "",
          "| Niche | Channels | 10M+ (7d) | 50M+ (7d) | 50M+ (30d) | 100M+ (30d) | #1 this week |", "|---|---:|---:|---:|---:|---:|---|"]
    for n in result["niches"]:
        ch = n["channels"]
        c = lambda k, m: sum(x[k] >= m for x in ch)
        top = ch[0] if ch else None
        md.append(f"| {n['name']} | {len(ch)} | {c('views_7d', 1e7)} | {c('views_7d', 5e7)} | {c('views_30d', 5e7)} | {c('views_30d', 1e8)} | "
                  + (f"[{top['channel'].replace('|', '/')}]({top['channel_url']}) {fmt(top['views_7d'])}" if top else "–") + " |")
    (OUT / "latest.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
