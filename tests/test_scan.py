import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch
from urllib.error import URLError

import scan


def issue(number=1, **overrides):
    return {
        "number": number,
        "title": "Sample issue",
        "html_url": f"https://github.com/{scan.REPO}/issues/{number}",
        "state": "open",
        "body": "",
        "labels": [{"name": "Bug"}],
        "updated_at": "2026-12-05T00:00:00Z",
    } | overrides


def pull(number=10, **overrides):
    return {
        "number": number,
        "title": "Sample pull",
        "html_url": f"https://github.com/{scan.REPO}/pull/{number}",
        "state": "open",
        "body": "Fixes #1",
        "updated_at": "2026-12-05T00:00:00Z",
    } | overrides


def snapshot(**overrides):
    return {
        "schema_version": 1,
        "repository": scan.REPO,
        "retrieved_at": "2026-12-05T00:00:00+00:00",
        "issues": [issue()],
        "pulls": [],
        "timelines": {"1": {"complete": True, "events": []}},
        "errors": [],
        "issues_complete": True,
        "pulls_complete": True,
    } | overrides


def http_response(rows, next_url=None):
    response = io.BytesIO(json.dumps(rows).encode())
    response.headers = {"Link": f'<{next_url}>; rel="next"'} if next_url else {}
    return response


class PaginationTests(unittest.TestCase):
    def test_paginates_authenticated_requests_with_api_version_and_timeout(self):
        next_url = scan.API + "/page-two"
        with patch.object(scan, "urlopen", side_effect=[
            http_response([1], next_url), http_response([2]),
        ]) as request:
            self.assertEqual(list(scan.pages("/page-one", "fixture-token")), [1, 2])
        first, second = [call.args[0] for call in request.call_args_list]
        self.assertEqual([first.full_url, second.full_url], [scan.API + "/page-one", next_url])
        self.assertEqual(first.get_header("Authorization"), "Bearer fixture-token")
        self.assertEqual(first.get_header("X-github-api-version"), scan.CONFIG["api_version"])
        self.assertEqual(request.call_args.kwargs, {"timeout": 20})

    def test_page_limit_stops_following_links_and_reports_truncation(self):
        for limit, next_url, truncated in ((1, scan.API + "/next", True), (1, None, False)):
            with self.subTest(next_url=next_url):
                state = {}
                with patch.object(scan, "urlopen", return_value=http_response([1], next_url)) as request:
                    self.assertEqual(list(scan.pages("/first", None, max_pages=limit, state=state)), [1])
                request.assert_called_once()
                self.assertIsNone(request.call_args.args[0].get_header("Authorization"))
                self.assertEqual(state, {"truncated": truncated})

    def test_page_limit_without_state_and_two_pages(self):
        next_url = scan.API + "/page-two"
        with patch.object(scan, "urlopen", side_effect=[http_response([1], next_url), http_response([2])]):
            self.assertEqual(list(scan.pages("/page-one", None, max_pages=2)), [1, 2])
        with patch.object(scan, "urlopen", return_value=http_response([1], next_url)):
            self.assertEqual(list(scan.pages("/page-one", None, max_pages=1)), [1])

    def test_rejects_foreign_and_repeated_next_urls_without_requesting_them(self):
        for next_url in ("https://example.org/next", scan.API + "/first"):
            with (self.subTest(next_url=next_url),
                  patch.object(scan, "urlopen", return_value=http_response([], next_url)) as request):
                with self.assertRaisesRegex(ValueError, "invalid or repeated pagination URL"):
                    list(scan.pages("/first", "fixture-token"))
                request.assert_called_once()

    def test_rejects_non_list_payload(self):
        with (patch.object(scan, "urlopen", return_value=http_response({"message": "API error"})),
              self.assertRaisesRegex(TypeError, "expected a paginated list")):
            list(scan.pages("/first", None))


