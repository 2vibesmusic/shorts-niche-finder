"""
Collects the real old subscriber counts of the tracked channels.

YouTube does not publish old counts, but the Internet Archive saved many channel
pages. For each channel this looks up which days were saved and reads only the
pages needed to see when the channel passed 1K, 10K, 100K, 1M and so on.

    python old_counts.py collect <part> <parts>   reads one part of the channels, writes old-<part>.json
    python old_counts.py merge old-*.json         adds the parts to results/old_subs.json

results/old_subs.json: {channel id: {"t": day it was looked up, "p": [["20240131", 125000], ...]}}
No key needed. Requests go out one at a time with a pause, because the Archive is a free service.
"""
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT / "results" / "old_subs.json"
MINUTES = float(os.environ.get("MINUTES") or 100)   # time one part may take
PAGES = int(os.environ.get("PAGES") or 14)          # saved pages read per channel at most
AGAIN = 120                                         # days before a channel is looked up again
PAUSE = 1.5                                         # seconds between requests
MARKS = [10**k for k in range(3, 9)]
UNIT = {"": 1, "k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9, "lakh": 1e5, "crore": 1e7}
COUNT = r'"([0-9][0-9.,]*) ?(K|M|B|thousand|million|billion|lakh|crore)? subscribers?"'


class Blocked(Exception):
    """The Archive does not answer any more."""


fails = 0


def get(url):
    """The page and the address it came from. None when it does not exist."""
    global fails
    while True:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; subscriber-history)"})
            with urllib.request.urlopen(req, timeout=40) as r:
                body, final = r.read(), r.url
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            fails = 0
            time.sleep(PAUSE)
            return body.decode("utf-8", "ignore"), final
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                time.sleep(PAUSE)
                return None
        except Exception:
            pass
        fails += 1
        if fails >= 6:
            raise Blocked()
        time.sleep(15 * fails)


def number(n, unit):
    return round(float(n.replace(",", "")) * UNIT[(unit or "").lower()])


def count(page, cid):
    """The subscriber count in the channel's own header, never one of another channel shown on the page."""
    if cid not in page:
        return None
    i, j = page.find('"pageHeaderRenderer"'), page.find('"c4TabbedHeaderRenderer"')
    m = re.search(r'"metadataParts":.{0,900}?"content":' + COUNT, page[i:], re.S | re.I) if i >= 0 else None
    if not m and j >= 0:
        m = re.search(r'"subscriberCountText":.{0,300}?' + COUNT, page[j:j + 60000], re.S | re.I)
    m = m or re.search(r'yt-subscription-button-subscriber-count-branded-horizontal[^>]*title="([\d.,]+)([KMB]?)"', page)
    return number(m[1], m[2]) if m else None


def saved_days(cid, handle):
    """{day: address} of the saved copies, one a month."""
    days = {}
    for url in ["youtube.com/channel/" + cid] + (["youtube.com/" + handle] if re.fullmatch(r"@[\w.-]+", handle or "") else []):
        q = dict(url=url, output="json", filter="statuscode:200", collapse="timestamp:6", fl="timestamp,original", limit=300)
        got = get("https://web.archive.org/cdx/search/cdx?" + urllib.parse.urlencode(q))
        try:
            rows = json.loads(got[0])[1:] if got else []
        except ValueError:
            rows = []
        for stamp, original in rows:
            days.setdefault(stamp[:8], f"https://web.archive.org/web/{stamp}id_/{original}")
    return days


def as_date(day):
    return date(int(day[:4]), int(day[4:6]), int(day[6:8]))


def search(days, subs, read, today, pages=PAGES):
    """Reads the pages around each mark until the day it was passed is known well enough. read(day) -> count or None."""
    days, known = sorted(days), {}
    if not days:
        return known
    for mark in reversed([m for m in MARKS if subs * 0.005 <= m <= subs]):
        while len(known) < pages:
            lo = max((d for d, s in known.items() if s < mark), default="")
            hi = min((d for d, s in known.items() if s >= mark and d > lo), default="")
            inside = [d for d in days if d > lo and (not hi or d < hi) and d not in known]
            if not inside:
                break
            if lo and hi and (as_date(hi) - as_date(lo)).days <= max(31, 0.1 * (today - as_date(lo)).days):
                break
            day = inside[len(inside) // 2]
            pages -= 1                              # a page without a readable count costs time too
            s = read(day)
            if s is None:
                days.remove(day)
            else:
                known[day] = s
                pages += 1
    return known


def clean(points, subs):
    """Sorted points without impossible ones: a count far above every later one was misread."""
    out, top = [], subs
    for day, s in sorted(points.items(), reverse=True):
        if s <= max(top, 1) * 1.3:
            out.append([day, s])
            top = max(s, 1)
    return out[::-1]


def queue(report, done, today):
    """Channels to look up: long-form channels first, the biggest views first; never the same one within AGAIN days."""
    rows = {}
    for n in report["niches"]:
        for c in n["channels"]:
            seen = done.get(c.get("id"), {}).get("t")
            if c.get("id") and (c.get("subscribers") or 0) >= 10_000 and not (seen and (today - date.fromisoformat(seen)).days < AGAIN):
                rows[c["id"]] = (seen is not None, (c.get("long_28d") or 0) < 20_000, -(c.get("long_28d") or c.get("views_28d") or 0), c)
    return [r[3] for r in sorted(rows.values(), key=lambda r: r[:3])]


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def collect(part, parts):
    today, end, out = datetime.now(timezone.utc).date(), time.monotonic() + MINUTES * 60, {}
    todo = queue(load(ROOT / "results" / "latest.json", {"niches": []}), load(OUT, {}), today)
    print(f"{len(todo)} channels waiting", flush=True)
    try:
        for c in todo[part::parts]:
            if time.monotonic() > end:
                break
            cid, days = c["id"], saved_days(c["id"], c.get("handle"))

            def read(day):
                got = get(days[day])
                # the Archive may answer with the copy of another day
                return count(got[0], cid) if got and f"/web/{day}" in got[1] else None
            points = clean(search(days, c["subscribers"], read, today), c["subscribers"])
            out[cid] = {"t": today.isoformat(), "p": points}
            print(f"{c['channel'][:30]}: {len(days)} saved days, {points}", flush=True)
            Path(f"old-{part}.json").write_text(json.dumps(out), encoding="utf-8")
    except Blocked:
        print("The Internet Archive stopped answering; the rest waits for the next run", flush=True)
    Path(f"old-{part}.json").write_text(json.dumps(out), encoding="utf-8")
    print(f"{len(out)} channels looked up, {sum(bool(v['p']) for v in out.values())} with real old counts", flush=True)


def merge(files):
    all_ = load(OUT, {})
    for f in files:
        for cid, new in load(f, {}).items():
            old = {d: s for d, s in all_.get(cid, {}).get("p", [])}
            all_[cid] = {"t": new["t"], "p": sorted([d, s] for d, s in {**old, **dict(new["p"])}.items())}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(all_, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    print(f"{len(all_)} channels looked up so far, {sum(bool(v['p']) for v in all_.values())} with real old counts")


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"]:
        collect(int(sys.argv[2]), int(sys.argv[3]))
    elif sys.argv[1:2] == ["merge"]:
        merge(sys.argv[2:])
    else:
        sys.exit(__doc__)
