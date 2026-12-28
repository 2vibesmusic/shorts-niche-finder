"""
YouTube Niche Finder
--------------------
Keeps a growing pool of channels for every niche in niches.json, measures their
Shorts and long-form views, and tracks their growth day by day. Writes
results/latest.json for the dashboard (index.html).

Every run:
  1. Discovery: searches YouTube for new channels: channels by the time they were
     made (AGES) and long-form videos, both for the USA; worldwide Shorts keywords;
     the next country of countries.json in its own language; and a few rising topics
     that are not a niche yet ("Discovered"). Niches marked "long" in niches.json get
     only the first two.
  2. Snapshot: total views and subscribers of every channel. The difference between
     snapshots is the real growth (results/track.json).
  3. Measuring: views of the videos uploaded in the last 7 and 28 days.
  4. Year scan: some channels a day get their last 12 months read (3 months, 1 year,
     evergreen). Long-form channels with up to 1,000 uploads are read from their first
     video once, to see how long they took to take off.

YouTube gives three separate free daily quotas and each is budgeted on its own:
100 searches, 10,000 video-stats calls, 10,000 units for everything else.

Runs on GitHub Actions. Needs one secret: YT_API_KEY (YouTube Data API v3).
`python finder.py --rebuild` recalculates results from saved data without the API.
"""

import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
OUT = Path(os.environ.get("RESULTS_DIR", "").strip() or ROOT / "results")
API = "https://www.googleapis.com/youtube/v3/"


def env_int(name, default):
    v = os.environ.get(name, "").strip()
    return int(v.replace("_", "").replace(",", "")) if v else default


API_KEY = os.environ.get("YT_API_KEY", "").strip()
ONLY = {x.strip() for x in os.environ.get("ONLY", "").split(",") if x.strip()}    # e.g. "anime,roblox"
RESET = {x.strip() for x in os.environ.get("RESET", "").split(",") if x.strip()}  # niches whose old pool is cleared
KEYWORDS_PER_RUN = env_int("KEYWORDS_PER_RUN", 1)  # worldwide Shorts keywords per niche per run (rotating)
LONG_PER_RUN = env_int("LONG_PER_RUN", 0)          # the same for long-form
LAND_LONG_PER_RUN = env_int("LAND_LONG_PER_RUN", 20)  # long-form searches in LONG_LAND, "long" niches first
AGED_PER_RUN = env_int("AGED_PER_RUN", 36)         # searches for channels made in one of the AGES periods, in LONG_LAND
AGED_FIRST = env_int("AGED_FIRST", 3)              # the first runs use nearly all searches for this, to fill every niche and age
LONG_LAND = os.environ.get("LONG_LAND", "").strip() or "US"
COUNTRIES_PER_RUN = env_int("COUNTRIES_PER_RUN", 1)
EXPLORE_PER_RUN = env_int("EXPLORE_PER_RUN", 3)    # rising topics searched per run
NEW_PER_NICHE = env_int("NEW_PER_NICHE", 40)       # new channels measured per niche per run, from video and from channel searches each
MAX_POOL = env_int("MAX_POOL", 120)                # channels kept per niche by Shorts views ...
MAX_LONG = env_int("MAX_LONG", 25)                 # ... plus the best by long-form views in each of the AGES ...
MAX_LAND = env_int("MAX_LAND", 25)                 # ... and as many again that are from LONG_LAND or set no country ...
MAX_YOUNG = env_int("MAX_YOUNG", 30)               # ... plus the best channels under 6 months old
YEAR_SCANS = env_int("YEAR_SCANS", 300)            # channels whose last 12 months are read per run
YEAR_PAGES = env_int("YEAR_PAGES", 10)             # 50 uploads per page
LIFE_PAGES = env_int("LIFE_PAGES", 20)             # pages read once to see how a long-form channel took off
LONG_MIN = 20_000                                  # long-form views in 28 days that make a channel count as long-form
TAKE_OFF = 100_000                                 # long-form views from 30 days of uploads = the channel took off
MAX_SHORT_SECONDS = env_int("MAX_SHORT_SECONDS", 180)
WORKERS = env_int("WORKERS", 8)
REGION = os.environ.get("REGION", "").strip()
FACE_CHECK = os.environ.get("FACE_CHECK", "on").strip().lower() != "off"
BUDGET = {"search": env_int("SEARCH_BUDGET", 95), "stats": env_int("STATS_BUDGET", 9500), "main": env_int("QUOTA_BUDGET", 9500)}

AGES = ((0, 183), (183, 548), (548, 1278), (1278, 2556), (2556, 10**6))    # days, the same periods as in index.html

NOW = datetime.now(timezone.utc)
TODAY = NOW.timestamp() / 86400                    # days since 1970, used in track.json
used = Counter()
exhausted = set()
_lock = threading.Lock()
_next_stats = 0.0


class QuotaExhausted(Exception):
    pass


def spend(bucket, cost):
    """Books quota, and keeps stats calls under YouTube's 600 per minute."""
    global _next_stats
    with _lock:
        if bucket in exhausted or used[bucket] + cost > BUDGET[bucket]:
            exhausted.add(bucket)
            raise QuotaExhausted(bucket)
        used[bucket] += cost
        if bucket != "stats":
            return
        wait = max(0.0, _next_stats - time.monotonic())
        _next_stats = time.monotonic() + wait + 0.12
    time.sleep(wait)