class RankedTests(unittest.TestCase):
    def test_reproduction_requires_non_placeholder_body_beneath_heading(self):
        for text in ("plain text", "## Reproduction\n<!-- template -->\n_none_".replace("_none_", "none"),
                     "## Steps to reproduce\n_nO ReSpOnSe_\n## Other\nLater", "## Reproducer\nn/a"):
            with self.subTest(text=text):
                self.assertEqual(scan.reproduction_signal(text), "unknown")
        self.assertEqual(scan.reproduction_signal("### Steps to reproduce\nRun example"), "present")

    def test_rank_excludes_assigned_blocked_closed_noise_and_fixing_pr(self):
        data = snapshot(issues=[
            issue(1),
            issue(2, assignee={"login": "example"}),
            issue(3, labels=[{"name": "Blocked"}]),
            issue(4, state="closed"),
            issue(5, labels=[]),
            issue(6, pull_request={}),
            issue(7, labels=[{"name": "Good First Issue"}, {"name": "BUG"}, {"name": "Bug"}],
                  body="## Reproduction\nRun example"),
            issue(8),
        ], pulls=[pull()])
        ranked = scan.rank(data)
        self.assertEqual([row["number"] for row in ranked], [7, 1, 2, 4, 8, 3, 5])
        by_number = {row["number"]: row for row in ranked}
        self.assertEqual(by_number[7]["score"], 10)
        self.assertEqual(by_number[7]["labels"], ["bug", "good first issue"])
        self.assertEqual(by_number[7]["fixing_pr_status"], "unknown")
        self.assertEqual(by_number[1]["exclusions"], ["open_fixing_pr"])
        self.assertEqual(by_number[2]["exclusions"], ["assigned"])
        self.assertEqual(by_number[3]["exclusions"], ["blocked_label", "no_priority_signal"])
        self.assertEqual(by_number[4]["exclusions"], ["not_open"])
        self.assertEqual(by_number[5]["exclusions"], ["no_priority_signal"])
        self.assertEqual(by_number[8]["exclusions"], [])

    def test_fixing_status_checks_origin_state_and_exact_issue_reference(self):
        accepted = {
            "event": "cross-referenced",
            "source": {"issue": pull(11, pull_request={}, body=f"Closes {scan.REPO}#1")},
        }
        rejected = [
            {"event": "cross-referenced", "source": {"issue": pull(12, pull_request={}, state="closed")}},
            {"event": "cross-referenced", "source": {"issue": pull(13, pull_request={}, html_url="https://github.com/other/repo/pull/13")}},
            {"event": "cross-referenced", "source": {"issue": pull(14, pull_request={}, body="Fixes #123")}},
            {"event": "cross-referenced", "source": {"issue": pull(15)}},
            {"event": "commented", "source": {"issue": pull(16, pull_request={})}},
            {"event": "cross-referenced"},
        ]
        data = snapshot(timelines={"1": {"complete": True, "events": rejected}})
        self.assertEqual(scan.fixing_status(1, data), ("none_found", []))
        data["timelines"]["1"]["events"].append(accepted)
        self.assertEqual(scan.fixing_status(1, data), ("confirmed_open", [pull(11)["html_url"]]))
        self.assertEqual(scan.fixing_status(1, snapshot(pulls_complete=False)), ("unknown", []))

    def test_ranked_capture_reads_timelines_only_for_eligible_issue_records(self):
        endpoints = iter([http_response([issue(), issue(2, labels=[]), issue(3, pull_request={})]),
                          http_response([]), http_response([])])
        with patch.object(scan, "urlopen", side_effect=lambda *args, **kwargs: next(endpoints)) as request:
            data = scan.capture(None)
        self.assertEqual([call.args[0].full_url for call in request.call_args_list],
                         [scan.API + scan.ISSUES, scan.API + scan.PULLS,
                          scan.API + scan.TIMELINE.format(number=1)])
        self.assertEqual(data["timelines"], {"1": {"complete": True, "events": []}})
        self.assertEqual(data["errors"], [])

    def test_delta_requires_complete_snapshot_and_tracks_added_removed_changed(self):
        earlier = snapshot(issues=[issue(1), issue(2)], retrieved_at="earlier")
        current = snapshot(issues=[issue(2, title="Edited [unsafe] <tag>"), issue(3)])
        report = scan.report(current, earlier)
        self.assertEqual(report["changes"], {"added": [3], "removed": [1], "changed": [2]})
        text = scan.markdown(report)
        self.assertIn("[#2](https://github.com/fastapi/fastapi/issues/2) Edited unsafe tag", text)
        self.assertIn("- Removed: #1", text)
        status = scan.report(current | {"pulls_complete": False}, earlier)
        self.assertEqual(status["status"], "incomplete")
        self.assertIsNone(status["changes"])
        self.assertIn("Changes unavailable", scan.markdown(status))
        with self.assertRaisesRegex(ValueError, "unsupported snapshot"):
            scan.report(current | {"repository": "other/repo"}, None)
        with self.assertRaisesRegex(ValueError, "unsupported snapshot"):
            scan.report(current | {"schema_version": 2}, None)


