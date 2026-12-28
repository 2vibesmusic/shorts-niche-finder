import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import old_counts as o

ID = "UC" + "a" * 22
TODAY = date(2026, 12, 28)


class OldCounts(unittest.TestCase):
    def test_reads_only_the_own_header(self):
        other = '"subscriberCountText":{"simpleText":"22.3M subscribers"}'
        for head, want in (('"pageHeaderRenderer":{"metadataParts":[{"text":{"content":"875k subscribers"}}]}', 875_000),
                           ('"c4TabbedHeaderRenderer":{"subscriberCountText":{"accessibility":{"label":"1.04 million subscribers"}}}', 1_040_000),
                           ('<span class="yt-subscription-button-subscriber-count-branded-horizontal" title="197,975">', 197_975)):
            self.assertEqual(o.count(ID + other + head, ID), want)
        self.assertIsNone(o.count(ID + other, ID))
        self.assertIsNone(o.count('"pageHeaderRenderer":{"metadataParts":[{"text":{"content":"875k subscribers"}}]}', ID))    # page of another channel

    def test_finds_the_day_a_mark_was_passed_with_few_pages(self):
        days = [f"{y}{m:02}15" for y in range(2020, 2027) for m in range(1, 13)][:83]
        asked = []

        def read(day):
            asked.append(day)
            return None if day == "20230615" else 2000 * (days.index(day) + 1)      # passes 100K at index 49
        got = o.search(days, 166_000, read, TODAY)
        self.assertLessEqual(len(asked), o.PAGES)
        lo, hi = max(d for d, s in got.items() if s < 100_000), min(d for d, s in got.items() if s >= 100_000)
        self.assertLess(lo, hi)
        self.assertLessEqual((o.as_date(hi) - o.as_date(lo)).days, 100)
        self.assertEqual(o.search([], 5000, read, TODAY), {})

    def test_unreadable_pages_do_not_run_forever(self):
        asked = []
        o.search([f"2024{m:02}01" for m in range(1, 13)] * 5, 10**6, lambda d: asked.append(d), TODAY)
        self.assertLessEqual(len(asked), o.PAGES)

    def test_misread_counts_are_dropped(self):
        self.assertEqual(o.clean({"20210101": 6_290_000, "20220101": 1_040_000, "20200101": 105_000}, 9_650_000), [["20200101", 105_000], ["20220101", 1_040_000]])

    def test_long_form_first_and_no_repeats(self):
        c = lambda i, l, s=20_000: {"id": i, "long_28d": l, "views_28d": 9, "subscribers": s}
        r = {"niches": [{"channels": [c("short", 0), c("small", 10**6, 500), c("long", 50_000), c("big", 90_000), c("done", 10**7), c("old", 10**7)]}]}
        got = o.queue(r, {"done": {"t": "2026-12-01"}, "old": {"t": "2026-01-01"}}, TODAY)
        self.assertEqual([x["id"] for x in got], ["big", "long", "short", "old"])


if __name__ == "__main__":
    unittest.main()
