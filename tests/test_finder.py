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

    def test_giants_do_not_push_out_smaller_channels_of_other_ages_or_from_the_usa(self):
        old = [{"id": i, "long_28d": 10**9, "channel_age_days": 4000, "country": "IN"} for i in range(500)]
        extra = [{"id": "us", "long_28d": 30_000, "channel_age_days": 4000, "country": "US"}, {"id": "year", "long_28d": 30_000, "channel_age_days": 300, "country": "IN"}]
        ids = {c["id"] for c in f.keep_best(old + extra, True)}
        self.assertTrue({"us", "year"} <= ids)
        self.assertEqual(len(ids), f.MAX_LONG + 2)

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
        lands, aged = set(), set()
        for run in range(f.AGED_FIRST + 16):
            plan = f.plan_searches(niches, state, topics)
            self.assertLessEqual(len(plan), f.BUDGET["search"])
            self.assertEqual({len(p) for p in plan}, {7})
            if run < f.AGED_FIRST:
                aged |= {(p[0], p[3]) for p in plan if p[2] == "channel"}
                self.assertFalse([p for p in plan if p[2] == "short"])
                continue
            lands |= {p[4] for p in plan if p[5] and p[2] != "channel" and p[6] == "viewCount"}
            for n in niches:                       # niches marked long: long-form in the USA only, every day
                if n.get("long"):
                    self.assertEqual({(p[2] != "short", p[4]) for p in plan if p[0] == n["id"]}, {(True, "US")})
        self.assertEqual(len(lands), 16)
        self.assertEqual(len(aged), len(niches) * 4)     # every niche and age within the first runs

    def test_new_channels_found_by_age_come_first_and_dead_ones_are_left_out(self):
        made_at = f.datetime.fromtimestamp((T - 300) * 86400, f.timezone.utc).isoformat()
        info = {c: {"id": c, "snippet": {"title": c, "publishedAt": made_at}, "statistics": {"viewCount": str(v)}}
                for c, v in (("big", 9_000_000), ("ok", 90_000), ("dead", 900), ("video", 10), ("known", 10**8))}
        C = f.Counter
        got = f.pick_new({"video": C(a=5), "known": C(a=9)}, {"ok": C(a=1), "big": C(a=1), "dead": C(a=1), "known": C(a=1)}, {"known": ("a", {})}, info)
        self.assertEqual(got, [("big", "a"), ("ok", "a"), ("video", "a")])

    def test_first_videos_of_any_kind_and_long_form(self):
        r = f.first_videos([("s", 20000.5, 5)], [("b", 20100.5, 5), ("a", 20050.5, 5)])
        self.assertEqual((r["start"], r["first"]), ("2024-10-04", "2024-11-23"))
        self.assertEqual(f.first_videos([], []), {"start": None, "first": None})

    def test_year_scan_reads_long_form_channels_from_the_start(self):
        ups = [(f"v{i}", T - 5 - 40 * i) for i in range(20)]     # 765 days, all long-form
        asked = []
        real = f.uploads_since, f.video_stats, f.video_texts
        f.uploads_since = lambda c, days, pages: asked.append(days) or ([u for u in ups if T - u[1] <= days], True)
        f.video_stats = lambda ids: ({v: (200_000 if v == "v10" else 500, 600) for v in ids}, True)
        f.video_texts = lambda ids: {v: {"title": v} for v in ids}
        try:
            info = {"x": {"statistics": {"videoCount": "20"}}, "big": {"statistics": {"videoCount": "5000"}}}
            pool = {c: ("n", {"long_28d": 50_000}) for c in info}
            self.assertEqual(f.scan_years(["x", "big"], info, pool), 2)
        finally:
            f.uploads_since, f.video_stats, f.video_texts = real
        self.assertEqual(sorted(asked), [365, 36500])
        first = f.datetime.fromtimestamp((T - 765) * 86400, f.timezone.utc).strftime("%Y-%m-%d")
        self.assertEqual(pool["x"][1]["rise"], {"start": first, "first": first})
        self.assertNotIn("rise", pool["big"][1])
        self.assertEqual(pool["x"][1]["year"]["nl365"], pool["big"][1]["year"]["nl365"])
        self.assertLess(max(pool["x"][1]["year"]["lm"]), 200_000)     # older videos stay out of the year

    def test_scan_order_saves_room_for_channels_never_scanned(self):
        life = {f"l{i}": ("n", {"long_28d": 50_000 + i}) for i in range(f.YEAR_SCANS + 50)}
        rest = {f"s{i}": ("n", {"views_28d": 10**9}) for i in range(100)}
        pool = {**life, **rest}
        todo = f.year_todo(pool, {c: {"statistics": {"videoCount": "10"}} for c in pool})
        self.assertEqual((len(todo), len(set(todo))), (len(pool), len(pool)))
        self.assertEqual(sum(c in life for c in todo[:f.YEAR_SCANS * 4 // 5]), f.YEAR_SCANS * 4 // 5)
        self.assertGreater(sum(c in rest for c in todo[:f.YEAR_SCANS]), 0)
        done = {"a": ("n", {"long_28d": 50_000, "rise": {"start": None, "first": None}, "year": {"at": T - 3}})}
        self.assertEqual(f.year_todo(done, {"a": {"statistics": {"videoCount": "10"}}}), [])


if __name__ == "__main__":
    unittest.main()