class MetadataTests(unittest.TestCase):
    def test_metadata_bounds_and_retains_only_public_triage_fields(self):
        responses = [
            http_response([issue(body="not saved", user={"login": "omit"}), issue(2, pull_request={})],
                          scan.API + "/issues-continuation"),
            http_response([pull()], scan.API + "/pulls-continuation"),
        ]
        with patch.object(scan, "METADATA_ONLY", True), patch.object(scan, "urlopen", side_effect=responses) as request:
            data = scan.capture(None)
            result = scan.report(data, None)
            text = scan.markdown(result)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(data["timelines"], {})
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["candidates"], [])
        self.assertEqual([row["exclusions"] for row in result["exclusions"]], [["referenced_by_open_pr"]])
        self.assertIsNone(result["changes"])
        self.assertEqual(result["issues"], [{
            "number": 1, "url": issue()["html_url"], "title": "Sample issue",
            "updated_at": "2026-12-05T00:00:00Z", "labels": ["bug"], "assigned": False,
        }])
        self.assertEqual(result["pulls"][0]["url"], pull()["html_url"])
        self.assertEqual(result["pulls"][0]["references"], [1])
        self.assertNotIn("body", result["pulls"][0])
        self.assertEqual(result["truncated"], {"issues": True, "pulls": True})
        self.assertIn("up to 1 pages per endpoint (page limit reached)", text)

    def test_metadata_keeps_successful_endpoint_after_peer_failure(self):
        for error in (URLError("unreachable"), KeyError("number")):
            with self.subTest(error=error):
                with patch.object(scan, "METADATA_ONLY", True), patch.object(
                    scan, "urlopen", side_effect=[http_response([issue()]), error]
                ):
                    result = scan.report(scan.capture(None), None)
                    with self.assertRaisesRegex(ValueError, "expected a metadata snapshot"):
                        scan.report(snapshot(), None)
                self.assertEqual(result["status"], "incomplete")
                self.assertEqual([record["number"] for record in result["issues"]], [1])
                self.assertEqual(result["errors"], [{"query": scan.PULLS, "error": str(error)}])