def api(endpoint, bucket="main", **params):
    """Returns the JSON answer, or None when the call failed (so callers keep their old numbers)."""
    params["key"] = API_KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        spend(bucket, 1)
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            if "quotaExceeded" in body or "dailyLimitExceeded" in body:
                with _lock:
                    exhausted.add(bucket)
                raise QuotaExhausted(bucket)
            if (e.code >= 500 or e.code == 429 or "rateLimitExceeded" in body) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            if "playlistNotFound" not in body:
                print(f"  ! API error {e.code} on {endpoint}: {body[:300]}", file=sys.stderr, flush=True)
            return None
        except Exception as e:
            if attempt == 2:
                print(f"  ! {endpoint}: {type(e).__name__}", file=sys.stderr, flush=True)
                return None
            time.sleep(2)


def pmap(fn, items):
    """Runs fn over items in parallel. An item that hits the quota limit gives None."""
    def safe(x):
        try:
            return fn(x)
        except QuotaExhausted:
            return None
    with ThreadPoolExecutor(WORKERS) as ex:
        return list(ex.map(safe, items))


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def day(s):
    return ts(s).timestamp() / 86400


def seconds(d):
    """Reads both YouTube formats: PT1M3S and 63s."""
    if re.fullmatch(r"[\d.]+s", d or ""):
        return float(d[:-1])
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


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


_batch_ok = True


def video_stats(ids):
    """{video id: (views, seconds)} for any number of videos."""
    def one(batch):
        global _batch_ok
        if _batch_ok:
            try:
                r = api("videos:batchGetStats", "stats", part="id,statistics,contentDetails", id=",".join(batch))
                if r is not None:
                    return r.get("items", [])
                if _batch_ok:
                    print("  ! batchGetStats failed, using videos.list instead", flush=True)
                _batch_ok = False
            except QuotaExhausted:
                pass
        r = api("videos", part="statistics,contentDetails", id=",".join(batch), maxResults=50)
        return None if r is None else r.get("items", [])
    out, complete = {}, True
    for items in pmap(one, chunks(dict.fromkeys(ids))):
        if items is None:
            complete = False
            continue
        for v in items:
            out[v["id"]] = (int(v.get("statistics", {}).get("viewCount", 0)), seconds(v.get("contentDetails", {}).get("duration")))
    return out, complete


def video_texts(ids):
    """{video id: snippet} (titles and tags)."""
    out = {}
    for r in pmap(lambda b: api("videos", part="snippet", id=",".join(b), maxResults=50), chunks(dict.fromkeys(ids))):
        for v in (r or {}).get("items", []):
            out[v["id"]] = v["snippet"]
    return out


# ------------------------------------------------------------ discovery
def plan_searches(niches, state, topics):
    """The searches of this run: (niche id, query, 'short' | 'medium' | 'long', days back, region, language, order).
    Searches for channels have 'channel' as their length and (youngest, oldest) in days instead of days back."""
    cur, plan = state["cursor"], []

    def take(key, kws, n):
        start = cur.get(key, 0) % len(kws)
        cur[key] = (start + n) % len(kws)
        return [kws[(start + i) % len(kws)] for i in range(min(n, len(kws)))]

    turn = state["long_turn"] = state.get("long_turn", 0) + 1
    every = niches
    long_only, niches = [n for n in niches if n.get("long")], [n for n in niches if not n.get("long")]
    for n in niches:
        for j, q in enumerate(take(n["id"], n["keywords"], KEYWORDS_PER_RUN)):
            plan.append((n["id"], q, "short", 7 if (turn + j) % 2 else 30, REGION, "", "viewCount"))
    for n in niches:
        for j, q in enumerate(take("long:" + n["id"], n["keywords"], LONG_PER_RUN)):
            plan.append((n["id"], q, "medium" if (turn + j) % 2 else "long", 30, REGION, "", "viewCount"))

    room = max(0, LAND_LONG_PER_RUN - len(long_only))
    for j, n in enumerate(long_only[:LAND_LONG_PER_RUN] + (take("land-long", niches, room) if niches else [])):
        q = take("land:" + n["id"], n["keywords"], 1)[0]
        plan.append((n["id"], q, "medium" if (turn + j) % 2 else "long", 30, LONG_LAND, "en" if LONG_LAND == "US" else "", "relevance"))

    pairs = [(n, a) for a in AGES[:4] for n in every]
    runs = state["aged_runs"] = state.get("aged_runs", 0) + 1
    count = max(0, BUDGET["search"] - LAND_LONG_PER_RUN) if runs <= AGED_FIRST else AGED_PER_RUN
    aged = [(n["id"], take("aged:" + n["id"], n["keywords"], 1)[0], "channel", a, LONG_LAND, "en" if LONG_LAND == "US" else "", "viewCount")
            for n, a in take("aged", pairs, count)]
    if runs <= AGED_FIRST:
        return [p for p in plan if p[6] == "relevance"] + aged
    plan += aged

    geo = load_json(ROOT / "countries.json", {})
    lands = geo.get("countries", [])
    for _ in range(COUNTRIES_PER_RUN if lands else 0):
        c = state.get("country_turn", 0)
        state["country_turn"] = c + 1
        land, lap = lands[c % len(lands)], c // len(lands)
        local = geo.get("local", {}).get(land["lang"], {})
        for i, n in enumerate(niches):
            q = local.get(n["id"]) or n["keywords"][(lap + i) % len(n["keywords"])]
            plan.append((n["id"], q, "short" if (c + lap) % 2 == 0 else "medium", 30, land["code"], land["lang"], "viewCount"))

    seen = state.setdefault("explored", {})
    for k in [k for k, d in seen.items() if TODAY - d > 21]:
        del seen[k]
    if not ONLY:
        for t in [t for t in topics if not t["known"] and t["term"] not in seen][:EXPLORE_PER_RUN]:
            seen[t["term"]] = round(TODAY, 1)
            plan.append(("discovered", t["term"], "short", 30, REGION, "", "viewCount"))
    return plan


