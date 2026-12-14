"""F-0219 (KAN-147): publish each successful snapshot run as one immutable release, and verify it
fail-closed before use. The tests build real bundles from fixture acquisition output; nothing
touches the network."""
import datetime
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import snapshot_release as sr

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/fastapi-snapshot.yml"
SHA = "8c9da15" + "0" * 33
SOURCE = "Drecoder/stakeholder-relay"
GENERATED = "2026-12-14T19:30:00+00:00"
NOW = datetime.datetime(2026, 12, 14, 20, 0, tzinfo=datetime.timezone.utc)
REPOS = ["fastapi/fastapi", "redis/redis"]


def acquisition(root, *, extra=None, status="complete"):
    """The acquire job's output: per-repository evidence, scanner logs, and coverage.json."""
    projects = []
    for repo in REPOS:
        evidence = {}
        for name in ("snapshot.json", "report.json", "report.md"):
            path = root / repo / "20261214T193000Z" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{repo} {name}\n".encode())
            evidence[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
        (root / repo / "scanner.log").write_text("GITHUB_TOKEN=ghs_secret\n")
        (root / repo / "replay.json").write_text("{}\n")
        projects.append({"repository": repo, "status": status, "mode": "metadata", "reason": "ok", "evidence": evidence})
    coverage = {"workflow_sha": SHA, "run_id": "49374203327", "run_attempt": "1", "scope": "scheduled portfolio",
                "event": "schedule", "generated_at": GENERATED, "projects": projects}
    (root / "coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    for name, content in (extra or {}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)
    return root


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.acq = acquisition(self.tmp / "acq")

    def build(self, acq=None):
        out = self.tmp / "out"
        manifest = sr.build(acq or self.acq, out, source_repository=SOURCE, workflow_sha=SHA,
                            run_id="49374203327", run_attempt="1")
        return manifest, (out / "manifest.json").read_bytes(), (out / f"{manifest['tag']}.tar.gz").read_bytes()

    def verify(self, manifest_bytes, bundle_bytes, **overrides):
        args = dict(expected_repositories=REPOS, source_repository=SOURCE, tag="snapshot-49374203327-1",
                    tag_commit=SHA, now=NOW, max_age=datetime.timedelta(hours=26))
        args.update(overrides)
        return sr.verify(manifest_bytes, bundle_bytes, **args)

    def assertRefused(self, reason, manifest_bytes, bundle_bytes, **overrides):
        with self.assertRaises(sr.VerificationError) as caught:
            self.verify(manifest_bytes, bundle_bytes, **overrides)
        self.assertIn(reason, caught.exception.reasons)


class Publication(Fixture):
    def test_publishes_only_the_public_allow_list(self):
        manifest, _, bundle = self.build(acquisition(self.tmp / "acq2", extra={
            "redis/redis/20261214T193000Z/private-notes.md": "internal",
            "governance/evidence.json": "{}",
        }))
        with tarfile.open(fileobj=io.BytesIO(bundle)) as tar:
            names = sorted(tar.getnames())
        self.assertEqual(names, sorted([f["path"] for f in manifest["files"]]))
        self.assertIn("coverage.json", names)
        for banned in ("scanner.log", "replay.json", "private-notes.md", "evidence.json"):
            self.assertFalse(any(n.endswith(banned) for n in names), banned)
        self.assertEqual(len(names), 1 + 3 * len(REPOS))

    def test_manifest_records_provenance_coverage_and_per_file_hashes(self):
        manifest, manifest_bytes, bundle = self.build()
        self.assertEqual(manifest["schema_version"], "relay_snapshot_manifest.v1")
        self.assertEqual(manifest["tag"], "snapshot-49374203327-1")
        self.assertEqual((manifest["source_repository"], manifest["workflow_sha"], manifest["run_id"], manifest["run_attempt"]),
                         (SOURCE, SHA, "49374203327", "1"))
        self.assertEqual(manifest["generated_at"], GENERATED)
        self.assertEqual([(c["repository"], c["status"]) for c in manifest["coverage"]], [(r, "complete") for r in REPOS])
        self.assertEqual(manifest["bundle"]["sha256"], hashlib.sha256(bundle).hexdigest())
        with tarfile.open(fileobj=io.BytesIO(bundle)) as tar:
            for f in manifest["files"]:
                self.assertEqual(hashlib.sha256(tar.extractfile(f["path"]).read()).hexdigest(), f["sha256"])
        self.assertEqual(json.loads(manifest_bytes), manifest)

    def test_build_is_byte_for_byte_reproducible(self):
        _, m1, b1 = self.build()
        _, m2, b2 = self.build()
        self.assertEqual((m1, b1), (m2, b2))

    def test_build_refuses_evidence_that_does_not_match_acquisition(self):
        (self.acq / "redis/redis/20261214T193000Z/report.json").write_text("changed after acquisition\n")
        with self.assertRaises(sr.VerificationError) as caught:
            self.build()
        self.assertIn("evidence_digest_mismatch", caught.exception.reasons)

    def test_build_refuses_a_run_other_than_the_one_publishing(self):
        with self.assertRaises(sr.VerificationError) as caught:
            sr.build(self.acq, self.tmp / "out", source_repository=SOURCE, workflow_sha=SHA, run_id="1", run_attempt="1")
        self.assertIn("provenance_mismatch", caught.exception.reasons)

    def test_build_refuses_an_incomplete_run(self):
        with self.assertRaises(sr.VerificationError) as caught:
            self.build(acquisition(self.tmp / "acq3", status="incomplete"))
        self.assertIn("incomplete_run", caught.exception.reasons)


class Verification(Fixture):
    def test_a_valid_release_verifies_and_returns_its_files(self):
        _, m, b = self.build()
        files = self.verify(m, b)
        self.assertEqual(sorted(files), sorted(json.loads(m)["files"][i]["path"] for i in range(len(files))))
        self.assertEqual(files["coverage.json"], (self.acq / "coverage.json").read_bytes())

    def test_integrity(self):
        manifest, m, b = self.build()
        self.assertRefused("bundle_digest_mismatch", m, b + b"\0")
        tampered = json.loads(m)
        tampered["files"][1]["sha256"] = "0" * 64
        tampered["bundle"]["sha256"] = hashlib.sha256(b).hexdigest()
        self.assertRefused("file_digest_mismatch", json.dumps(tampered).encode(), b)
        dropped = json.loads(m)
        dropped["files"] = dropped["files"][1:]
        self.assertRefused("unlisted_file", json.dumps(dropped).encode(), b)
        self.assertRefused("manifest_unreadable", b"not json", b)
        self.assertRefused("manifest_missing", None, b)
        self.assertRefused("bundle_missing", m, None)

    def test_a_bundle_with_an_escaping_path_is_refused(self):
        manifest, m, b = self.build()
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as tar:
            info = tarfile.TarInfo("../escape.json")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"{}"))
        evil = raw.getvalue()
        forged = json.loads(m)
        forged["bundle"]["sha256"] = hashlib.sha256(evil).hexdigest()
        forged["files"] = [{"path": "../escape.json", "sha256": hashlib.sha256(b"{}").hexdigest(), "bytes": 2}]
        self.assertRefused("unsafe_path", json.dumps(forged).encode(), evil)

    def test_freshness(self):
        _, m, b = self.build()
        self.assertRefused("stale", m, b, now=NOW + datetime.timedelta(hours=27))
        self.assertRefused("from_the_future", m, b, now=NOW - datetime.timedelta(hours=1))
        self.verify(m, b, now=NOW + datetime.timedelta(hours=25))

    def test_provenance(self):
        _, m, b = self.build()
        self.assertRefused("tag_commit_mismatch", m, b, tag_commit="f" * 40)
        self.assertRefused("tag_commit_mismatch", m, b, tag_commit=None)
        self.assertRefused("tag_mismatch", m, b, tag="snapshot-1-1")
        self.assertRefused("source_repository_mismatch", m, b, source_repository="someone/else")
        wrong = json.loads(m)
        wrong["schema_version"] = "relay_snapshot_manifest.v0"
        self.assertRefused("unsupported_schema_version", json.dumps(wrong).encode(), b)

    def test_coverage(self):
        _, m, b = self.build()
        self.assertRefused("expected_repository_missing", m, b, expected_repositories=REPOS + ["dapr/dapr"])
        self.assertRefused("no_expected_repositories", m, b, expected_repositories=[])
        forged = json.loads(m)
        forged["coverage"][0]["status"] = "incomplete"
        self.assertRefused("coverage_mismatch", json.dumps(forged).encode(), b)


class Workflow(unittest.TestCase):
    def test_only_the_publication_job_can_write(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        head, jobs = text.split("\njobs:\n", 1)
        self.assertIn("permissions:\n  contents: read", head)
        acquire, publish = jobs.split("\n  publish:\n", 1)
        self.assertNotIn("write", acquire)
        self.assertEqual(text.count("contents: write"), 1)
        self.assertIn("    permissions:\n      contents: write", publish)
        self.assertIn("needs: acquire", publish)
        self.assertIn("needs.acquire.result == 'success'", publish)
        self.assertIn("snapshot_release.py build", publish)
        self.assertIn("snapshot_release.py verify", publish)
        self.assertIn("already published with different content", publish)


if __name__ == "__main__":
    unittest.main()
