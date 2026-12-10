# Viral Shorts Niche Finder

A board of YouTube Shorts niches (3D animation, 2D animation, Roblox, Minecraft, viral clips, animal channels and more),
ranked by how many views their top channels pulled in the last 7 or 30 days. Open a niche to see its **top 20 channels**,
their top Shorts as thumbnails, and filter by views (default 50M+), channel age and faceless.

Everything runs on **GitHub Actions**, every day at 2:00 PM IST (just after the free API quota resets). Nothing runs on your PC.

- Dashboard: `index.html` (reads `results/latest.json`)
- Data: `results/latest.json`, daily copies in `results/history/`, a short table in `results/latest.md`
- Niches and their search keywords: [`niches.json`](niches.json) (edit on GitHub to add or change niches)

## One-time setup
1. **YouTube API key (free):** console.cloud.google.com → enable **YouTube Data API v3** → Credentials → Create API key.
   Tip: under the key's *API restrictions*, allow only YouTube Data API v3.
2. **Save it as a repo secret** (run in a terminal, paste the key when asked):
   `gh secret set YT_API_KEY --repo 2vibesmusic/shorts-niche-finder`
3. **Run:** Actions → *Find viral Shorts niches* → Run workflow. Results appear in ~10–15 minutes.

## How it works
1. Searches YouTube for each niche's keywords (Shorts, sorted by views; one keyword over 30 days, the rest over 7 days).
2. Picks the 30 channels per niche whose Shorts showed up with the most views.
3. For each, reads every Short uploaded in the last 30 days and adds up views for 7 and 30 days.
4. Guesses "faceless" from sample frames (OpenCV face detection: a guess, check by eye).

## Limits
- Free quota: 10,000 units/day; a run uses about 7,500. If it runs out the run saves what it measured and marks it partial.
- "Views in 7 days" = current views of the Shorts the channel uploaded in the last 7 days (YouTube does not give per-day views of other people's channels).
- YouTube search does not list every video, so this finds the channels that surface for each niche's keywords.
