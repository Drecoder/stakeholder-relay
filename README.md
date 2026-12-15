# Stakeholder Relay

Stakeholder Relay runs read-only public OSS acquisition for the Software Factory. The existing **OSS public snapshot** workflow accepts the public repository slugs for a manual pull and publishes a consolidated coverage artifact for private follow-up.

## Acquisition targets

| Acquisition scope | Behavior |
| --- | --- |
| Ranked | [FastAPI](config.json) keeps its ranked scan and replay checks. DuckDB was retired from acquisition because upstream prohibits AI-generated pull requests; its earlier results remain in the git history. |
| Metadata | The metadata configurations in [projects/](projects/) define up to `max_pages` (default 1, cap 21) pages per endpoint, deduplicated by number, with label ranking and open-PR reference checks. |
| Day 7 metadata (KAN-147) | Redis, Litestar, Starlette (`Kludex/starlette`), SQLAlchemy, Apache Airflow, Dapr and Envoy use metadata configurations in [projects/](projects/), added December 14, 2026. Acquisition is read-only discovery and grants no contribution clearance: Redis contributions need an Owner CLA decision. |
| Generative AI layer (KAN-147, Batch A) | 18 metadata configurations added December 15, 2026: the MCP Python, TypeScript and Go SDKs, LangChain, LangGraph, LlamaIndex, Microsoft Agent Framework, CrewAI, Pydantic AI, LiteLLM, vLLM, Haystack, Mem0, Langfuse, DeepEval, Google ADK (Python), DSPy and Qdrant. |
| Defensive security layer (KAN-147, Batch B) | 21 metadata configurations added December 15, 2026: Cosign, sigstore-python, OpenSSF Scorecard, GUAC, Syft, CycloneDX Python, Grype, OSV-Scanner, pip-audit, Trivy, Semgrep, Bandit, Checkov, Falco, Keycloak, SPIRE, OpenFGA, Open Policy Agent, Kyverno, garak and NeMo Guardrails. These configurations use `max_pages` 6 so the scheduled portfolio stays inside the `GITHUB_TOKEN` budget. Acquisition is read-only discovery and grants no contribution clearance. |
| Retired (KAN-147) | OpenTofu (upstream prohibits LLM-assisted contributions) and Pydantic (external contributions closed except trivial fixes since November 2026) left acquisition on December 15, 2026. Their configurations and results remain in the git history. |
| Kafka | [projects/kafka.json](projects/kafka.json) reads unresolved KAFKA bugs through the read-only Jira REST search. Pull requests come from GitHub and are matched by `KAFKA-N` title references. The source could not be reached from the build sandbox, so the first manual run must confirm it. |
| Reporting-only | A requested repository without an acquisition configuration still appears in the coverage report. |

Node.js asks external automation operators to seek authorization before interacting with the project. Confirm whether the read-only scanner is covered before enabling it. See the [Node.js automation and bot policy](https://github.com/nodejs/node/blob/main/CONTRIBUTING.md#automation-and-bots).

## Scheduled discovery run

The same workflow also runs daily at 05:30 America/Chicago (`timezone: America/Chicago`, so DST is handled by GitHub) and scans every configured source. Retired DuckDB has no configuration, so it stays excluded. The manifest records `event` and `generated_at`. The run is read-only, posts nothing upstream and holds no credentials beyond `contents: read`. The artifact is the acquisition input for the qualification step (ownership, competing-PR, policy and maintainer-interest checks and comment drafts) and expires after 7 days. GitHub can delay scheduled runs, and disables them after 60 days without repository activity. Scheduled runs start only from the default branch after the Owner merges this change. A repository that cannot be acquired is reported `incomplete` and fails the run, which is the documented failure signal.

## Manual portfolio run

Open **Actions → OSS public snapshot → Run workflow**. Select the intended workflow revision and enter the public repository slugs from the current stakeholder inventory in the `repositories` field, separated by spaces. Leave the field empty to use the existing ranked acquisition defaults.

Repository configuration controls acquisition. A ranked scan uses the existing discovery and replay behavior. A metadata scan pages through open issues and pull requests (100 per page, up to `max_pages`) and records `truncated` when the limit is reached. Issues are ranked by configured `bug_labels`, `help_labels` and `weights`, and excluded when assigned, labelled with `blocked_labels`, or referenced by an open PR. Ranking uses labels only: reproduction and fixing-PR validation stay outside this mode, and the output says so. Earlier snapshots still replay.

**Deferred.** Incremental acquisition needs a persisted baseline, and artifacts expire after 7 days, so it needs new storage and Owner authorization. PostgreSQL has no verified read-only machine-readable source (the pgsql-bugs archive and commitfest are HTML only), so it stays reporting-only until the Owner chooses one. Request volume is about 10 requests per repository against the 1,000 per hour `GITHUB_TOKEN` limit, so acquisition frequency is unchanged.

The run uploads `coverage.json` together with the per-repository reports and hashes. A repository without a matching acquisition configuration appears as reporting-only. PostgreSQL patch tracking and Kafka issue tracking use sources outside the GitHub Issues scanner. Node.js keeps its upstream authorization hold.

The [December 5 manual test](https://github.com/Drecoder/stakeholder-relay/actions/runs/47546302697) reported 13 repositories. Two ranked scans and eight metadata scans completed, and three entries were reporting-only.

## Local quality checks

Run these commands from the repository root with the approved Factory quality tools.
The regression and acceptance tests use local fixtures and make no live acquisition requests.

```sh
python -B -m unittest discover -s tests
coverage run -m unittest discover -s tests
coverage xml
coverage report --fail-under=99
mutmut run
mutmut results
radon cc -s scan.py
```

The repository floors are defined in [`.ci/quality.v1.json`](.ci/quality.v1.json).
Compare mutation results with the configured floor and retain the raw results with the exact
commit. Measure existing and candidate code with the same tools before claiming a
quality ratchet. Local evidence and EEP verification gaps are recorded in Shared Intelligence.
Private central CI integration is deferred, so local results do not establish independent
PR verification.
