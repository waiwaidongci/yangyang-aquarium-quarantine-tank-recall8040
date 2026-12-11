"""Regression tests for the shared count baseline and issue bulletin conventions."""
from http.client import HTTPConnection
import itertools
import json
from pathlib import Path
import time
from tempfile import TemporaryDirectory
import unittest
from threading import Thread

from service.application import Application
from service.domain.bulletin import parse_issue_spec, plan_convention
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from service.http_api import ApiServer
from service.snapshot import create as create_snapshot
from service.snapshot_report import inspect as inspect_snapshot
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY


TANKS = ["east", "west", "reserve"]
SHEETS = [
    {"sheet_id": "s1", "counts": {"east": 2, "west": 5, "reserve": 1}},
    {"sheet_id": "s2", "counts": {"east": 2, "west": 6, "reserve": 2}},
    {"sheet_id": "s3", "counts": {"east": 3, "west": 5, "reserve": 2}},
    {"sheet_id": "s4", "counts": {"east": 3, "west": 6, "reserve": 1}},
]
HALLS = [
    {"hall_id": "east-hall", "tanks": ["east"], "max_gap": 1},
    {"hall_id": "west-hall", "tanks": ["west"], "max_gap": 1},
]


def issue_data(issue_id="issue-example", **overrides):
    data = {
        "issue_id": issue_id,
        "session_id": "round-1",
        "tanks": TANKS,
        "reserve_tank": "reserve",
        "sheets": SHEETS,
        "halls": HALLS,
    }
    data.update(overrides)
    return data


def convention_pairs(convention, index):
    return [
        (item["low"], item["high"])
        for item in convention["ranges_by_sheet"][index]["ranges"]
    ]


def assert_convention_is_valid(testcase, spec, convention, prior_convention=None):
    sheets = spec["sheets"]
    halls = convention["halls"]
    for index, sheet in enumerate(sheets):
        pairs = convention_pairs(convention, index)
        testcase.assertEqual(len(pairs), len(halls))
        for hall, (low, high), item in zip(
                halls, pairs, convention["ranges_by_sheet"][index]["ranges"]):
            total = sum(sheet["counts"][tank] for tank in hall["tanks"])
            testcase.assertLessEqual(low, total)
            testcase.assertLessEqual(total, high)
            testcase.assertLessEqual(high - low, hall["max_gap"])
            testcase.assertEqual(item["span"], high - low)

        compatible_reserves = set()
        for candidate in sheets:
            ok = True
            for hall, (low, high) in zip(halls, pairs):
                total = sum(candidate["counts"][tank] for tank in hall["tanks"])
                if not low <= total <= high:
                    ok = False
                    break
            if prior_convention is not None and ok:
                old_pairs = [
                    (item["low"], item["high"])
                    for item in prior_convention["ranges_by_sheet"][index]["ranges"]
                ]
                for old_hall, (low, high) in zip(prior_convention["halls"], old_pairs):
                    total = sum(candidate["counts"][tank] for tank in old_hall["tanks"])
                    if not low <= total <= high:
                        ok = False
                        break
            if ok:
                compatible_reserves.add(tuple(candidate["counts"][t] for t in spec["secret_tanks"]))
        testcase.assertGreaterEqual(
            len(compatible_reserves), 2,
            f"Sheet {sheet['sheet_id']} pair does not hide the reserve count",
        )


class CountBaselineTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "aquarium.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.app.dispatch("start-aquarium-full-count", {
            "session_id": "round-1",
            "tanks": TANKS,
            "counts": {"east": 2, "west": 5, "reserve": 1},
        })

    def test_three_partial_rounds_keep_east_baseline_until_explicit_zero(self):
        reports = [
            {"west": 6},
            {"west": 5},
            {"reserve": 1},
        ]
        result = None
        for report in reports:
            result = self.app.dispatch("report-aquarium-tank-counts", {
                "session_id": "round-1", "counts": report,
            })[0]
            self.assertEqual(result["counts"]["east"], 2)

        self.assertEqual(result["retained_tanks"], ["east", "west"])
        self.assertEqual(result["counts"], {"east": 2, "west": 5, "reserve": 1})

        zeroed = self.app.dispatch("report-aquarium-tank-counts", {
            "session_id": "round-1", "counts": {"east": 0},
        })[0]
        self.assertEqual(zeroed["counts"]["east"], 0)
        self.assertEqual(zeroed["zero_reported_tanks"], ["east"])
        self.assertEqual(zeroed["retained_tanks"], ["reserve", "west"])

    def test_singular_and_row_shapes_are_accepted(self):
        result = self.app.dispatch("report-aquarium-tank-counts", {
            "session_id": "round-1", "tank": "west", "count": 7,
        })[0]
        self.assertEqual(result["counts"]["west"], 7)
        result = self.app.dispatch("report-aquarium-tank-counts", {
            "session_id": "round-1",
            "counts": [{"tank": "reserve", "count": 3}],
        })[0]
        self.assertEqual(result["counts"]["reserve"], 3)

    def test_invalid_or_unknown_count_does_not_change_baseline(self):
        before = self.app.dispatch("get-aquarium-count-baseline", {"session_id": "round-1"})[0]
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("report-aquarium-tank-counts", {
                "session_id": "round-1", "counts": {"east": False},
            })
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("report-aquarium-tank-counts", {
                "session_id": "round-1", "counts": {"unknown-tank": 4},
            })
        self.assertEqual(caught.exception.status, 422)
        after = self.app.dispatch("get-aquarium-count-baseline", {"session_id": "round-1"})[0]
        self.assertEqual(after["counts"], before["counts"])
        self.assertEqual(after["revision"], before["revision"])

    def test_baseline_survives_restart_and_consistent_snapshot_on_another_machine(self):
        self.app.dispatch("report-aquarium-tank-counts", {
            "session_id": "round-1", "counts": {"west": 5},
        })
        restarted = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        baseline = restarted.dispatch("get-aquarium-count-baseline", {"session_id": "round-1"})[0]
        self.assertEqual(baseline["counts"], {"east": 2, "west": 5, "reserve": 1})

        archive = Path(self.directory.name) / "moved-aquarium.sqlite3"
        create_snapshot(self.path, archive)
        report = inspect_snapshot(archive)
        self.assertTrue(report["valid"])
        self.assertIn("aquarium_count_sessions", report["table_rows"])
        self.assertEqual(report["table_rows"]["aquarium_count_sessions"], 1)

        moved = Application(archive, configure, ACTIONS, REPLAY_ACTIONS)
        moved_baseline = moved.dispatch("get-aquarium-count-baseline", {"session_id": "round-1"})[0]
        self.assertEqual(moved_baseline["counts"], baseline["counts"])

        published = moved.dispatch("publish-aquarium-count-bulletin", issue_data())[0]
        self.assertEqual(published["announcement"]["ranges"][0],
                         {"hall_id": "east-hall", "low": 2, "high": 2})
        self.assertEqual(published["announcement"]["ranges"][1],
                         {"hall_id": "west-hall", "low": 5, "high": 6})


class ConventionPlanningTests(unittest.TestCase):
    def test_example_selects_tradeoff_and_every_trial_pair_is_private(self):
        spec = parse_issue_spec(issue_data())
        convention = plan_convention(spec)
        assert_convention_is_valid(self, spec, convention)

        first_sheet = convention["ranges_by_sheet"][0]["ranges"]
        self.assertEqual(
            [(row["hall_id"], row["low"], row["high"]) for row in first_sheet],
            [("east-hall", 2, 2), ("west-hall", 5, 6)],
        )
        self.assertEqual(convention["selection"]["max_spans"], [0, 1])
        self.assertEqual(
            convention["selection"]["priority_frontier"],
            [
                {"priority": "east-hall", "max_spans": [0, 1]},
                {"priority": "west-hall", "max_spans": [1, 0]},
            ],
        )

    def test_selected_plan_is_pareto_optimal_against_all_small_print_methods(self):
        spec = parse_issue_spec(issue_data())
        convention = plan_convention(spec)
        selected = tuple(convention["selection"]["max_spans"])

        def interval_options(total, values, limit):
            return [(low, high) for low in values if low <= total
                    for high in values if high >= total and high - low <= limit]

        values = [
            sorted({sheet["counts"]["east"] for sheet in SHEETS}),
            sorted({sheet["counts"]["west"] for sheet in SHEETS}),
        ]
        options_by_sheet = []
        for index, sheet in enumerate(SHEETS):
            east_options = interval_options(sheet["counts"]["east"], values[0], 1)
            west_options = interval_options(sheet["counts"]["west"], values[1], 1)
            choices = [(east, west) for east in east_options for west in west_options]
            options_by_sheet.append(choices)

        feasible_vectors = set()
        for plan in itertools.product(*options_by_sheet):
            valid = True
            for index, (east_pair, west_pair) in enumerate(plan):
                reserves = set()
                for candidate in SHEETS:
                    if (east_pair[0] <= candidate["counts"]["east"] <= east_pair[1]
                            and west_pair[0] <= candidate["counts"]["west"] <= west_pair[1]):
                        reserves.add(candidate["counts"]["reserve"])
                if len(reserves) < 2:
                    valid = False
                    break
            if valid:
                vector = (max(pair[0][1] - pair[0][0] for pair in plan),
                          max(pair[1][1] - pair[1][0] for pair in plan))
                feasible_vectors.add(vector)

        self.assertIn((0, 1), feasible_vectors)
        self.assertIn((1, 0), feasible_vectors)
        for vector in feasible_vectors:
            dominates = (vector[0] <= selected[0] and vector[1] <= selected[1]
                         and vector != selected)
            self.assertFalse(dominates, f"{vector} dominates selected {selected}")

    def test_no_qualified_method_rejects_whole_issue(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "bad.sqlite3", configure, ACTIONS, REPLAY_ACTIONS)
        bad = issue_data(
            issue_id="impossible",
            session_id=None,
            sheets=[
                {"sheet_id": "a", "counts": {"east": 0, "west": 0, "reserve": 0}},
                {"sheet_id": "b", "counts": {"east": 1, "west": 1, "reserve": 1}},
            ],
            halls=[
                {"hall_id": "east-hall", "tanks": ["east"], "max_gap": 0},
                {"hall_id": "west-hall", "tanks": ["west"], "max_gap": 0},
            ],
        )
        with self.assertRaises(ServiceError) as caught:
            app.dispatch("publish-aquarium-count-bulletin", bad)
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.code, "bulletin_unprintable")
        with app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bulletin_issues").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bulletin_prints").fetchone()[0], 0)


class BulletinPublicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "bulletin.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.app.dispatch("start-aquarium-full-count", {
            "session_id": "round-1", "tanks": TANKS,
            "counts": {"east": 2, "west": 5, "reserve": 1},
        })
        self.data = issue_data()

    def publish(self, key=None):
        return self.app.dispatch("publish-aquarium-count-bulletin", self.data, key)

    def test_documented_bulletin_scenario_plays_end_to_end(self):
        steps = load_steps(FIXTURE_DIRECTORY / "bulletin_demo.json")
        result = play(self.app, steps)
        self.assertEqual(result["passed"], len(steps))

    def test_convention_is_available_before_the_actual_sheet_is_revealed(self):
        data = issue_data("issue-pre-reveal", session_id=None)
        published = self.app.dispatch("prepare-bulletin-issue", data)[0]
        self.assertIsNone(published["announcement"])
        self.assertEqual(len(published["convention"]["ranges_by_sheet"]), 4)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("query-bulletin-announcement", {"issue_id": "issue-pre-reveal"})
        self.assertEqual(caught.exception.code, "bulletin_actual_not_revealed")

        revealed = self.app.dispatch("reveal-bulletin-actual", {
            "issue_id": "issue-pre-reveal", "actual_sheet_id": "s1",
        })[0]
        self.assertEqual(revealed["announcement"]["ranges"], [
            {"hall_id": "east-hall", "low": 2, "high": 2},
            {"hall_id": "west-hall", "low": 5, "high": 6},
        ])
        query = self.app.dispatch("query-bulletin-announcement",
                                  {"issue_id": "issue-pre-reveal"})[0]
        self.assertEqual(query["ranges"], revealed["announcement"]["ranges"])

    def test_public_notice_has_only_two_ranges_and_query_is_fast(self):
        published, replayed = self.publish()
        self.assertFalse(replayed)
        self.assertTrue(published["created"])
        self.assertEqual(published["announcement"], {
            "issue_id": "issue-example",
            "edition": 1,
            "ranges": [
                {"hall_id": "east-hall", "low": 2, "high": 2},
                {"hall_id": "west-hall", "low": 5, "high": 6},
            ],
        })

        natural_retry = self.publish()[0]
        self.assertFalse(natural_retry["created"])
        receipt_first, first_key_replayed = self.publish("same-print-key")
        self.assertFalse(first_key_replayed)
        self.assertFalse(receipt_first["created"])
        receipt_retry, replayed = self.publish("same-print-key")
        self.assertTrue(replayed)
        self.assertEqual(receipt_retry["print_id"], receipt_first["print_id"])

        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bulletin_prints").fetchone()[0], 1)

        latencies_ms = []
        result = None
        for _ in range(100):
            started = time.perf_counter()
            result = self.app.dispatch("query-bulletin-announcement",
                                       {"issue_id": "issue-example"})[0]
            latencies_ms.append((time.perf_counter() - started) * 1000)
        latencies_ms.sort()
        self.assertLess(latencies_ms[94], 150.0)
        self.assertEqual(set(result), {"issue_id", "edition", "ranges"})
        self.assertEqual([set(item) for item in result["ranges"]],
                         [{"hall_id", "low", "high"}, {"hall_id", "low", "high"}])

        convention = self.app.dispatch("get-bulletin-convention",
                                      {"issue_id": "issue-example"})[0]["convention"]
        self.assertEqual([row["sheet_id"] for row in convention["ranges_by_sheet"]],
                         ["s1", "s2", "s3", "s4"])

    def test_supplement_is_jointly_private_idempotent_and_original_issue_stays_first(self):
        self.publish()
        supplement = {
            "issue_id": "issue-example",
            "halls": [
                {"hall_id": "east-hall", "tanks": ["west"], "max_gap": 1},
                {"hall_id": "west-hall", "tanks": ["east"], "max_gap": 1},
            ],
        }
        first_supplement, first_replayed = self.app.dispatch(
            "publish-bulletin-supplement", supplement)
        self.assertTrue(first_supplement["created"])
        self.assertFalse(first_replayed)
        self.assertEqual(first_supplement["edition"], 2)

        retry, retry_replayed = self.app.dispatch(
            "publish-bulletin-addendum", supplement)
        self.assertFalse(retry["created"])
        self.assertFalse(retry_replayed)
        self.assertEqual(retry["edition"], 2)

        first = self.app.dispatch("get-bulletin-convention", {
            "issue_id": "issue-example", "edition": 1})[0]["convention"]
        second = self.app.dispatch("get-bulletin-convention", {
            "issue_id": "issue-example", "edition": 2})[0]["convention"]
        spec = parse_issue_spec(self.data)
        assert_convention_is_valid(self, spec, second, prior_convention=first)

        with self.app.storage.connection() as db:
            editions = db.execute(
                "SELECT edition,kind FROM bulletin_prints ORDER BY edition"
            ).fetchall()
            self.assertEqual([tuple(row) for row in editions],
                             [(1, "first"), (2, "supplement")])

        original = self.app.dispatch("query-bulletin-announcement",
                                     {"issue_id": "issue-example"})[0]
        self.assertEqual(original["edition"], 1)
        self.assertEqual(original["ranges"], [
            {"hall_id": "east-hall", "low": 2, "high": 2},
            {"hall_id": "west-hall", "low": 5, "high": 6},
        ])

        addendum_notice = self.app.dispatch("query-bulletin-announcement", {
            "issue_id": "issue-example", "edition": 2})[0]
        self.assertEqual(addendum_notice["edition"], 2)
        self.assertEqual(addendum_notice["ranges"], [
            {"hall_id": "east-hall", "low": 5, "high": 6},
            {"hall_id": "west-hall", "low": 2, "high": 2},
        ])

    def test_impossible_supplement_leaves_first_print_available(self):
        self.publish()
        bad_supplement = {
            "issue_id": "issue-example",
            "halls": [
                {"hall_id": "east-hall", "tanks": ["west"], "max_gap": 0},
                {"hall_id": "west-hall", "tanks": ["east"], "max_gap": 0},
            ],
        }
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("publish-bulletin-supplement", bad_supplement)
        self.assertEqual(caught.exception.code, "supplement_unprintable")
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bulletin_prints").fetchone()[0], 1)
        original = self.app.dispatch("get-bulletin-announcement",
                                     {"issue_id": "issue-example"})[0]
        self.assertEqual(original["edition"], 1)
        self.assertEqual(original["ranges"][0]["low"], 2)


class BulletinHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Application(Path(self.directory.name) / "http.sqlite3",
                               configure, ACTIONS, REPLAY_ACTIONS)
        self.app.dispatch("start-aquarium-full-count", {
            "session_id": "round-1", "tanks": TANKS,
            "counts": {"east": 2, "west": 5, "reserve": 1},
        })
        self.app.dispatch("publish-aquarium-count-bulletin", issue_data())
        self.api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.api.server_close)
        self.worker = Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.api.shutdown)

    def get_json(self, path):
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("GET", path)
        response = conn.getresponse()
        body = json.loads(response.read())
        self.assertEqual(response.status, 200, body)
        return body

    def test_public_routes_expose_notice_convention_and_baseline(self):
        notice = self.get_json("/v1/bulletins/issue-example")
        self.assertEqual(notice["ranges"][0],
                         {"hall_id": "east-hall", "low": 2, "high": 2})
        alias = self.get_json("/v1/announcements/issue-example")
        self.assertEqual(alias, notice)
        convention = self.get_json("/v1/bulletins/issue-example/convention")
        self.assertEqual(len(convention["convention"]["ranges_by_sheet"]), 4)
        baseline = self.get_json("/v1/count-sessions/round-1")
        self.assertEqual(baseline["counts"]["east"], 2)
        unknown = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(unknown.close)
        unknown.request("GET", "/v1/bulletins/missing")
        response = unknown.getresponse()
        self.assertEqual(response.status, 404)
        self.assertEqual(json.loads(response.read())["error"]["code"], "bulletin_issue_unknown")


if __name__ == "__main__":
    unittest.main()
