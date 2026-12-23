"""Run with: python -m unittest discover tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import finder as f

T = f.TODAY


class Finder(unittest.TestCase):
    def test_both_duration_formats(self):
        self.assertEqual(f.seconds("PT1M3S"), 63)
        self.assertEqual(f.seconds("63s"), 63)
        self.assertEqual(f.seconds("3.5s"), 3.5)
        self.assertEqual(f.seconds(""), 10**9)

    def test_growth_needs_a_week(self):
        self.assertIsNone(f.growth([[T - 3, 100, 1], [T, 200, 2]]))
        self.assertIsNone(f.growth([]))

    def test_growth_compares_two_weeks(self):
        pts = [[T - 14, 0, 100], [T - 7, 700, 150], [T, 2100, 250]]
        g = f.growth(pts)
        self.assertEqual((g["g7"], g["gp"], g["s7"]), (1400, 700, 100))
        self.assertEqual(len(g["spark"]), 14)
        self.assertNotIn("g28", g)

    def test_short_earlier_week_is_scaled(self):
        g = f.growth([[T - 12, 0, 1], [T - 7, 500, 1], [T, 1200, 1]])
        self.assertEqual(g["gp"], 700)

    def test_growth_28_days_and_hidden_subscribers(self):
        g = f.growth([[T - 28 + i, i * 10, None] for i in range(29)])
        self.assertEqual(g["g28"], 280)
        self.assertNotIn("s7", g)

    def test_old_video_share(self):
        pts = [[T - 28, 0, 1], [T, 1000, 1]]
        self.assertEqual(f.old_share([("a", T - 2, 250)], [], pts)["share"], 0.75)
        self.assertIsNone(f.old_share([], [], [[T - 3, 0, 1], [T, 10, 1]]))

    def test_year_only_judges_months_that_were_read(self):
        rows = [(str(i), T - 5 - 30.42 * i, 100) for i in range(4)]
        y = f.year_numbers(rows, [], 120)
        self.assertEqual((y["active"], y["of"]), (4, 4))
        self.assertEqual(y["s90"], 300)

    def test_thinning_keeps_recent_days(self):
        pts = f.thin([[T - i, 1, 1] for i in range(500, -1, -1)])
        self.assertEqual(sum(T - p[0] <= 35 for p in pts), 36)
        self.assertLess(len(pts), 95)

    def test_long_form_and_young_channels_stay_in_the_pool(self):
        big = [{"id": i, "views_30d": 1000 + i, "channel_age_days": 900} for i in range(f.MAX_POOL + 10)]
        extra = [{"id": "long", "views_30d": 0, "long_28d": 5, "channel_age_days": 900}, {"id": "young", "views_30d": 1, "channel_age_days": 9}]
        ids = {c["id"] for c in f.keep_best(big + extra)}
        self.assertTrue({"long", "young"} <= ids)
        self.assertEqual(len(ids), f.MAX_POOL + 2)

    def test_scheduled_run_skips_only_on_the_same_quota_day(self):
        now = f.ts("2026-12-23T12:00:00Z")
        full = {"run_at": "2026-12-23T08:12:00+00:00", "quota": {"main": 8000}}
        self.assertTrue(f.already_ran(full, now))
        self.assertFalse(f.already_ran({**full, "run_at": "2026-12-23T07:30:00+00:00"}, now))
        self.assertFalse(f.already_ran({**full, "quota": {"main": 50}}, now))
        self.assertFalse(f.already_ran({"run_at": "2026-12-23T08:12:00+00:00", "quota_used": 9500}, now))

    def test_on_topic_matches_singular_and_skips_news(self):
        words = f.niche_words({"id": "facts", "name": "Facts", "keywords": ["history facts", "did you know"]}, {})
        ch = lambda name: {"channel": name, "channel_created": "2020-01-01"}
        self.assertTrue(f.enrich(ch("The Fact"), words, [])["on_topic"])
        self.assertFalse(f.enrich(ch("CNN"), words, [])["on_topic"])

    def test_searches_fit_the_free_quota(self):
        niches = f.json.loads((f.ROOT / "niches.json").read_text(encoding="utf-8"))
        topics = [{"term": f"t{i}", "known": False} for i in range(20)]
        state = {"cursor": {}}
        lands = set()
        for _ in range(8):
            plan = f.plan_searches(niches, state, topics)
            self.assertLessEqual(len(plan), f.BUDGET["search"])
            lands |= {p[4] for p in plan if p[5]}
        self.assertEqual(len(lands), 16)


if __name__ == "__main__":
    unittest.main()