class MetadataDepthTests(unittest.TestCase):
    def capture(self, responses, pages=3):
        with patch.object(scan, "METADATA_ONLY", True), patch.object(scan, "MAX_PAGES", pages), \
                patch.object(scan, "urlopen", side_effect=responses) as request:
            return scan.capture(None), request

    def test_depth_follows_pages_up_to_limit_and_deduplicates_rows(self):
        responses = [
            http_response([issue(1), issue(2)], scan.API + "/i2"), http_response([issue(2), issue(3)]),
            http_response([pull(10)]),
        ]
        data, request = self.capture(responses)
        self.assertEqual([row["number"] for row in data["issues"]], [1, 2, 3])
        self.assertEqual(request.call_count, 3)
        self.assertEqual(data["truncated"], {"issues": False, "pulls": False})

    def test_references_use_title_and_bounded_body_without_keywords(self):
        row = pull(title="Handle edge case (#7)", body="see #8 and #8\n" + "x" * 5000 + " #9")
        self.assertEqual(scan.references(row), [7, 8])
        self.assertEqual(scan.references({"title": "t", "body": None}), [])

    def test_metadata_rank_uses_labels_and_excludes_claimed_or_referenced(self):
        data = {"issues": [
            {"number": 1, "title": "a", "url": "u1", "labels": ["bug"], "assigned": False},
            {"number": 2, "title": "b", "url": "u2", "labels": ["bug"], "assigned": True},
            {"number": 3, "title": "c", "url": "u3", "labels": ["bug", "blocked"], "assigned": False},
            {"number": 4, "title": "d", "url": "u4", "labels": ["bug"], "assigned": False},
            {"number": 5, "title": "e", "url": "u5", "labels": ["docs"], "assigned": False},
            {"number": 6, "title": "f", "url": "u6", "labels": ["help wanted", "bug"], "assigned": False},
        ], "pulls": [{"references": [4]}]}
        config = scan.CONFIG | {"bug_labels": ["bug"], "help_labels": ["help wanted"],
                                "blocked_labels": ["blocked"]}
        with patch.object(scan, "CONFIG", config):
            ranked = scan.metadata_rank(data)
        self.assertEqual([(r["number"], r["score"], r["exclusions"]) for r in ranked], [
            (6, 8, []), (1, 5, []), (2, 5, ["assigned"]), (3, 5, ["blocked_label"]),
            (4, 5, ["referenced_by_open_pr"]), (5, 0, ["no_priority_signal"])])

    def test_metadata_rank_defaults_to_no_signal_without_configured_labels(self):
        data = {"issues": [{"number": 1, "title": "a", "url": "u", "labels": ["bug"], "assigned": False}],
                "pulls": []}
        config = {key: value for key, value in scan.CONFIG.items()
                  if key not in {"bug_labels", "help_labels", "blocked_labels", "weights"}}
        with patch.object(scan, "CONFIG", config):
            self.assertEqual(scan.metadata_rank(data)[0]["exclusions"], ["no_priority_signal"])

    def test_replays_earlier_snapshots_without_depth_fields(self):
        earlier = {"schema_version": 1, "repository": scan.REPO, "mode": "metadata",
                   "retrieved_at": "t", "issues_complete": True, "pulls_complete": True, "errors": [],
                   "issues": [{"number": 1, "title": "a", "url": "u", "updated_at": "t", "labels": ["bug"]}],
                   "pulls": [{"number": 2, "title": "p", "url": "v", "updated_at": "t", "labels": []}]}
        config = scan.CONFIG | {"bug_labels": ["bug"]}
        with patch.object(scan, "CONFIG", config), patch.object(scan, "METADATA_ONLY", True):
            result = scan.report(earlier, None)
        self.assertEqual([row["number"] for row in result["candidates"]], [1])
        self.assertEqual(result["truncated"], {})
        self.assertIn("(page depth not recorded)", result["scope"])

    def test_markdown_lists_label_ranked_candidates_as_plain_text(self):
        result = {"status": "complete", "retrieved_at": "t", "scope": "s", "issues": [], "pulls": [],
                  "candidates": [{"number": 1, "title": "<b>x</b>\n[y](z)", "url": "u", "score": 5}],
                  "exclusions": []}
        with patch.object(scan, "METADATA_ONLY", True):
            text = scan.markdown(result)
        self.assertIn("- [#1](u) bx/b y(z) · 5 points", text)


