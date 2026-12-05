# Stakeholder Relay

Stakeholder Relay acquires public requirements and engineering evidence from external OSS projects for the Software Factory's private delivery workflows.

FastAPI is the first acquisition pilot. The pilot checks that a manually triggered GitHub-hosted run produces a complete public-data snapshot that can be replayed locally.

## Acquisition targets

| Project | State |
| --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi) | Enabled for manual acquisition |
| [DuckDB](https://github.com/duckdb/duckdb) | Enabled for manual acquisition |
| [Node.js](https://github.com/nodejs/node) | Registered. Automated acquisition is disabled pending clarification or authorization under the upstream automation policy. |

Node.js asks external automation operators to seek authorization before interacting with the project. Confirm whether the read-only scanner is covered before enabling it. See the [Node.js automation and bot policy](https://github.com/nodejs/node/blob/main/CONTRIBUTING.md#automation-and-bots).

## Manual portfolio run

Open **Actions → OSS public snapshot → Run workflow**. Select the intended workflow revision and enter the public repository slugs from the current stakeholder inventory in the `repositories` field, separated by spaces. Leave the field empty to use the existing ranked acquisition defaults.

Repository configuration controls acquisition. A ranked scan uses the existing discovery and replay behavior. A metadata scan captures the first page of open issues and pull requests, with up to 100 entries per endpoint. It records numbers, titles, links, update times, and labels for manual triage. Candidate ranking and fixing-PR validation are outside that mode.

The run uploads `coverage.json` together with the per-repository reports and hashes. A repository without a matching acquisition configuration appears as reporting-only. PostgreSQL patch tracking and Kafka issue tracking use sources outside the GitHub Issues scanner. Node.js keeps its upstream authorization hold.