def discover(plan):
    """Runs the searches. Returns two {channel id: Counter}: niche id -> views of the videos that surfaced,
    and niche id -> hits of the channel searches."""
    iso = lambda back: (NOW - timedelta(days=back)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def one(p):
        nid, q, length, back, region, lang, order = p
        a = dict(part="snippet", order=order, maxResults=50, q=q)
        if length == "channel":
            a.update(type="channel", publishedAfter=iso(back[1]), publishedBefore=iso(back[0]))
        else:
            a.update(type="video", videoDuration=length, publishedAfter=iso(back))
        if region:
            a["regionCode"] = region
        if lang:
            a["relevanceLanguage"] = lang
        return (api("search", "search", **a) or {}).get("items", [])
    hits, made = {}, defaultdict(Counter)
    for p, items in zip(plan, pmap(one, plan)):
        for it in items or []:
            if p[2] == "channel":
                made[it["snippet"]["channelId"]][p[0]] += 1
            elif it.get("id", {}).get("videoId"):
                hits.setdefault(it["id"]["videoId"], (p[0], it["snippet"]["channelId"]))
    stats, _ = video_stats(hits)
    score = defaultdict(Counter)
    for vid, (nid, cid) in hits.items():
        score[cid][nid] += stats.get(vid, (0, 0))[0]
    print(f"{used['search']} searches found {len(hits)} videos from {len(score)} channels, and {len(made)} channels by age", flush=True)
    return score, made


def pick_new(score, made, pool, info):
    """The new channels to measure, one niche after the other: [(channel id, niche id)]."""
    queues = {}
    for cid, by in score.items():
        if cid not in pool and cid in info:
            nid, views = by.most_common(1)[0]
            queues.setdefault(nid, ([], []))[0].append((views, cid))
    for cid, by in made.items():
        if cid not in pool and cid in info and cid not in score:
            b = base_info(info[cid])
            if b["channel_total_views"] >= 50_000:         # most channels a search returns never got going
                age = max(30, TODAY - day(info[cid]["snippet"]["publishedAt"]))
                queues.setdefault(by.most_common(1)[0][0], ([], []))[1].append((b["channel_total_views"] / age, cid))
    # channels found by age first, then the ones found through their videos
    lines = {nid: [c for q in (m, v) for _, c in sorted(q, reverse=True)[:NEW_PER_NICHE]] for nid, (v, m) in queues.items()}
    order = []
    while any(lines.values()):
        order += [(q.pop(0), nid) for nid, q in lines.items() if q]
    return order


# ------------------------------------------------------------ growth tracking
def backfill_track():
    """First run only: builds the growth history from the daily reports that already exist."""
    track = defaultdict(dict)
    for f in sorted((OUT / "history").glob("*.json")):
        for n in load_json(f, {}).get("niches", []):
            for c in n["channels"]:
                cid = cid_of(c)
                if cid and c.get("measured_at") and c.get("channel_total_views"):
                    track[cid][round(day(c["measured_at"]), 2)] = (c["channel_total_views"], c.get("subscribers"))
    return {k: [[d, *v] for d, v in sorted(p.items())] for k, p in track.items()}


def thin(points):
    """Every snapshot of the last 35 days, then one a week for up to 400 days."""
    keep, week = [], None
    for p in points:
        age = TODAY - p[0]
        if age > 400:
            continue
        if age > 35:
            if int(p[0] // 7) == week:
                continue
            week = int(p[0] // 7)
        keep.append(p)
    return keep


def value_at(points, d, i=1):
    """Total views (i=1) or subscribers (i=2) on day d, read between the two nearest snapshots."""
    pts = [p for p in points if p[i] is not None]
    if pts and abs(d - pts[0][0]) < 0.02:
        return pts[0][i]
    for a, b in zip(pts, pts[1:]):
        if a[0] <= d <= b[0]:
            return a[i] + (b[i] - a[i]) * (d - a[0]) / ((b[0] - a[0]) or 1)
    return None


def growth(points):
    """Views and subscribers really gained, from the snapshots. None when there is under a week of them."""
    if len(points) < 2 or points[-1][0] - points[0][0] < 6.5:
        return None
    end, span = points[-1][0], points[-1][0] - points[0][0]
    now = points[-1][1]
    w = min(7, span)
    start = value_at(points, end - w)
    g = {"days": round(span, 1), "g7": round((now - start) * 7 / w)}
    prev = min(7, span - 7)
    if prev >= 4:                                  # the week before, scaled to 7 days when it is shorter
        g["gp"] = round((start - value_at(points, end - 7 - prev)) * 7 / prev)
    if span >= 27.5:
        g["g28"] = round(now - value_at(points, end - min(28, span)))
    for key, days in (("s7", w), ("s28", 28)):
        v = value_at(points, end - days, 2) if span >= days else None
        if v is not None and points[-1][2] is not None:
            g[key] = round(points[-1][2] - v)
    n = min(28, int(span))
    vals = [value_at(points, end - i) for i in range(n, 0, -1)] + [now]
    g["spark"] = [max(0, round(b - a)) for a, b in zip(vals, vals[1:])]
    return g


# ------------------------------------------------------------ measuring
def uploads_since(c, days, pages):
    """[(video id, day published)] newest first, and whether the whole period was read. None if YouTube did not answer."""
    playlist = c.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not playlist:
        return None
    out, token = [], None
    for _ in range(pages):
        p = dict(part="contentDetails", playlistId=playlist, maxResults=50)
        if token:
            p["pageToken"] = token
        data = api("playlistItems", **p)
        if data is None:
            return None
        older = False
        for it in data.get("items", []):
            pub = it["contentDetails"].get("videoPublishedAt")
            if pub and TODAY - day(pub) <= days:
                out.append((it["contentDetails"]["videoId"], day(pub)))
            elif pub:
                older = True
        token = data.get("nextPageToken")
        if older or not token:
            return out, True
    return out, False


_faces = threading.local()                         # OpenCV detectors must not be shared between threads
_face_err = False


def frame_has_face(url):
    global _face_err
    try:
        import cv2
        import numpy as np
        if not hasattr(_faces, "cascade"):
            _faces.cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        with urllib.request.urlopen(url, timeout=15) as r:
            img = cv2.imdecode(np.frombuffer(r.read(), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return None
        side = max(24, int(min(img.shape[:2]) * 0.12))
        return len(_faces.cascade.detectMultiScale(img, scaleFactor=1.1, minNeighbors=7, minSize=(side, side))) > 0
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
viral trending fyp foryou subscribe like comment part episode ke ki ka hai se ko me mein aur his her she him they them when
can will has had have its it's get got out just only too very more most then than into over after before best good real big
que por para los las una com como mais uma não der die das und ist ini yang dan dengan anh les des est pour""".split())
JUNK = re.compile(r"shorts?|viral|trend|fyp|foryou|youtube|subscri|explore|reels?$|tiktok|instagram|^(video|videos|feed|new|usa|india|love|fun|funny|comedy|"
                  r"meme|memes|edit|edits|challenge|pov|relatable|art|best|like|cute|wow|omg|lol|live|clips?|2025|2026|2027|hindi|english|real|story|"
                  r"family|couple|entertainment|vlog|vlogs|girl|boy|man|baby|kids?|friends?|mom|dad|music|song|dance|trend.*)$")


def keywords(snips, n=8):
    c = Counter()
    for v in snips:
        text = v.get("title", "") + " " + " ".join(v.get("tags", [])[:15])
        for w in re.findall(r"[#\w']+", text.lower()):
            w = w.strip("#'")
            if len(w) > 2 and w not in STOP and not w.isdigit():
                c[w] += 1
    return [w for w, _ in c.most_common(n)]


def terms(snips, n=12):
    """Hashtags and tags the channel uses on at least two videos: what it is about."""
    c = Counter()
    for v in snips:
        words = {t.lower().strip() for t in re.findall(r"#(\w{3,30})", v.get("title", "")) + v.get("tags", [])[:20]}
        c.update(w for w in words if 3 <= len(w) <= 30 and w.count(" ") <= 3 and not JUNK.search(w.replace(" ", "")) and w not in STOP)
    return [w for w, k in c.most_common(n) if k >= 2]


def base_info(c):
    sn, st = c["snippet"], c.get("statistics", {})
    th = sn.get("thumbnails", {})
    return {
        "id": c["id"], "channel": sn["title"], "handle": sn.get("customUrl", ""), "country": sn.get("country", ""),
        "avatar": (th.get("medium") or th.get("high") or th.get("default") or {}).get("url", ""),
        "channel_created": sn["publishedAt"][:10],
        "subscribers": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)),
        "channel_total_views": int(st.get("viewCount", 0)),
    }


def split(uploads, stats):
    """Uploads with their numbers, as Shorts and long-form: [(id, day, views)] best first."""
    rows = [(v, d, *stats[v]) for v, d in uploads if v in stats]
    pick = lambda short: sorted(((v, d, n) for v, d, n, s in rows if (s <= MAX_SHORT_SECONDS) == short), key=lambda r: -r[2])
    return pick(True), pick(False)


def within(rows, days):
    return [r for r in rows if TODAY - r[1] <= days]


def window_numbers(shorts, longs):
    m = {}
    for d in (7, 28, 30):
        s, l = within(shorts, d), within(longs, d)
        m[f"views_{d}d"], m[f"shorts_{d}d"], m[f"best_{d}d"] = sum(r[2] for r in s), len(s), s[0][2] if s else 0
        if d != 30:
            m[f"long_{d}d"], m[f"longs_{d}d"], m[f"lbest_{d}d"] = sum(r[2] for r in l), len(l), l[0][2] if l else 0
    m["med_s"] = round(median([r[2] for r in shorts])) if shorts else 0
    m["med_l"] = round(median([r[2] for r in longs])) if longs else 0
    return m


def old_share(shorts, longs, points):
    """Share of the views gained lately that did NOT come from the videos uploaded in that time."""
    if len(points) < 2:
        return None
    w = min(28, points[-1][0] - points[0][0])
    if w < 7:
        return None
    gained = points[-1][1] - value_at(points, points[-1][0] - w)
    if gained <= 0:
        return None
    fresh = sum(r[2] for r in within(shorts + longs, w))
    return {"share": round(max(0.0, 1 - fresh / gained), 2), "days": round(w)}


def year_numbers(shorts, longs, days):
    y = {"at": round(TODAY, 1), "days": days}
    for d in (90, 365):
        s, l = within(shorts, d), within(longs, d)
        y[f"s{d}"], y[f"ns{d}"], y[f"l{d}"], y[f"nl{d}"] = sum(r[2] for r in s), len(s), sum(r[2] for r in l), len(l)
    months = [0] * 12                              # oldest first, 30.4 days each
    for r in shorts + longs:
        months[11 - min(11, int((TODAY - r[1]) / 30.42))] += r[2]
    y["months"] = months
    lm = [0] * 12
    for r in longs:
        lm[11 - min(11, int((TODAY - r[1]) / 30.42))] += r[2]
    y["lm"], y["l28"] = lm, sum(r[2] for r in within(longs, 28))
    known = [m for i, m in enumerate(months) if (11 - i) * 30.42 < days]
    mid = median(known) if known else 0
    y["active"], y["of"] = sum(m > 0 and m >= mid * 0.25 for m in known), len(known)
    return y


def video_rows(rows, texts, n):
    return [{"id": v, "title": texts.get(v, {}).get("title", "")[:110], "views": views,
             "published": datetime.fromtimestamp(d * 86400, timezone.utc).strftime("%Y-%m-%d"), "week": TODAY - d <= 7} for v, d, views in rows[:n]]


def measure_group(group, info, pool, track):
    """Reads the last 30 days of a group of channels together, so every API call carries 50 videos."""
    got = [(cid, nid, r[0]) for (cid, nid), r in zip(group, pmap(lambda g: uploads_since(info[g[0]], 30, 6), group)) if r]
    stats, complete = video_stats(v for _, _, ups in got for v, _ in ups)
    if not complete:                               # quota ended or a call failed: only trust channels whose videos all came back
        got = [g for g in got if all(v in stats for v, _ in g[2])]
    parts = {}
    for cid, nid, ups in got:
        shorts, longs = split(ups, stats)
        # keep the strongest videos of each window so every filter has thumbnails
        tops = lambda rows, a, b: sorted(within(rows, 7)[:a] + [r for r in rows if TODAY - r[1] > 7][:b], key=lambda r: -r[2])
        parts[cid] = (nid, shorts, longs, tops(shorts, 5, 5), tops(longs, 3, 3))
    texts = video_texts(r[0] for p in parts.values() for r in p[3] + p[4])
    todo = [cid for cid in parts if FACE_CHECK and (pool.get(cid, (0, {}))[1] or {}).get("faceless") in (None, "Not checked")]
    faces = dict(zip(todo, pmap(lambda c: faceless([r[0] for r in parts[c][3] or parts[c][4]]), todo)))
    for cid, (nid, shorts, longs, ts_, tl) in parts.items():
        old = pool.get(cid, (nid, {}))[1] or {}
        snips = [texts[r[0]] for r in ts_ + tl if r[0] in texts]
        if (ts_ or tl) and not snips:
            continue
        m = base_info(info[cid])
        m.update(window_numbers(shorts, longs))
        m.update(faceless=faces.get(cid) or old.get("faceless") or "Not checked", keywords=keywords(snips), terms=terms(snips),
                 measured_at=NOW.isoformat(timespec="seconds"),
                 top_shorts=video_rows(ts_, texts, 10), top_long=video_rows(tl, texts, 6))
        ever = old_share(shorts, longs, track.get(cid, []))
        if ever:
            m["ever"] = ever
        for k in ("first_seen", "year", "top_year", "rise"):
            if k in old:
                m[k] = old[k]
        pool[cid] = (pool.get(cid, (nid, None))[0], m)
    return len(parts)


def take_off(longs):
    """Days from the first long-form video to the upload that brought 30 days of uploads to TAKE_OFF views (d is None if never)."""
    rows = sorted(longs, key=lambda r: r[1])
    if not rows:
        return None
    out = {"first": datetime.fromtimestamp(rows[0][1] * 86400, timezone.utc).strftime("%Y-%m-%d"), "d": None}
    start = total = 0
    for i, r in enumerate(rows):
        total += r[2]
        while r[1] - rows[start][1] > 30:
            total -= rows[start][2]
            start += 1
        if total >= TAKE_OFF:
            return {**out, "d": round(r[1] - rows[0][1]), "n": i + 1}
    return out


def needs_life(c, ch):
    """A long-form channel whose take-off is not known yet and that is small enough to read completely."""
    return (ch.get("long_28d", 0) >= LONG_MIN and (ch.get("rise") or {}).get("d") is None
            and int(c.get("statistics", {}).get("videoCount", 0)) <= LIFE_PAGES * 50)


def scan_years(cids, info, pool):
    """Reads the last 12 months of the given channels (all their uploads where needs_life): 3-month and 1-year views,
    how steady they were, and how long a long-form channel took to take off."""
    done = 0
    for group in chunks(cids, 25):
        if any(b in exhausted or used[b] > BUDGET[b] * 0.93 for b in ("main", "stats")):
            print("Budget for the year scans reached", flush=True)
            break
        life = {c for c in group if needs_life(info[c], pool[c][1])}
        read = lambda c: uploads_since(info[c], 36500, LIFE_PAGES) if c in life else uploads_since(info[c], 365, YEAR_PAGES)
        got = [(c, r) for c, r in zip(group, pmap(read, group)) if r]
        stats, complete = video_stats(v for _, (ups, _) in got for v, _ in ups)
        tops = {}
        for cid, (ups, whole) in got:
            if not complete and any(v not in stats for v, _ in ups):
                continue
            shorts, longs = split(ups, stats)
            ch = pool[cid][1]
            if cid in life and whole:
                ch["rise"] = take_off(longs)
            shorts, longs = within(shorts, 365), within(longs, 365)
            days = 365 if whole else min(365, int(TODAY - ups[-1][1]))
            ch["year"] = year_numbers(shorts, longs, days)
            tops[cid] = [(r, f) for rows, f in ((shorts, "s"), (longs, "l")) for r in [r for r in rows if TODAY - r[1] > 28][:4]]
            done += 1
        texts = video_texts(r[0] for t in tops.values() for r, _ in t)
        for cid, t in tops.items():
            pool[cid][1]["top_year"] = [{**video_rows([r], texts, 1)[0], "f": f} for r, f in t if r[0] in texts]
    return done


def cid_of(ch):
    if ch.get("id"):
        return ch["id"]
    m = re.search(r"/channel/([\w-]+)", ch.get("channel_url", ""))
    return m.group(1) if m else None


# ------------------------------------------------------------ analysis (needs no API)
GENERIC = set("funny video videos cute animated story stories clips moments crazy best baby easy tips tricks true ideas short shorts viral "
              "challenge animation edit highlights home kids songs time first".split())


def niche_words(n, local):
    text = " ".join([n["name"], *n["keywords"], *(t.get(n["id"], "") for t in local.values())]).lower()
    words = {w for w in re.findall(r"\w+", text) if len(w) > 2 and w not in GENERIC and w not in STOP}
    return {w[:-1] if len(w) > 4 and w.isascii() and w.endswith("s") and not w.endswith("ss") else w for w in words}


def enrich(ch, words, points):
    """Adds the numbers that come from saved data."""
    ch["channel_age_days"] = max(0, int(TODAY - day(ch["channel_created"] + "T00:00:00+00:00")))
    ch.pop("channel_url", None)
    for s in ch.get("top_shorts", []):
        s.pop("url", None)
        s.pop("thumb", None)
    if points and not ch.get("first_seen"):
        ch["first_seen"] = datetime.fromtimestamp(points[0][0] * 86400, timezone.utc).strftime("%Y-%m-%d")
    g = growth(points)
    ch.pop("growth", None)
    if g:
        ch["growth"] = g
    if "ever" in ch:
        e, y = ch["ever"], ch.get("year")
        e.pop("score", None)
        if y and y["of"] >= 6 and ch["channel_age_days"] >= 180:
            e["score"] = round(60 * e["share"] + 40 * y["active"] / y["of"])
    text = " ".join([ch["channel"], *ch.get("keywords", []), *ch.get("terms", []), *(s["title"] for s in ch.get("top_shorts", []) + ch.get("top_long", []))]).lower()
    ch["on_topic"] = not words or any(w in text for w in words)
    return ch


def views_28(ch):
    return ch.get("views_28d", ch.get("views_30d", 0)) + ch.get("long_28d", 0)


def find_topics(pool, niches, local):
    """Hashtags and tags shared by several channels, ranked by how well small and new channels do with them."""
    squash = lambda t: re.sub(r"[\W_]+", "", t)
    known = {squash(k.lower()) for n in niches for k in [n["name"], *n["keywords"], *(t.get(n["id"], "") for t in local.values())]}
    by, names = defaultdict(dict), defaultdict(Counter)
    for cid, (nid, ch) in pool.items():
        own = squash(ch["channel"].lower())
        for t in ch.get("terms") or terms([{"title": s["title"]} for s in ch.get("top_shorts", [])]):
            k = squash(t)
            if len(k) > 2 and k not in own and not JUNK.search(k):
                by[k][cid] = (nid, ch)
                names[k][t] += 1
    out = []
    for k, chans in by.items():
        if not 4 <= len(chans) <= 150:
            continue
        cs = [c for _, c in chans.values()]
        small = [c for c in cs if (c.get("subscribers") or 0) < 100_000 or c["channel_age_days"] <= 365]
        wins = [c for c in small if views_28(c) >= 5_000_000]
        pairs = [(c["growth"]["g7"], c["growth"]["gp"]) for c in cs if c.get("growth", {}).get("gp", 0) > 0]
        mom = round(median(a / b for a, b in pairs), 2) if len(pairs) >= 5 else None
        med = median(views_28(c) for c in cs)
        score = 45 * len(wins) / (len(cs) + 2) + 30 * min(1, max(0, math.log10(max(med, 1)) - 6) / 2) + 25 * min(1, max(0, (mom or 1) - 0.7) / 0.6)
        out.append({"term": names[k].most_common(1)[0][0], "score": round(score), "channels": len(cs), "small": len(small), "wins": len(wins),
                    "new": sum(c["channel_age_days"] <= 90 for c in cs), "med": round(med), "mom": mom, "pairs": len(pairs), "known": k in known,
                    "niches": [n for n, _ in Counter(n for n, _ in chans.values()).most_common(3)],
                    "ids": [c for c, _ in sorted(chans.items(), key=lambda x: -views_28(x[1][1]))[:12]]})
    out.sort(key=lambda t: (-t["score"], -t["channels"]))
    return out[:200]


def keep_best(chans, long_only=False):
    """The best channels of a niche by Shorts views, by long-form views for every age, and the best young ones."""
    alive = [c for c in chans if views_28(c) > 0 or c.get("views_30d", 0) > 0]
    top = lambda key, n, cs: sorted(cs, key=key, reverse=True)[:n]
    longs = lambda c: c.get("long_28d", 0)
    keep = {id(c): c for c in top(lambda c: c.get("views_30d", 0), 0 if long_only else MAX_POOL, alive)
            + top(views_28, MAX_YOUNG, [c for c in alive if c["channel_age_days"] <= 183])}
    for lo, hi in AGES:
        band = [c for c in alive if longs(c) and lo <= c["channel_age_days"] < hi]
        for c in top(longs, MAX_LONG, band) + top(longs, MAX_LAND, [c for c in band if c.get("country") in (LONG_LAND, "", None)]):
            keep[id(c)] = c
    return list(keep.values())


# ------------------------------------------------------------ main
def already_ran(meta, now=NOW):
    """True when a full run was already done since YouTube's quota reset (midnight Pacific, taken as UTC-8 all year)."""
    quota_day = lambda t: (t - timedelta(hours=8)).date()
    return bool(meta.get("run_at")) and quota_day(ts(meta["run_at"])) == quota_day(now) and meta.get("quota", {}).get("main", 0) > BUDGET["main"] / 2


def main():
    rebuild = "--rebuild" in sys.argv
    if not API_KEY and not rebuild:
        sys.exit("YT_API_KEY is missing. Add it under Settings -> Secrets and variables -> Actions.")
    niches = json.loads((ROOT / "niches.json").read_text(encoding="utf-8"))
    local = load_json(ROOT / "countries.json", {}).get("local", {})
    words = {n["id"]: niche_words(n, local) for n in niches}
    prev = load_json(OUT / "latest.json", {"niches": []})
    if os.environ.get("EVENT") == "schedule" and already_ran(prev.get("meta", {})):
        print("A full run was already done on today's quota; skipping the scheduled one", flush=True)
        return
    state = load_json(OUT / "state.json", {})
    state.setdefault("cursor", {})
    track = load_json(OUT / "track.json", None)
    if track is None:
        track = backfill_track()
        print(f"Growth history built from the saved daily reports: {len(track)} channels", flush=True)

    # pool from earlier runs: channel id -> (niche id, data)
    pool = {}
    for n in prev.get("niches", []):
        for ch in n.get("channels", []):
            cid = cid_of(ch)
            if cid and cid not in pool and n["id"] not in RESET:
                ch["id"] = cid
                pool[cid] = (n["id"], ch)
    print(f"Pool from earlier runs: {len(pool)} channels", flush=True)

    if not rebuild:
        collect(niches, pool, track, state, prev.get("topics", []))

    by_niche = defaultdict(list)
    for cid, (nid, ch) in pool.items():
        if ch:
            by_niche[nid].append(enrich(ch, words.get(nid), track.get(cid, [])))
    listed = niches + [{"id": "discovered", "name": "Discovered", "keywords": []}] * bool(by_niche.get("discovered"))
    out_niches, kept = [], {}
    for n in listed:
        chans = sorted(keep_best(by_niche.get(n["id"], []), n.get("long")), key=lambda c: c.get("views_7d", 0), reverse=True)
        kept.update({c["id"]: (n["id"], c) for c in chans})
        out_niches.append({"id": n["id"], "name": n["name"], "keywords": n["keywords"], **({"long": True} if n.get("long") else {}), "channels": chans,
                           "views_7d": sum(c.get("views_7d", 0) for c in chans[:20])})
    out_niches.sort(key=lambda n: n["views_7d"], reverse=True)
    meta = {"run_at": prev.get("meta", {}).get("run_at") if rebuild else NOW.isoformat(timespec="seconds"),
            "quota": prev.get("meta", {}).get("quota", {}) if rebuild else dict(used),
            "partial": bool(prev.get("meta", {}).get("partial")) if rebuild else bool(exhausted & {"main"}), "region": REGION or "worldwide", "channels": len(kept),
            "note": "views in a window = current views of the videos uploaded in that window; growth = real change of the channel's total views"}
    result = {"meta": meta, "topics": find_topics(kept, niches, local), "niches": out_niches}
    track = {k: thin(p) for k, p in track.items() if k in kept or (len(p) > 2 and TODAY - p[-1][0] < 45)}
    write(result, state, track, rebuild)
    print(f"Done. {len(kept)} channels in the pool. Quota used: {dict(used)}" + (" (partial)" if meta["partial"] else ""), flush=True)


def collect(niches, pool, track, state, topics):
    active = [n for n in niches if not ONLY or n["id"] in ONLY]
    active_ids = {n["id"] for n in active} | ({"discovered"} if not ONLY or "discovered" in ONLY else set())

    def snapshot(ids):
        out, gone = {}, set()
        for batch, r in zip(chunks(ids), pmap(lambda b: api("channels", part="snippet,statistics,contentDetails", id=",".join(b), maxResults=50), chunks(ids))):
            if r is not None:
                out.update({c["id"]: c for c in r.get("items", [])})
                gone |= {c for c in batch if c not in out}
        return out, gone

    score, made = discover(plan_searches(active, state, topics))
    olds = [(cid, nid) for cid, (nid, ch) in pool.items() if nid in active_ids]
    olds.sort(key=lambda x: (pool[x[0]][1].get("measured_at", ""), -views_28(pool[x[0]][1])))
    info, gone = snapshot([c for c, _ in olds])
    for cid in gone:
        pool.pop(cid, None)                        # deleted or closed channel
    fresh, _ = snapshot([c for c in dict.fromkeys([*made, *score]) if c not in pool and c not in gone])
    new = pick_new(score, made, pool, fresh)
    info.update({c: fresh[c] for c, _ in new})
    order = new + olds                             # new channels first
    for cid, c in info.items():
        b = base_info(c)
        if b["channel_total_views"]:
            track.setdefault(cid, []).append([round(TODAY, 2), b["channel_total_views"], b["subscribers"]])
        if cid in pool:
            pool[cid][1].update(b)
    order = [o for o in order if o[0] in info]
    print(f"{len(new)} new channels picked from {len(fresh)}; snapshot of {len(info)}; measuring", flush=True)

    # last 30 days, leaving room for the year scans
    reserve, done = YEAR_SCANS * YEAR_PAGES * 0.9, 0
    for i, group in enumerate(chunks(order, 100)):
        if exhausted & {"main"} or used["main"] > BUDGET["main"] - reserve:
            print("Budget for this step reached; the other channels keep their last numbers", flush=True)
            break
        done += measure_group(group, info, pool, track)
        if i % 5 == 4:
            print(f"  measured {done}  quota {dict(used)}", flush=True)

    # last 12 months. Four in five scans go to long-form channels whose take-off is unknown, the rest to channels
    # never scanned or scanned over 28 days ago. The biggest of each niche first.
    todo = year_todo({c: p for c, p in pool.items() if p[1] and c in info}, info)
    print(f"Year scans: {scan_years(todo[:YEAR_SCANS], info, pool)} of {len(todo)} waiting", flush=True)


def year_todo(pool, info):
    """Channel ids in the order they should be scanned."""
    def ranked(size):
        ranks = Counter()
        for cid, (nid, ch) in sorted(pool.items(), key=lambda x: -size(x[1][1])):
            ranks[nid] += 1
            yield ch.get("year", {}).get("at"), ranks[nid], cid
    old = lambda at: at is None or TODAY - at > 28
    # a channel that was read from the start and never took off is only read again after 28 days
    life = [cid for at, _, cid in sorted(ranked(lambda ch: ch.get("long_28d", 0)), key=lambda r: r[1])
            if needs_life(info[cid], pool[cid][1]) and ("rise" not in pool[cid][1] or old(at))]
    first = life[:YEAR_SCANS * 4 // 5]
    rest = [cid for _, _, cid in sorted((at or 0, k, cid) for at, k, cid in ranked(views_28) if old(at)) if cid not in set(first)]
    return first + rest + [c for c in life[len(first):] if c not in set(rest)]


SLIM = ("id", "channel", "handle", "avatar", "country", "channel_created", "channel_age_days", "subscribers", "channel_total_views", "views_7d", "views_28d",
        "views_30d", "shorts_7d", "shorts_28d", "shorts_30d", "best_7d", "best_28d", "best_30d", "long_7d", "long_28d", "longs_7d", "longs_28d", "faceless", "on_topic")


def write(result, state, track, rebuild=False):
    (OUT / "history").mkdir(parents=True, exist_ok=True)
    stamp = NOW.strftime("%Y-%m-%d")
    dump = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    (OUT / "latest.json").write_text(dump(result), encoding="utf-8")
    (OUT / "track.json").write_text("{\n" + ",\n".join(f"{json.dumps(k)}:{dump(p)}" for k, p in sorted(track.items())) + "\n}\n", encoding="utf-8")
    if rebuild:
        return
    # the daily copy is slim: numbers and two thumbnails per channel
    slim = {"meta": result["meta"], "niches": [{**n, "channels": [{**{k: c[k] for k in SLIM if k in c}, "top_shorts": c.get("top_shorts", [])[:2]}
                                                                  for c in n["channels"]]} for n in result["niches"]]}
    (OUT / "history" / f"{stamp}.json").write_text(dump(slim), encoding="utf-8")
    (OUT / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    dates = sorted((p.stem for p in (OUT / "history").glob("*.json")), reverse=True)
    (OUT / "index.json").write_text(json.dumps({"dates": dates}), encoding="utf-8")

    md = [f"# YouTube niches — {stamp}", "", "Open the dashboard for scope scores, growth, countries and thumbnails.", "",
          "| Niche | Channels | 10M+ Shorts (7d) | 50M+ Shorts (28d) | 10M+ long-form (28d) | Under 90 days old | #1 this week |", "|---|---:|---:|---:|---:|---:|---|"]
    for n in result["niches"]:
        ch = n["channels"]
        c = lambda k, m: sum(x.get(k, 0) >= m for x in ch)
        top = ch[0] if ch else None
        name = re.sub(r"[|\[\]]", "/", top["channel"]) if top else ""
        md.append(f"| {n['name']} | {len(ch)} | {c('views_7d', 1e7)} | {c('views_28d', 5e7)} | {c('long_28d', 1e7)} | {sum(x['channel_age_days'] <= 90 for x in ch)} | "
                  + (f"[{name}](https://www.youtube.com/channel/{top['id']}) {fmt(top.get('views_7d'))}" if top else "–") + " |")
    (OUT / "latest.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