class JiraSourceTests(unittest.TestCase):
    CONFIGURATION = MappingProxyType({"base": "https://tracker.example/jira", "project": "KAFKA",
                     "jql": "project = KAFKA AND resolution = Unresolved"})

    def page(self, keys, total):
        rows = [{"key": key, "fields": {
            "summary": f"summary {key}", "updated": "2026-12-05T00:00:00.000+0000",
            "labels": ["Flaky"], "issuetype": {"name": "Bug"}, "assignee": None if key.endswith("1") else {"name": "owner"}}}
            for key in keys]
        return io.BytesIO(json.dumps({"issues": rows, "total": total}).encode())

    def run_rows(self, responses, pages=2):
        state = {}
        with patch.object(scan, "JIRA", dict(self.CONFIGURATION)), patch.object(scan, "MAX_PAGES", pages), \
                patch.object(scan, "urlopen", side_effect=responses) as request:
            return list(scan.jira_rows(state)), state, request

    def test_reads_read_only_pages_with_bounded_query(self):
        rows, state, request = self.run_rows([self.page(["KAFKA-1"], 2), self.page(["KAFKA-2"], 2)])
        self.assertEqual([row["number"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["url"], "https://tracker.example/jira/browse/KAFKA-1")
        self.assertEqual(rows[0]["labels"], ["flaky", "issuetype:bug"])
        self.assertEqual([row["assigned"] for row in rows], [False, True])
        self.assertEqual(state, {"truncated": False})
        first = request.call_args_list[0].args[0]
        self.assertEqual(first.get_method(), "GET")
        self.assertIn("startAt=0&maxResults=100", first.full_url)
        self.assertIn("startAt=1&maxResults=100", request.call_args_list[1].args[0].full_url)

    def test_reports_truncation_at_page_limit_and_stops_on_empty_page(self):
        rows, state, _ = self.run_rows([self.page(["KAFKA-1"], 9)], pages=1)
        self.assertEqual((len(rows), state), (1, {"truncated": True}))
        rows, state, _ = self.run_rows([self.page([], 9)])
        self.assertEqual((rows, state), ([], {"truncated": False}))

    def test_rejects_non_https_source_without_a_request(self):
        with (patch.object(scan, "JIRA", {**self.CONFIGURATION, "base": "http://tracker.example"}),
              patch.object(scan, "urlopen") as request,
              self.assertRaisesRegex(ValueError, "must use https")):
            list(scan.jira_rows({}))
        request.assert_not_called()

    def test_capture_uses_jira_issues_and_github_pull_references(self):
        pulls = http_response([pull(10, title="KAFKA-1: fix", body="")])
        with patch.object(scan, "METADATA_ONLY", True), patch.object(scan, "JIRA", dict(self.CONFIGURATION)), \
                patch.object(scan, "REFERENCE", scan.re.compile(r"\bKAFKA-(\d+)\b")), \
                patch.object(scan, "urlopen", side_effect=[self.page(["KAFKA-1"], 1), pulls]):
            data = scan.capture(None)
        self.assertEqual(data["issues"][0]["number"], 1)
        self.assertEqual(data["pulls"][0]["references"], [1])
        self.assertEqual(data["truncated"], {"issues": False, "pulls": False})

    def test_jira_failure_marks_endpoint_incomplete(self):
        with patch.object(scan, "METADATA_ONLY", True), patch.object(scan, "JIRA", dict(self.CONFIGURATION)), \
                patch.object(scan, "urlopen", side_effect=[URLError("down"), http_response([pull()])]):
            data = scan.capture(None)
        self.assertFalse(data["issues_complete"])
        self.assertEqual(data["errors"][0]["query"], scan.ISSUES)


class CommandTests(unittest.TestCase):
    def test_acquisition_preserves_complete_baseline_after_incomplete_attempt(self):
        complete = snapshot()
        incomplete = snapshot(retrieved_at="2026-12-05T01:00:00+00:00", issues_complete=False)
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            root = Path(directory)
            with patch.object(sys, "argv", ["scan.py", "--output", directory]), patch.object(
                scan, "capture", side_effect=[complete, incomplete]
            ):
                with self.assertRaises(SystemExit) as success:
                    scan.main()
                self.assertEqual(success.exception.code, 0)
                baseline = root / "last-complete.json"
                saved = baseline.read_bytes()
                with self.assertRaises(SystemExit) as failure:
                    scan.main()
                self.assertEqual(failure.exception.code, 2)
            self.assertEqual(baseline.read_bytes(), saved)
            folder = root / "2026-12-05T01-00-00+00-00"
            self.assertEqual(json.loads((folder / "previous.json").read_text()), complete)
            self.assertEqual(json.loads((folder / "snapshot.json").read_text()), incomplete)
            self.assertEqual(json.loads((folder / "report.json").read_text())["status"], "incomplete")
            self.assertIn("Changes unavailable", (folder / "report.md").read_text(encoding="utf-8"))

    def test_replay_is_deterministic_and_network_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current = root / "snapshot.json"
            previous = root / "previous.json"
            current.write_text(scan.encode(snapshot(issues=[issue(2)])), encoding="utf-8")
            previous.write_text(scan.encode(snapshot()), encoding="utf-8")
            stdout = io.StringIO()
            with patch.object(sys, "argv", ["scan.py", "--replay", str(current), "--previous", str(previous)]), \
                 patch.object(scan, "urlopen") as request, redirect_stdout(stdout):
                scan.main()
            request.assert_not_called()
            self.assertEqual(stdout.getvalue(), scan.encode(scan.report(snapshot(issues=[issue(2)]), snapshot())))

    def test_previous_without_replay_fails_before_acquisition(self):
        stderr = io.StringIO()
        with (patch.object(sys, "argv", ["scan.py", "--previous", "prior.json"]),
              patch.object(scan, "capture") as capture,
              patch.object(sys, "stderr", stderr),
              self.assertRaises(SystemExit) as invalid):
            scan.main()
        capture.assert_not_called()
        self.assertEqual(invalid.exception.code, 2)
        self.assertIn("--previous requires --replay", stderr.getvalue())
