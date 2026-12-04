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
