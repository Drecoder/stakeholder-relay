"""Read-only FastAPI issue discovery. Run with Python 3.11 or later."""

import argparse
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

VERSION = "1.0.0"
DIRECTORY = Path(__file__).resolve().parent
CONFIG = json.loads((DIRECTORY / "config.json").read_text(encoding="utf-8"))
REPO = CONFIG["repository"]
METADATA_ONLY = CONFIG.get("mode") == "metadata"
API = "https://api.github.com"
ISSUES = f"/repos/{REPO}/issues?state=open&per_page=100"
PULLS = f"/repos/{REPO}/pulls?state=open&per_page=100"
TIMELINE = f"/repos/{REPO}/issues/{{number}}/timeline?per_page=100"
REPRO_HEADING = re.compile(
    r"^#{1,6}\s+(?:steps to reproduce|how to reproduce|reproduction|reproducer|"
    r"minimal reproducible example)\s*$", re.IGNORECASE | re.MULTILINE
)
FIX_REFERENCE = re.compile(
    rf"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s+"
    rf"(?:https://github\.com/{REPO}/issues/|(?:{REPO})?#)(\d+)\b",
    re.IGNORECASE,
)


def pages(path, token, *, first_page_only=False):
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": CONFIG["api_version"],
               "User-Agent": "fastapi-contribution-scanner"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = API + path
    seen = set()
    while url:
        if not url.startswith(API + "/") or url in seen:
            raise ValueError("invalid or repeated pagination URL")
        seen.add(url)
        with urlopen(Request(url, headers=headers), timeout=20) as response:
            data = json.load(response)
            if not isinstance(data, list):
                raise TypeError("expected a paginated list")
            yield from data
            if first_page_only:
                return
            match = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", ""))
            url = match.group(1) if match else None


def reproduction_signal(body):
    heading = REPRO_HEADING.search(body)
    if not heading:
        return "unknown"
    section = re.split(r"^#{1,6}\s+", body[heading.end():], maxsplit=1, flags=re.MULTILINE)[0]
    content = re.sub(r"<!--.*?-->", "", section, flags=re.DOTALL).strip()
    return "present" if content.casefold() not in {"", "_no response_", "n/a", "none"} else "unknown"


def labels(issue):
    return sorted({label["name"].casefold() for label in issue.get("labels", [])})


def signals(issue):
    tags = set(labels(issue))
    body = issue.get("body") or ""
    return {
        "bug_label": bool(tags.intersection(CONFIG["bug_labels"])),
        "help_label": bool(tags.intersection(CONFIG["help_labels"])),
        "reproduction_details": reproduction_signal(body) == "present",
    }


def exclusions(issue, factors):
    reasons = []
    if issue.get("state") != "open":
        reasons.append("not_open")
    if issue.get("assignee") or issue.get("assignees"):
        reasons.append("assigned")
    if set(labels(issue)).intersection(CONFIG["blocked_labels"]):
        reasons.append("blocked_label")
    if not any(factors.values()):
        reasons.append("no_priority_signal")
    return reasons


def capture(token):
    snapshot = {
        "schema_version": 1, "repository": REPO,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "issues": [], "pulls": [], "timelines": {}, "errors": [],
    }

    def read(path, target):
        try:
            rows = pages(path, token, first_page_only=METADATA_ONLY)
            if METADATA_ONLY:
                for row in rows:
                    if path == ISSUES and "pull_request" in row:
                        continue
                    target.append({
                        "number": row["number"],
                        "url": f"https://github.com/{REPO}/"
                               f"{'issues' if path == ISSUES else 'pull'}/{row['number']}",
                        "title": row["title"],
                        "updated_at": row["updated_at"],
                        "labels": labels(row),
                    })
            else:
                target.extend(rows)
            return True
        except (URLError, OSError, HTTPException, TypeError, ValueError, KeyError) as exc:
            snapshot["errors"].append({"query": path, "error": str(exc)})
            return False

    snapshot["issues_complete"] = read(ISSUES, snapshot["issues"])
    snapshot["pulls_complete"] = read(PULLS, snapshot["pulls"])
    if METADATA_ONLY:
        snapshot["mode"] = "metadata"
        return snapshot
    issues = {issue["number"]: issue for issue in snapshot["issues"]
              if "pull_request" not in issue}
    for number, issue in sorted(issues.items()):
        if not exclusions(issue, signals(issue)):
            path = TIMELINE.format(number=number)
            events = []
            complete = read(path, events)
            snapshot["timelines"][str(number)] = {"events": events, "complete": complete}
    return snapshot


def fixing_status(number, snapshot):
    timeline = snapshot["timelines"].get(str(number), {})
    open_pulls = {
        pull["html_url"] for pull in snapshot["pulls"]
        if pull.get("state") == "open"
        and str(number) in FIX_REFERENCE.findall(pull.get("body") or "")
    }
    for event in timeline.get("events", []):
        source = (event.get("source") or {}).get("issue") or {}
        if (event.get("event") == "cross-referenced" and "pull_request" in source
                and source.get("state") == "open"
                and re.match(rf"^https://github\.com/{REPO}/pull/\d+$", source.get("html_url", ""))
                and str(number) in FIX_REFERENCE.findall(source.get("body") or "")):
            open_pulls.add(source["html_url"])
    if open_pulls:
        return "confirmed_open", sorted(open_pulls)
    if snapshot["pulls_complete"] and timeline.get("complete"):
        return "none_found", []
    return "unknown", []


