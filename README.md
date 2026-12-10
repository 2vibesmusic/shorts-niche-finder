# Viral Shorts Niche Finder

Finds **new YouTube channels (made in the last 30 days)** whose **Shorts from the last 7 days got 10M+ views**,
and keeps the ones that look **faceless**. A brand-new channel blowing up = proof the niche works.

Everything runs on **GitHub Actions** — nothing is installed on your PC. Results are saved in this repo.

👉 **Latest report: [results/latest.md](results/latest.md)** (also `latest.csv` for Excel/Sheets, `history/` for old days)

---

## One-time setup (5 minutes)

### 1. Get a free YouTube API key
1. Open https://console.cloud.google.com/ → create a project (any name).
2. Go to **APIs & Services → Library**, search **YouTube Data API v3**, click **Enable**.
3. Go to **APIs & Services → Credentials → Create credentials → API key**. Copy the key.

### 2. Put the key in this repo
Repo → **Settings → Secrets and variables → Actions → New repository secret**
- Name: `YT_API_KEY`
- Value: the key you copied

### 3. Run it
Repo → **Actions → Find viral Shorts niches → Run workflow**.
After ~5–10 minutes the report appears in `results/latest.md` and on the run's summary page.
It also runs by itself **every day at 9:00 AM IST**.

---

## Settings (when you click "Run workflow")

| Setting | Default | Meaning |
|---|---|---|
| `min_views` | 10000000 | View threshold |
| `days` | 7 | Only Shorts uploaded in the last N days count |
| `max_channel_age_days` | 30 | Only channels created in the last N days |
| `view_mode` | channel | `channel` = all the channel's Shorts in the window added together must cross the threshold. `video` = one single Short must cross it (much stricter) |
| `face_filter` | hide_faces | Drop channels where faces show up in the video frames. `show_all` keeps them (marked in the table) |
| `region` | (worldwide) | e.g. `US`, `IN` |

Search keywords live in [`niches.txt`](niches.txt) — edit it on GitHub to add or remove niches.

## How it works
1. Searches YouTube for Shorts uploaded in the last 7 days, sorted by views, for every keyword in `niches.txt`.
2. Looks up each channel's creation date and keeps only channels newer than 30 days.
3. Pulls *all* of those channels' Shorts from the last 7 days and adds up the views.
4. Keeps channels over the threshold, and checks sample frames of their top Shorts for faces.
5. Writes the table of channels + a "niches that are working" summary.

## Limits to know
- The free API quota is 10,000 units/day; one keyword search costs 100, so ~70 keywords per run. If you add many more, the run stops early and saves partial results.
- YouTube search doesn't return every video on the platform, so this finds the big hitters that surface for your keywords, not literally every channel.
- "Faceless" is an automatic guess from thumbnail frames (OpenCV face detection). Cartoon/AI faces can fool it either way — check by eye.
- With the strict 10M rule some days may have zero matches; that's normal. Lower `min_views` to see more.
