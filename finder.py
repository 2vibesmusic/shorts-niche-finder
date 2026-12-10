"""
Viral Shorts Niche Finder
-------------------------
Finds NEW YouTube channels (created in the last N days) whose Shorts from the
last 7 days crossed a view threshold (default 10M), checks whether they look
faceless, and writes a report to results/.

Runs on GitHub Actions. Needs one secret: YT_API_KEY (YouTube Data API v3).
Only the Python standard library is required; OpenCV is optional and only
used for the "faceless" check.
"""

import csv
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


# ----------------------------------------------------------------- settings
def env_int(name, default):
    v = os.environ.get(name, "").strip()
    return int(v.replace("_", "").replace(",", "")) if v else default


def env_str(name, default):
    v = os.environ.get(name, "").strip()
    return v or default


API_KEY = os.environ.get("YT_API_KEY", "").strip()
DAYS = env_int("DAYS", 7)                                  # look-back window for videos
MIN_VIEWS = env_int("MIN_VIEWS", 10_000_000)               # view threshold
MAX_CHANNEL_AGE_DAYS = env_int("MAX_CHANNEL_AGE_DAYS", 30) # channel must be newer than this
VIEW_MODE = env_str("VIEW_MODE", "channel").lower()        # channel = sum of 7-day Shorts views, video = one Short must cross it
MAX_SHORT_SECONDS = env_int("MAX_SHORT_SECONDS", 180)      # YouTube Shorts can be up to 3 min
PAGES_PER_QUERY = env_int("PAGES_PER_QUERY", 1)            # 50 results per page, 100 quota units per page
QUOTA_BUDGET = env_int("QUOTA_BUDGET", 9000)               # free daily quota is 10,000
FACE_FILTER = env_str("FACE_FILTER", "hide_faces").lower() # hide_faces | show_all
REGION = env_str("REGION", "")                             # e.g. US, IN (empty = worldwide)

NOW = datetime.now(timezone.utc)
VIDEO_SINCE = NOW - timedelta(days=DAYS)
CHANNEL_SINCE = NOW - timedelta(days=MAX_CHANNEL_AGE_DAYS)

quota_used = 0


class QuotaExhausted(Exception):
    pass


# ----------------------------------------------------------------- helpers
def api(endpoint, cost, **params):
    global quota_used
    if quota_used + cost > QUOTA_BUDGET:
        raise QuotaExhausted()
    params["key"] = API_KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            quota_used += cost
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        quota_used += cost
        if "quotaExceeded" in body or "dailyLimitExceeded" in body:
            raise QuotaExhausted()
        print(f"  ! API error {e.code} on {endpoint}: {body[:300]}", file=sys.stderr)
        return {}


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso_duration_seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 10**9
    days, h, mi, s = (int(x or 0) for x in m.groups())
    return days * 86400 + h * 3600 + mi * 60 + s


def chunks(seq, n=50):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fmt(n):
    n = int(n)
    if n >= 1_000_000_000:
        return f"{n / 1e9:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 1_000:
        return f"{n / 1e3:.1f}K"
    return str(n)


def load_queries():
    lines = (ROOT / "niches.txt").read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip() and not l.lstrip().startswith("#")]


# ----------------------------------------------------------------- step 1: search
def search_recent_shorts(queries):
    """query -> video hits. Returns {channel_id: set(queries that found it)}."""
    found = defaultdict(set)
    for q in queries:
        token = None
        for _ in range(PAGES_PER_QUERY):
            params = dict(part="snippet", type="video", videoDuration="short",
                          order="viewCount", maxResults=50, q=q,
                          publishedAfter=VIDEO_SINCE.strftime("%Y-%m-%dT%H:%M:%SZ"))
            if REGION:
                params["regionCode"] = REGION
            if token:
                params["pageToken"] = token
            data = api("search", 100, **params)
            for item in data.get("items", []):
                found[item["snippet"]["channelId"]].add(q)
            token = data.get("nextPageToken")
            if not token:
                break
        print(f"  searched '{q}'  ->  {len(found)} channels so far  (quota {quota_used})")
    return found


# ----------------------------------------------------------------- step 2: channel age
def get_channels(ids):
    out = {}
    for batch in chunks(ids):
        data = api("channels", 1, part="snippet,statistics,contentDetails", id=",".join(batch), maxResults=50)
        for c in data.get("items", []):
            out[c["id"]] = c
    return out


# ----------------------------------------------------------------- step 3: channel's recent uploads
def recent_upload_ids(uploads_playlist):
    ids, token = [], None
    for _ in range(4):  # up to 200 recent uploads
        params = dict(part="contentDetails", playlistId=uploads_playlist, maxResults=50)
        if token:
            params["pageToken"] = token
        data = api("playlistItems", 1, **params)
        items = data.get("items", [])
        older_seen = False
        for it in items:
            pub = it["contentDetails"].get("videoPublishedAt")
            if pub and parse_time(pub) >= VIDEO_SINCE:
                ids.append(it["contentDetails"]["videoId"])
            elif pub:
                older_seen = True
        token = data.get("nextPageToken")
        if not token or older_seen:
            break
    return ids


