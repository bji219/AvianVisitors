"""The frame collage's species cap, with one slot kept for a rare visitor.

A busy station (PowellCt) hears far more species than a 7.3" collage can
draw legibly. cap_species keeps the most-heard birds plus the rarest recent
visitor -- rare for that yard, by how few days it was heard in the last
month -- while guarding the rare slot against BirdNET's one-off false IDs.
"""

import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FRAME = ROOT / "frame"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cap = load_module("species_cap", FRAME / "species_cap.py").cap_species


def sp(sci, n, conf=0.9, last="2026-11-07 08:00"):
    return {"sci": sci, "com": sci.upper(), "n": n, "best_conf": conf, "last_seen": last}


class SpeciesCapTests(unittest.TestCase):
    def test_under_the_cap_is_unchanged(self):
        birds = [sp("a", 5), sp("b", 1)]
        self.assertEqual(cap(birds, 8, {}), (birds, None))

    def test_cap_of_zero_means_off(self):
        birds = [sp(str(i), i + 1) for i in range(12)]
        self.assertEqual(cap(birds, 0, {})[0], birds)

    def test_keeps_most_heard_plus_the_rarest(self):
        birds = [sp(f"s{i}", 20 - i) for i in range(10)]            # s0 most heard
        rarity = {f"s{i}": 30 for i in range(10)} | {"s8": 2, "s9": 1}
        kept, rare = cap(birds, 4, rarity)
        self.assertEqual({b["sci"] for b in kept}, {"s0", "s1", "s2", "s9"})
        self.assertEqual(rare["sci"], "s9")

    def test_output_keeps_the_api_order(self):
        birds = [sp("x", 1, 0.9), sp("top", 50), sp("y", 30), sp("z", 2)]
        kept, rare = cap(birds, 3, {"x": 1, "top": 30, "y": 30, "z": 30})
        self.assertEqual(([b["sci"] for b in kept], rare["sci"]), (["x", "top", "y"], "x"))

    def test_rare_slot_needs_two_detections_or_high_confidence(self):
        birds = [sp(f"s{i}", 20 - i) for i in range(8)] + [sp("lone", 1, 0.7)]
        rarity = {f"s{i}": 30 for i in range(8)} | {"s7": 3, "lone": 1}
        self.assertEqual(cap(birds, 4, rarity)[1]["sci"], "s7")
        birds[-1] = sp("lone", 1, 0.85)
        self.assertEqual(cap(birds, 4, rarity)[1]["sci"], "lone")

    def test_no_eligible_rare_fills_with_next_most_heard(self):
        birds = [sp("a", 9), sp("b", 8), sp("c", 7), sp("e", 1, 0.5),
                 sp("d", 1, 0.5, "2026-11-07 09:00")]
        kept, rare = cap(birds, 4, {"d": 1, "e": 1})
        self.assertIsNone(rare)
        self.assertEqual({b["sci"] for b in kept}, {"a", "b", "c", "d"})

    def test_rare_tie_breaks_on_confidence_then_recency(self):
        birds = [sp("a", 9), sp("b", 8), sp("p", 2, 0.81, "2026-11-07 07:00"),
                 sp("q", 2, 0.95, "2026-11-07 06:00"), sp("r", 2, 0.95, "2026-11-07 09:00")]
        self.assertEqual(cap(birds, 3, {"p": 1, "q": 1, "r": 1})[1]["sci"], "r")