def rank(snapshot):
    records = {}
    for issue in snapshot["issues"]:
        if "pull_request" in issue:
            continue
        number = issue["number"]
        factors = signals(issue)
        reasons = exclusions(issue, factors)
        fixing, links = fixing_status(number, snapshot)
        if fixing == "confirmed_open":
            reasons.append("open_fixing_pr")
        records[number] = {
            "number": number, "title": issue["title"], "url": issue["html_url"],
            "state": issue["state"], "labels": labels(issue),
            "assigned": bool(issue.get("assignee") or issue.get("assignees")),
            "score": sum(CONFIG["weights"][name] for name, present in factors.items() if present),
            "ranking_factors": factors, "exclusions": reasons, "fixing_pr_status": fixing,
            "fixing_pr_links": links, "bug_confirmation": "unknown",
        }
    return sorted(records.values(), key=lambda record: (-record["score"], record["number"]))


def report(snapshot, previous):
    if snapshot["schema_version"] != 1 or snapshot["repository"] != REPO:
        raise ValueError("unsupported snapshot")
    complete = not snapshot["errors"] and snapshot["issues_complete"] and snapshot["pulls_complete"]
    if METADATA_ONLY:
        if snapshot.get("mode") != "metadata":
            raise ValueError("expected a metadata snapshot")
        return {
            "schema_version": 1, "scanner_version": VERSION, "configuration": CONFIG,
            "queries": [ISSUES, PULLS], "scope": "first page per endpoint (up to 100)",
            "retrieved_at": snapshot["retrieved_at"], "status": "complete" if complete else "incomplete",
            "issues": snapshot["issues"], "pulls": snapshot["pulls"],
            "candidates": [], "changes": None, "errors": snapshot["errors"],
        }
    records = rank(snapshot)
    candidates = [record for record in records if not record["exclusions"]]
    if complete and previous is not None:
        before = {item["number"]: item for item in rank(previous) if not item["exclusions"]}
        after = {item["number"]: item for item in candidates}
        changes = {
            "added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()),
            "changed": sorted(key for key in before.keys() & after.keys() if before[key] != after[key]),
        }
    else:
        changes = None
    config_bytes = json.dumps(CONFIG, sort_keys=True, separators=(",", ":")).encode()
    return {
        "schema_version": 1, "scanner_version": VERSION,
        "config_sha256": hashlib.sha256(config_bytes).hexdigest(), "configuration": CONFIG,
        "queries": [ISSUES, PULLS, TIMELINE],
        "retrieved_at": snapshot["retrieved_at"], "status": "complete" if complete else "incomplete",
        "previous_retrieved_at": previous["retrieved_at"] if previous else None,
        "candidates": candidates, "exclusions": [record for record in records if record["exclusions"]],
        "changes": changes, "errors": snapshot["errors"],
    }


def markdown(result):
    if METADATA_ONLY:
        return (
            f"# {REPO} public issue and pull request metadata\n\n"
            f"Status: **{result['status']}** · Retrieved {result['retrieved_at']}\n\n"
            f"Scope: {result['scope']}.\n\n"
            f"Captured {len(result['issues'])} issues and {len(result['pulls'])} pull requests.\n\n"
            "See report.json for sampled records and errors. Ranking and fixing-PR validation "
            "are outside this scan scope.\n"
        )
    output = ["# FastAPI contribution shortlist", "",
              f"Status: **{result['status']}** · Retrieved {result['retrieved_at']}", "",
              f"{len(result['candidates'])} candidates · {len(result['exclusions'])} excluded.", "",
              "Ranking signals guide human selection. Reproduction remains pending.", ""]
    for row in result["candidates"][:10]:
        # Treat upstream titles as untrusted plain text, never Markdown or instructions.
        title = " ".join(row["title"].split())
        title = re.sub(r"[^\w .,/()?!-]", "", title)
        factors = ", ".join(key for key, value in row["ranking_factors"].items() if value)
        url = f"https://github.com/{REPO}/issues/{row['number']}"
        output.append(f"- [#{row['number']}]({url}) {title} · {row['score']} points "
                      f"({factors}) · fixing PR {row['fixing_pr_status']}")
    output += ["", "See report.json for the full ranking, exclusions, and retrieval errors.", ""]
    if result["changes"] is None:
        output.append("Changes unavailable without two complete snapshots.")
    else:
        for label, numbers in result["changes"].items():
            output.append(f"- {label.title()}: " + (", ".join(f"#{n}" for n in numbers) or "none"))
    return "\n".join(output) + "\n"


def write(path, content):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def encode(data):
    return json.dumps(data, sort_keys=True, indent=2) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DIRECTORY / "reports")
    parser.add_argument("--replay", type=Path, help="rank an existing snapshot without network access")
    parser.add_argument("--previous", type=Path, help="complete comparison snapshot for replay")
    args = parser.parse_args()
    if args.previous and not args.replay:
        parser.error("--previous requires --replay")
    if args.replay:
        previous = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous else None
        print(encode(report(json.loads(args.replay.read_text(encoding="utf-8")), previous)), end="")
        return
    snapshot = capture(os.environ.get("GITHUB_TOKEN"))
    args.output.mkdir(parents=True, exist_ok=True)
    baseline = args.output / "last-complete.json"
    previous = json.loads(baseline.read_text(encoding="utf-8")) if baseline.exists() else None
    result = report(snapshot, previous)
    run = args.output / snapshot["retrieved_at"].replace(":", "-")
    run.mkdir()
    write(run / "snapshot.json", encode(snapshot))
    if previous is not None:
        write(run / "previous.json", encode(previous))
    write(run / "report.json", encode(result))
    write(run / "report.md", markdown(result))
    if result["status"] == "complete":
        write(baseline, encode(snapshot))
    print(f"{result['status']}: {len(result['candidates'])} candidates; report: {run / 'report.md'}")
    raise SystemExit(0 if result["status"] == "complete" else 2)


if __name__ == "__main__":
    main()
