# YouTube Niche Finder

Finds YouTube niches with room to grow, for Shorts and long-form. Runs by itself on **GitHub Actions** every day at 2:00 PM IST. Nothing runs on your PC.

Dashboard: https://2vibesmusic.github.io/shorts-niche-finder/

## What it shows
- **Niches:** a scope score out of 100 for every niche, with answers to "Will the views last?", "Can a new channel grow?" and "What does it take?". Change format, country or faceless and the score is recalculated for that choice.
- **Niche search:** type a niche (horror, roblox), pick how long ago the channels were made (3 months, 1, 2 or 5 years) and a country. You get the long-form channels of that age that do well today: first from that country, then channels with no country set, then the rest. Above them, for the whole niche: how long growing usually takes, whether it is long-term, and whether it is evergreen.
- **Channels:** every tracked channel, filtered by growing fast, evergreen, new, small, country, views (7 days, 28 days, 3 months, 1 year) and more. Download as CSV.
- **Channel page:** views gained per day, views by month, and similar channels pulling about the same views.
- **Breakout videos:** uploads with at least 5 times their channel's typical views.
- **New niche ideas:** topics that small and new channels already win with and that are not in your niche list yet.

## Scope score
| Part | Weight | Measured by |
|---|---:|---|
| Demand | 30 | 28-day views of a typical channel in the niche |
| Room for new | 25 | share of the big channels that are under 1 year old or under 100K subs |
| Momentum | 20 | views gained this week against the week before |
| Low competition | 15 | rivals' subscribers, uploads per week, share of the top 5 |
| Evergreen | 10 | share of new views that come from older videos |

65+ is good scope, 50–64 possible, under 50 hard. Only channels that clearly match the niche count, and momentum is compared with all tracked channels. It is an estimate for comparing niches, not a promise: the tool searches for the most-viewed videos, so it sees winners more than failures.

## Files
- `niches.json`: niches and search keywords. Add a niche here and the next run fills it. `"long": true` means it is searched only for long-form in the USA, which costs 1 search a day.
- `countries.json`: countries searched (one a day, in turn) and the keywords in each language.
- `finder.py`: the daily run. `python finder.py --rebuild` recalculates results from saved data without the API.
- `results/latest.json`: data for the dashboard. `results/track.json`: daily total views and subscribers. `results/history/`: a smaller copy of each day.
- `tests/`: `python -m unittest discover tests`

## One-time setup
1. **YouTube API key (free):** console.cloud.google.com → enable **YouTube Data API v3** → Credentials → Create API key. Under *API restrictions*, allow only YouTube Data API v3.
2. **Save it as a repo secret:** `gh secret set YT_API_KEY --repo 2vibesmusic/shorts-niche-finder`
3. **Run:** Actions → *Find YouTube niches* → Run workflow.

## Each daily run
1. About 95 searches: 36 for channels by the time they were made (each niche and age in turn, USA), 20 for long-form videos in the USA, 18 worldwide Shorts, 18 in the next country's own language, and 3 rising topics. The first 3 runs use nearly all of them for channels by age, to fill every niche.
2. A snapshot of every channel's total views and subscribers. Growth is the difference between snapshots.
3. Views of the videos uploaded in the last 30 days, for as many channels as the quota allows, oldest numbers first.
4. A 12-month scan of up to 300 channels, biggest first. Every channel is scanned again after 28 days. Long-form channels with up to 1,000 uploads are read once from their first video, because many were made years before they started.

## Limits
- YouTube's free quota per day is 100 searches, 10,000 video-stats calls and 10,000 units for the rest. The run stays below each. A second run on the same day will mostly run out.
- Growth against the week before needs about 2 weeks of snapshots, and the full evergreen test needs 3 weeks.
- "Views in 28 days" = current views of the videos uploaded in those 28 days. YouTube does not publish daily views of other channels.
- A year scan reads at most 500 uploads, so very busy channels are covered for fewer months. The dashboard says so.
- "Channel check" on the page reads one channel live from YouTube with a key you paste once; it is kept only in that browser. Upload dates and views are real. The time to 10K, 100K or 1M subscribers is an estimate, because YouTube does not publish old counts: against 37 real old counts of 22 channels, a typical answer was off by about a quarter.
- `old_counts.py` runs every night (workflow "Collect old subscriber counts"). It reads the real old subscriber counts of tracked channels from pages saved by the Internet Archive into `results/old_subs.json`, long-form channels first. Channel check uses them instead of the estimate wherever they exist. It needs no key.
- "Time to grow" is the typical age of the channels that have about 10K, 100K or 1M subscribers now. It counts only channels that do well today, so a new channel should expect it to take longer.
- Country is what the channel set on YouTube, and many leave it empty. Faceless is a guess from sample frames. Videos up to 3 minutes count as Shorts.