class RotationAndStrictRareTests(unittest.TestCase):
    """Mom's yard: the 4 most-heard stay, the rest of the day takes turns, and
    the rare slot only goes to a bird that really is rare there."""

    def setUp(self):
        # t0 most heard ... t3, then 12 regulars r00..r11, all heard daily.
        self.birds = ([sp(f"t{i}", 200 - i) for i in range(4)] +
                      [sp(f"r{i:02}", 20 - i) for i in range(12)])
        self.days = {b["sci"]: 30 for b in self.birds}

    def kept(self, birds, days, turn):
        kept, rare = cap(birds, 8, days, keep_top=4, turn=turn, rare_max_days=3)
        return {b["sci"] for b in kept}, rare

    def test_the_most_heard_stay_every_turn(self):
        for turn in range(6):
            names, _ = self.kept(self.birds, self.days, turn)
            self.assertEqual(len(names), 8)
            self.assertTrue({"t0", "t1", "t2", "t3"} <= names, turn)

    def test_the_rest_take_turns(self):
        seen = set()
        for turn in range(3):   # one day: the 06:00, 12:00 and 18:00 redraws
            names, _ = self.kept(self.birds, self.days, turn)
            seen |= names
        self.assertEqual(seen, {b["sci"] for b in self.birds})
        self.assertNotEqual(self.kept(self.birds, self.days, 0)[0],
                            self.kept(self.birds, self.days, 1)[0])

    def test_no_two_redraws_in_a_day_repeat_when_the_pool_is_short(self):
        # 8 birds waiting for 4 slots: 06:00 and 12:00 show all 8, and 18:00
        # must not be a rerun of 06:00. Real turns are day * 4 + quarter.
        birds = self.birds[:12]
        days = {b["sci"]: 30 for b in birds}
        for day in (739975, 739976):
            sets = [frozenset(self.kept(birds, days, day * 4 + q)[0]) for q in range(3)]
            self.assertEqual(len(set(sets)), 3, day)
            self.assertEqual(sets[0] | sets[1], frozenset(days), day)

    def test_each_day_starts_from_a_different_set(self):
        firsts = {frozenset(self.kept(self.birds, self.days, day * 4)[0])
                  for day in range(739975, 739980)}
        self.assertGreater(len(firsts), 1)

    def test_no_rarity_data_means_no_rare_visitor(self):
        # rarity.py writes {} when birds.db is unreadable: nothing is "rare"
        # then, rather than everything.
        for birds in (self.birds, self.birds[:3]):
            self.assertIsNone(cap(birds, 8, {}, keep_top=4, rare_max_days=3)[1])
        self.assertIsNone(self.kept(self.birds, {"t0": 30}, 0)[1])

    def test_a_regular_never_takes_the_rare_slot(self):
        _, rare = self.kept(self.birds, self.days | {"r11": 4}, 0)
        self.assertIsNone(rare)

    def test_a_truly_rare_bird_takes_the_rare_slot_every_turn(self):
        days = self.days | {"r11": 2}
        for turn in range(4):
            names, rare = self.kept(self.birds, days, turn)
            self.assertEqual(rare["sci"], "r11")
            self.assertIn("r11", names)
            self.assertEqual(len(names), 8)

    def test_a_rare_bird_must_still_pass_the_false_id_guard(self):
        birds = self.birds + [sp("odd", 1, 0.6)]
        _, rare = self.kept(birds, self.days | {"odd": 1}, 0)
        self.assertIsNone(rare)

    def test_a_rare_bird_among_the_most_heard_is_marked_without_a_slot(self):
        names, rare = self.kept(self.birds, self.days | {"t2": 1}, 0)
        self.assertEqual(rare["sci"], "t2")
        self.assertEqual(len(names), 8)

    def test_doubtful_ids_only_fill_slots_nothing_else_can(self):
        birds = self.birds[:4] + [sp("good", 5), sp("weak1", 1, 0.5), sp("weak2", 1, 0.5),
                                  sp("weak3", 1, 0.5), sp("weak4", 1, 0.5)]
        names, _ = self.kept(birds, {b["sci"]: 30 for b in birds}, 0)
        self.assertEqual(len(names), 8)
        self.assertIn("good", names)
        birds.append(sp("good2", 3))
        for turn in range(4):
            names, _ = self.kept(birds, {b["sci"]: 30 for b in birds}, turn)
            self.assertIn("good2", names)

    def test_a_quiet_day_still_marks_a_rare_visitor(self):
        birds = [sp("a", 9), sp("fox", 2)]
        kept, rare = cap(birds, 8, {"a": 30, "fox": 1}, keep_top=4, rare_max_days=3)
        self.assertEqual((kept, rare["sci"]), (birds, "fox"))


class ApiHandlerTests(unittest.TestCase):
    """shoot.py applies the cap where it rewrites the site's recent list."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.shoot = load_module("shoot", FRAME / "shoot.py")
        except ImportError:
            raise unittest.SkipTest("playwright not installed")

    def test_api_handler_caps_the_recent_list(self):
        birds = [sp(f"s{i}", 20 - i) for i in range(10)]
        rarity = {f"s{i}": 30 for i in range(10)} | {"s9": 1}
        handler = self.shoot._make_api_handler(0, 12, None, species=birds,
                                               max_species=4, rarity=rarity)
        sent = {}

        class Route:  # only what the handler touches
            class request:
                url = "http://x/birdnet-api.php?action=recent&hours=12"

            def fulfill(self, **kw):
                sent.update(kw)

        handler(Route())
        names = [b["sci"] for b in json.loads(sent["body"])["species"]]
        self.assertEqual(names, ["s0", "s1", "s2", "s9"])


    def run_handler(self, birds, **kw):
        handler = self.shoot._make_api_handler(0, 12, None, species=birds, **kw)
        sent = {}

        class Route:
            class request:
                url = "http://x/birdnet-api.php?action=recent&hours=12"

            def fulfill(self, **kw):
                sent.update(kw)

        handler(Route())
        return json.loads(sent["body"])["species"]

    def test_a_rare_visitor_is_labelled(self):
        birds = [sp(f"s{i}", 20 - i) for i in range(10)]
        rarity = {f"s{i}": 30 for i in range(10)} | {"s9": 1}
        out = self.run_handler(birds, max_species=4, rarity=rarity,
                               keep_top=2, rare_max_days=3, turn=0)
        labels = {b["sci"]: b.get("label") for b in out}
        self.assertEqual(labels["s9"], "S9\nrare visitor")
        self.assertEqual([k for k, v in labels.items() if v], ["s9"])

    def test_the_old_relative_rare_slot_is_not_labelled(self):
        birds = [sp(f"s{i}", 20 - i) for i in range(10)]
        rarity = {f"s{i}": 30 for i in range(10)} | {"s9": 10}
        out = self.run_handler(birds, max_species=4, rarity=rarity)
        self.assertFalse(any("label" in b for b in out))

    def test_each_redraw_of_the_day_is_its_own_turn(self):
        import datetime as dt
        turn = self.shoot.rotation_turn
        day = [turn(dt.datetime(2026, 12, 25, h, 45)) for h in (5, 11, 17)]
        self.assertEqual(len(set(day)), 3)
        self.assertEqual(turn(dt.datetime(2026, 12, 25, 11, 45)),
                         turn(dt.datetime(2026, 12, 25, 6, 5)))
        self.assertNotEqual(turn(dt.datetime(2026, 12, 25, 5, 45)),
                            turn(dt.datetime(2026, 12, 26, 5, 45)))

if __name__ == "__main__":
    unittest.main()
