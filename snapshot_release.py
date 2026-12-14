"""Publish and verify OSS public snapshot releases (F-0219, KAN-147).

Each successful acquisition run is published once, as an immutable GitHub release tagged
`snapshot-<run_id>-<run_attempt>` with two assets: a reproducible tar.gz holding only the public
allow-list (every repository's snapshot.json, report.json and report.md that the acquisition
already hashed, plus coverage.json) and manifest.json (relay_snapshot_manifest.v1) recording the
source revision, run, acquisition time, coverage and per-file SHA-256. Scanner logs, replays and
anything else in the acquisition directory are never published.

A consumer calls `verify` before it reads anything. It fails closed: a missing or unreadable asset,
a digest that does not match, an unsafe or unlisted path, a stale or future snapshot, a tag or
commit other than the manifest names, or an expected repository that is not covered and complete
is a refusal with its reasons. Standard library only; no network access.
"""
import argparse
import datetime
import gzip
import hashlib
import io
import json
import os
import sys
import tarfile
from pathlib import Path, PurePosixPath

SCHEMA = "relay_snapshot_manifest.v1"
PUBLIC_NAMES = frozenset({"snapshot.json", "report.json", "report.md"})
FUTURE_SKEW = datetime.timedelta(minutes=5)


class VerificationError(Exception):
    def __init__(self, reasons):
        self.reasons = list(reasons)
        super().__init__(", ".join(self.reasons))


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _safe(path):
    parts = PurePosixPath(path).parts
    return bool(parts) and not PurePosixPath(path).is_absolute() and ".." not in parts and "\\" not in path


def tag_for(run_id, run_attempt):
    return f"snapshot-{run_id}-{run_attempt}"


def _coverage_summary(projects):
    summary = []
    for project in projects:
        item = {"repository": project["repository"], "status": project["status"]}
        if "mode" in project:
            item["mode"] = project["mode"]
        summary.append(item)
    return summary


def _bundle(files):
    """A byte-for-byte reproducible tar.gz: sorted names, fixed times, owners and modes."""
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name in sorted(files):
                info = tarfile.TarInfo(name)
                info.size, info.mtime, info.mode = len(files[name]), 0, 0o644
                tar.addfile(info, io.BytesIO(files[name]))
    return raw.getvalue()


def build(acquisition, out, *, source_repository, workflow_sha, run_id, run_attempt):
    """Writes <tag>.tar.gz and manifest.json for the run that is publishing, or refuses."""
    acquisition, out = Path(acquisition), Path(out)
    coverage_bytes = (acquisition / "coverage.json").read_bytes()
    coverage = json.loads(coverage_bytes)
    reasons = []
    if (coverage.get("workflow_sha"), coverage.get("run_id"), coverage.get("run_attempt")) != (workflow_sha, run_id, run_attempt):
        reasons.append("provenance_mismatch")
    if any(project["status"] == "incomplete" for project in coverage["projects"]):
        reasons.append("incomplete_run")
    files = {"coverage.json": coverage_bytes}
    for project in coverage["projects"]:
        for path, digest in project.get("evidence", {}).items():
            source = acquisition / path
            if not _safe(path) or PurePosixPath(path).name not in PUBLIC_NAMES or source.is_symlink() or not source.is_file():
                reasons.append("unpublishable_evidence")
                continue
            data = source.read_bytes()
            if _sha256(data) != digest:
                reasons.append("evidence_digest_mismatch")
            files[path] = data
    if reasons:
        raise VerificationError(sorted(set(reasons)))

    tag = tag_for(run_id, run_attempt)
    bundle = _bundle(files)
    manifest = {
        "schema_version": SCHEMA,
        "tag": tag,
        "source_repository": source_repository,
        "workflow_sha": workflow_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "event": coverage.get("event"),
        "generated_at": coverage["generated_at"],
        "coverage": _coverage_summary(coverage["projects"]),
        "files": [{"path": name, "sha256": _sha256(files[name]), "bytes": len(files[name])} for name in sorted(files)],
        "bundle": {"name": f"{tag}.tar.gz", "sha256": _sha256(bundle), "bytes": len(bundle)},
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{tag}.tar.gz").write_bytes(bundle)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def _read_bundle(bundle_bytes, reasons):
    files = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle_bytes), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile() or not _safe(member.name):
                    reasons.append("unsafe_path")
                    continue
                files[member.name] = tar.extractfile(member).read()
    except (tarfile.TarError, OSError, EOFError):
        reasons.append("bundle_unreadable")
    return files


