# Stakeholder Relay

Stakeholder Relay runs read-only public OSS acquisition for the Software Factory. The existing **OSS public snapshot** workflow accepts the public repository slugs for a manual pull and publishes a consolidated coverage artifact for private follow-up.

## Acquisition targets

| Acquisition scope | Behavior |
| --- | --- |
| Ranked | [FastAPI](config.json) and [DuckDB](projects/duckdb.json) keep their ranked scans and replay checks. |
| Metadata | The metadata configurations in [projects/](projects/) define the repositories with first-page issue and pull-request scanning. |
| Reporting-only | A requested repository without an acquisition configuration still appears in the coverage report. |

Node.js asks external automation operators to seek authorization before interacting with the project. Confirm whether the read-only scanner is covered before enabling it. See the [Node.js automation and bot policy](https://github.com/nodejs/node/blob/main/CONTRIBUTING.md#automation-and-bots).

## Manual portfolio run

Open **Actions → OSS public snapshot → Run workflow**. Select the intended workflow revision and enter the public repository slugs from the current stakeholder inventory in the `repositories` field, separated by spaces. Leave the field empty to use the existing ranked acquisition defaults.

Repository configuration controls acquisition. A ranked scan uses the existing discovery and replay behavior. A metadata scan captures the first page of open issues and pull requests, with up to 100 entries per endpoint. It records numbers, titles, links, update times, and labels for manual triage. Candidate ranking and fixing-PR validation are outside that mode.

The run uploads `coverage.json` together with the per-repository reports and hashes. A repository without a matching acquisition configuration appears as reporting-only. PostgreSQL patch tracking and Kafka issue tracking use sources outside the GitHub Issues scanner. Node.js keeps its upstream authorization hold.

The [December 5 manual test](https://github.com/Drecoder/stakeholder-relay/actions/runs/47546302697) reported 13 repositories. Two ranked scans and eight metadata scans completed, and three entries were reporting-only.