def get_videos(ids):
    out = []
    for batch in chunks(ids):
        data = api("videos", 1, part="snippet,statistics,contentDetails", id=",".join(batch), maxResults=50)
        out.extend(data.get("items", []))
    return out


# ----------------------------------------------------------------- step 4: faceless check
_cascade = None


def face_detector():
    global _cascade
    if _cascade is None:
        try:
            import cv2  # noqa
            _cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        except Exception:
            _cascade = False
    return _cascade


def frame_has_face(url):
    det = face_detector()
    if not det:
        return None
    try:
        import cv2
        import numpy as np
        with urllib.request.urlopen(url, timeout=15) as r:
            buf = np.frombuffer(r.read(), dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return None
        h, w = img.shape[:2]
        side = max(24, int(min(h, w) * 0.12))
        faces = det.detectMultiScale(img, scaleFactor=1.1, minNeighbors=7, minSize=(side, side))
        return len(faces) > 0
    except Exception:
        return None


def faceless_check(videos):
    """Looks at 4 frames from each of the top 4 Shorts."""
    checked = with_face = 0
    for v in videos[:4]:
        vid = v["id"]
        for name in ("hq1", "hq2", "hq3", "hqdefault"):
            r = frame_has_face(f"https://i.ytimg.com/vi/{vid}/{name}.jpg")
            if r is None:
                continue
            checked += 1
            with_face += int(r)
    if checked == 0:
        return "Not checked", None
    ratio = with_face / checked
    if ratio <= 0.15:
        label = "Faceless"
    elif ratio >= 0.40:
        label = "Has face"
    else:
        label = "Unclear"
    return label, round(ratio, 2)


# ----------------------------------------------------------------- niche keywords
STOP = set("""a an the and or of to in on for with is are was be this that it its at by from as you your i me my we our
they them he she his her not no yes so but if do does did just how what why who when where which all new vs
shorts short youtube video viral trending fyp foryou foryoupage subscribe like comment part ep episode
ke ki ka hai se ko me mein aur""".split())


def keywords(videos, n=6):
    c = Counter()
    for v in videos:
        sn = v["snippet"]
        text = sn.get("title", "") + " " + " ".join(sn.get("tags", [])[:15])
        for w in re.findall(r"[#\w']+", text.lower()):
            w = w.strip("#'")
            if len(w) > 2 and w not in STOP and not w.isdigit():
                c[w] += 1
    return [w for w, _ in c.most_common(n)]


# ----------------------------------------------------------------- main
def main():
    if not API_KEY:
        sys.exit("YT_API_KEY is missing. Add it under Settings -> Secrets and variables -> Actions.")

    queries = load_queries()
    print(f"Window: videos since {VIDEO_SINCE:%Y-%m-%d}, channels created since {CHANNEL_SINCE:%Y-%m-%d}, "
          f"min views {fmt(MIN_VIEWS)} ({VIEW_MODE} mode), {len(queries)} search queries")

    stopped_early = False
    found = {}
    try:
        found = search_recent_shorts(queries)
    except QuotaExhausted:
        stopped_early = True
        print("  quota budget reached during search; continuing with what we have")

    results = []
    new_channels = {}
    try:
        channels = get_channels(found.keys())
        new_channels = {cid: c for cid, c in channels.items()
                        if parse_time(c["snippet"]["publishedAt"]) >= CHANNEL_SINCE}
        print(f"{len(channels)} channels found, {len(new_channels)} are newer than {MAX_CHANNEL_AGE_DAYS} days")

        for cid, c in new_channels.items():
            uploads = c.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
            if not uploads:
                continue
            vids = get_videos(recent_upload_ids(uploads))
            shorts = [v for v in vids
                      if iso_duration_seconds(v["contentDetails"].get("duration")) <= MAX_SHORT_SECONDS
                      and parse_time(v["snippet"]["publishedAt"]) >= VIDEO_SINCE]
            if not shorts:
                continue
            for v in shorts:
                v["_views"] = int(v.get("statistics", {}).get("viewCount", 0))
            shorts.sort(key=lambda v: v["_views"], reverse=True)
            week_views = sum(v["_views"] for v in shorts)
            best = shorts[0]["_views"]
            passes = week_views >= MIN_VIEWS if VIEW_MODE == "channel" else best >= MIN_VIEWS
            if not passes:
                continue

            face_label, face_ratio = faceless_check(shorts)
            if FACE_FILTER == "hide_faces" and face_label == "Has face":
                print(f"  skip (face detected): {c['snippet']['title']}")
                continue

            st = c.get("statistics", {})
            results.append({
                "channel": c["snippet"]["title"],
                "channel_url": f"https://www.youtube.com/channel/{cid}",
                "channel_created": c["snippet"]["publishedAt"][:10],
                "channel_age_days": (NOW - parse_time(c["snippet"]["publishedAt"])).days,
                "subscribers": int(st.get("subscriberCount", 0)) if not st.get("hiddenSubscriberCount") else None,
                "channel_total_views": int(st.get("viewCount", 0)),
                "shorts_last_7d": len(shorts),
                "views_last_7d": week_views,
                "best_short_views": best,
                "best_short_title": shorts[0]["snippet"]["title"],
                "best_short_url": f"https://www.youtube.com/shorts/{shorts[0]['id']}",
                "faceless": face_label,
                "face_frame_ratio": face_ratio,
                "found_by_search": sorted(found.get(cid, [])),
                "keywords": keywords(shorts),
                "top_shorts": [{"title": v["snippet"]["title"],
                                "url": f"https://www.youtube.com/shorts/{v['id']}",
                                "views": v["_views"],
                                "published": v["snippet"]["publishedAt"][:10]} for v in shorts[:5]],
            })
            print(f"  HIT  {c['snippet']['title']}  ({fmt(week_views)} views in {DAYS}d, {face_label})")
    except QuotaExhausted:
        stopped_early = True
        print("  quota budget reached; writing partial results")

    results.sort(key=lambda r: r["views_last_7d"], reverse=True)
    write_reports(results, queries, len(found), len(new_channels), stopped_early)
    print(f"Done. {len(results)} channels matched. Quota used: ~{quota_used}")


def write_reports(results, queries, n_channels, n_new, stopped_early):
    out = ROOT / "results"
    (out / "history").mkdir(parents=True, exist_ok=True)
    stamp = NOW.strftime("%Y-%m-%d")
    meta = {
        "run_at": NOW.isoformat(timespec="seconds"),
        "days": DAYS, "min_views": MIN_VIEWS, "view_mode": VIEW_MODE,
        "max_channel_age_days": MAX_CHANNEL_AGE_DAYS, "face_filter": FACE_FILTER,
        "queries": len(queries), "channels_seen": n_channels, "new_channels_seen": n_new,
        "quota_used": quota_used, "stopped_early_on_quota": stopped_early,
    }
    payload = {"meta": meta, "results": results}
    (out / "latest.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "history" / f"{stamp}.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    with open(out / "latest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["channel", "channel_url", "channel_created", "age_days", "subscribers", "views_last_7d",
                    "shorts_last_7d", "best_short_views", "best_short_url", "faceless", "niche_search", "keywords"])
        for r in results:
            w.writerow([r["channel"], r["channel_url"], r["channel_created"], r["channel_age_days"],
                        r["subscribers"] or "", r["views_last_7d"], r["shorts_last_7d"], r["best_short_views"],
                        r["best_short_url"], r["faceless"], " | ".join(r["found_by_search"]), ", ".join(r["keywords"])])

    rule = ("channel's Shorts from the last {d} days add up to {v}+ views" if VIEW_MODE == "channel"
            else "at least one Short from the last {d} days has {v}+ views").format(d=DAYS, v=fmt(MIN_VIEWS))
    md = [f"# Viral new-channel Shorts niches — {stamp}", "",
          f"Rule: channel created in the last **{MAX_CHANNEL_AGE_DAYS} days** and {rule}.",
          f"Searched {len(queries)} niche keywords, saw {n_channels} channels, {n_new} of them new. "
          f"Quota used ≈ {quota_used}." + (" ⚠️ Stopped early on quota — results are partial." if stopped_early else ""),
          ""]
    if not results:
        md += ["**No channel matched this run.** Try a lower `MIN_VIEWS` (e.g. 1000000) or `VIEW_MODE=channel` "
               "from Actions → Run workflow, or add more keywords to `niches.txt`.", ""]
    else:
        niches = defaultdict(lambda: [0, 0])
        for r in results:
            for q in r["found_by_search"] or ["(other)"]:
                niches[q][0] += 1
                niches[q][1] += r["views_last_7d"]
        md += ["## Niches that are working", "", "| Niche (search keyword) | New channels | Views in last 7 days |",
               "|---|---:|---:|"]
        for q, (n, v) in sorted(niches.items(), key=lambda x: -x[1][1]):
            md.append(f"| {q} | {n} | {fmt(v)} |")
        md += ["", "## Channels", "",
               "| # | Channel | Age | Subs | Views (7d) | Shorts (7d) | Best Short | Faceless? | Keywords |",
               "|---:|---|---:|---:|---:|---:|---|---|---|"]
        for i, r in enumerate(results, 1):
            title = r["best_short_title"].replace("|", "/")[:60]
            subs = fmt(r["subscribers"]) if r["subscribers"] is not None else "hidden"
            md.append(f"| {i} | [{r['channel'].replace('|', '/')}]({r['channel_url']}) | {r['channel_age_days']}d | {subs} | "
                      f"**{fmt(r['views_last_7d'])}** | {r['shorts_last_7d']} | [{title}]({r['best_short_url']}) "
                      f"({fmt(r['best_short_views'])}) | {r['faceless']} | {', '.join(r['keywords'])} |")
        md += ["", "_Faceless = no face found in sample frames of the top Shorts (automatic guess, check by eye)._", ""]
    (out / "latest.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    main()
