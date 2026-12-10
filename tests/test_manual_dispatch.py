import contextlib
import hashlib
import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/fastapi-snapshot.yml"


def scanner_result(command, *, cwd, capture_output, timeout):
    if command[3] == "--replay":
        return subprocess.CompletedProcess(command, 0, b"{}\n", b"")
    folder = Path(command[4]) / "snapshot"
    folder.mkdir()
    for name in ("snapshot.json", "report.json", "report.md"):
        (folder / name).write_bytes(b"{}\n")
    status = 2 if folder.parent.parent.name == "incomplete" else 0
    return subprocess.CompletedProcess(command, status, b"", b"")


class DispatchAcceptanceTests(unittest.TestCase):
    def run_dispatch(self, repositories, event="workflow_dispatch"):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        script = workflow.split("          python3 -B - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        script_path = root / "dispatch.py"
        script_path.write_text("\n".join(line[10:] for line in script.splitlines()), encoding="utf-8")
        (root / "projects").mkdir()
        (root / "config.json").write_text(json.dumps({"repository": "example/ranked"}), encoding="utf-8")
        for project in ("incomplete", "metadata"):
            (root / "projects" / f"{project}.json").write_text(
                json.dumps({"repository": f"{project}/repo", "mode": "metadata"}), encoding="utf-8",
            )
        (root / "scan.py").write_text("# scanner test double\n", encoding="utf-8")
        env = {
            "RUNNER_TEMP": str(root),
            "REQUESTED_REPOSITORIES": repositories,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_SHA": "fixture",
            "GITHUB_RUN_ID": "42",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_STEP_SUMMARY": str(root / "summary.md"),
        }
        current = Path.cwd()
        output = root / "oss-acquisition"
        with (patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()),
              patch("subprocess.run", side_effect=scanner_result)):
            try:
                os.chdir(root)
                runpy.run_path(str(script_path))
            except SystemExit as error:
                return output, error.code
            finally:
                os.chdir(current)
        return output, 0

    def test_all_requested_sources_are_reported_even_when_one_fails(self):
        names = "example/ranked incomplete/repo example/restricted metadata/repo"
        output, exit_status = self.run_dispatch(names)
        manifest = json.loads((output / "coverage.json").read_text())
        self.assertEqual(exit_status, 1)
        self.assertEqual(manifest["workflow_sha"], "fixture")
        self.assertEqual(manifest["run_id"], "42")
        self.assertEqual([item["repository"] for item in manifest["projects"]], names.split())
        self.assertEqual([item["status"] for item in manifest["projects"]],
                         ["complete", "incomplete", "reporting-only", "complete"])
        self.assertEqual(manifest["projects"][3]["mode"], "metadata")
        self.assertEqual(manifest["projects"][2]["evidence"], {})
        self.assertFalse((output / "example/restricted").exists())
        for project in (manifest["projects"][0], manifest["projects"][1], manifest["projects"][3]):
            self.assertEqual(len(project["evidence"]), 3, project)
            for path, digest in project["evidence"].items():
                self.assertEqual(hashlib.sha256((output / path).read_bytes()).hexdigest(), digest)

    def test_blank_dispatch_preserves_ranked_defaults(self):
        output, exit_status = self.run_dispatch("")
        manifest = json.loads((output / "coverage.json").read_text())
        self.assertEqual(exit_status, 0)
        self.assertEqual(manifest["scope"], "ranked acquisition defaults")
        self.assertEqual([item["repository"] for item in manifest["projects"]], ["example/ranked"])

    def test_schedule_covers_every_configured_source_and_stamps_the_manifest(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("cron: '30 5 * * *'", workflow)
        self.assertIn("timezone: America/Chicago", workflow)
        output, exit_status = self.run_dispatch("", event="schedule")
        manifest = json.loads((output / "coverage.json").read_text())
        self.assertEqual(exit_status, 1)
        self.assertEqual(manifest["scope"], "scheduled portfolio")
        self.assertEqual(manifest["event"], "schedule")
        self.assertRegex(manifest["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual([item["repository"] for item in manifest["projects"]],
                         ["example/ranked", "incomplete/repo", "metadata/repo"])

    def test_rejects_duplicates_and_path_traversal_before_acquisition(self):
        for names in ("example/ranked example/ranked", "../outside"):
            with self.subTest(names=names):
                output, reason = self.run_dispatch(names)
                self.assertIn("distinct public repositories", reason)
                self.assertEqual(list(output.iterdir()), [])