def verify(manifest_bytes, bundle_bytes, *, expected_repositories, source_repository, tag, tag_commit, now, max_age):
    """The bundle's files by path, only if every check passes; otherwise VerificationError."""
    if manifest_bytes is None:
        raise VerificationError(["manifest_missing"])
    if bundle_bytes is None:
        raise VerificationError(["bundle_missing"])
    try:
        manifest = json.loads(manifest_bytes)
        assert isinstance(manifest, dict)
    except (ValueError, AssertionError):
        raise VerificationError(["manifest_unreadable"])
    if manifest.get("schema_version") != SCHEMA:
        raise VerificationError(["unsupported_schema_version"])

    reasons = []
    if manifest.get("source_repository") != source_repository:
        reasons.append("source_repository_mismatch")
    if tag != manifest.get("tag") or tag != tag_for(manifest.get("run_id"), manifest.get("run_attempt")):
        reasons.append("tag_mismatch")
    if not tag_commit or tag_commit != manifest.get("workflow_sha"):
        reasons.append("tag_commit_mismatch")
    try:
        generated = datetime.datetime.fromisoformat(manifest["generated_at"])
        if generated.tzinfo is None:
            raise ValueError
        if now - generated > max_age:
            reasons.append("stale")
        if generated - now > FUTURE_SKEW:
            reasons.append("from_the_future")
    except (KeyError, TypeError, ValueError):
        reasons.append("generated_at_unreadable")
    if not expected_repositories:
        reasons.append("no_expected_repositories")

    if _sha256(bundle_bytes) != manifest.get("bundle", {}).get("sha256"):
        reasons.append("bundle_digest_mismatch")
        raise VerificationError(reasons)
    files = _read_bundle(bundle_bytes, reasons)
    listed = {entry.get("path"): entry for entry in manifest.get("files", [])}
    for path in listed:
        if not isinstance(path, str) or not _safe(path):
            reasons.append("unsafe_path")
        elif path not in files:
            reasons.append("missing_file")
    for path, data in files.items():
        entry = listed.get(path)
        if entry is None:
            reasons.append("unlisted_file")
        elif entry.get("sha256") != _sha256(data) or entry.get("bytes") != len(data):
            reasons.append("file_digest_mismatch")

    try:
        coverage = json.loads(files["coverage.json"])
        recorded = (coverage["workflow_sha"], coverage["run_id"], coverage["run_attempt"], coverage["generated_at"])
        if recorded != (manifest.get("workflow_sha"), manifest.get("run_id"), manifest.get("run_attempt"), manifest.get("generated_at")) \
                or _coverage_summary(coverage["projects"]) != manifest.get("coverage"):
            reasons.append("coverage_mismatch")
    except (KeyError, TypeError, ValueError):
        reasons.append("coverage_mismatch")
    covered = {item.get("repository"): item.get("status") for item in manifest.get("coverage", [])}
    for repository in expected_repositories:
        if repository not in covered:
            reasons.append("expected_repository_missing")
        elif covered[repository] != "complete":
            reasons.append("expected_repository_incomplete")

    if reasons:
        raise VerificationError(sorted(set(reasons)))
    return files


def _main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build", help="build the release assets for the current run")
    b.add_argument("--acquisition", required=True)
    b.add_argument("--out", required=True)
    v = commands.add_parser("verify", help="verify downloaded release assets before use")
    v.add_argument("--manifest", required=True)
    v.add_argument("--bundle", required=True)
    v.add_argument("--tag", required=True)
    v.add_argument("--tag-commit", required=True, help="the commit the release tag points to, read from GitHub")
    v.add_argument("--source-repository", default="Drecoder/stakeholder-relay")
    v.add_argument("--expect", nargs="+", required=True, help="repositories that must be covered and complete")
    v.add_argument("--max-age-hours", type=float, default=26)
    v.add_argument("--extract", help="write the verified files here")
    args = parser.parse_args(argv)

    if args.command == "build":
        manifest = build(args.acquisition, args.out, source_repository=os.environ["GITHUB_REPOSITORY"],
                         workflow_sha=os.environ["GITHUB_SHA"], run_id=os.environ["GITHUB_RUN_ID"],
                         run_attempt=os.environ["GITHUB_RUN_ATTEMPT"])
        print(manifest["tag"])
        return 0

    def read(path):
        return Path(path).read_bytes() if Path(path).is_file() else None

    try:
        files = verify(read(args.manifest), read(args.bundle), expected_repositories=args.expect,
                       source_repository=args.source_repository, tag=args.tag, tag_commit=args.tag_commit,
                       now=datetime.datetime.now(datetime.timezone.utc),
                       max_age=datetime.timedelta(hours=args.max_age_hours))
    except VerificationError as refused:
        print(f"refused: {', '.join(refused.reasons)}", file=sys.stderr)
        return 1
    if args.extract:
        for path, data in files.items():
            target = Path(args.extract) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    print(f"verified {args.tag}: {len(files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
