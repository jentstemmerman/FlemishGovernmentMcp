# Flemish subsidy MCP deployment

This branch captures the server files copied from `/opt/BelastingMcp` on
20 December 2026. Both stdio and HTTP register only
`search_subsidy_register` and `query_subsidy_register`.
See [Subsidy register](#subsidy-register) for the query interface.
The tax, research, enrichment and profile functions remain available to
Python callers. Clients that expect those additional MCP tools, including
the older research workflow described below, require a different server.

## Docker deployment

Compose connects Caddy to the MCP and policy services on the backend
network. The public profile also runs GeoIP updates. Keep the MCP port
internal because SQL quotas use the client address supplied by Caddy.
Keep `deploy/public.env` outside Git. Check the configuration locally with
`docker compose config --quiet` and
`docker compose --env-file deploy/public.env.example --profile public config --quiet`.
These checks do not verify bind mounts. Before launching, confirm that
the selected Caddyfile and `deploy/site/` exist and that the host settings
match the intended deployment. The default HTTPS binding is loopback
on port 8443.

## Local tax library

The Python library retrieves Belgian federal personal income tax brackets by
income year from the FPS Finance tax-rate page. Each running server shares
one in-memory cache across income years. The first request after startup or
after 24 hours fetches the page. Failed fetches are retried on later requests.
It also returns the corresponding assessment year, basic tax-free amount, and
source URL. The available years follow the years currently published by FPS
Finance.

## Run

Install and launch the server from the project directory.

```sh
python -m pip install .
belasting-mcp
```

The server defaults to stdio. Local Python code can call
`get_income_tax_brackets` with an `income_year` such as `2025` or `2026`.
The response includes the corresponding assessment year, marginal brackets,
basic tax-free amount, and official source URL. Bracket lower bounds are
inclusive and upper bounds are exclusive. If the Dutch page requests human
verification, the server tries the official English page. It does not attempt
to solve or bypass human verification challenges.

## Ollama agent

The optional CLI agent discovers the server's MCP tools and lets an Ollama
model call them. By default, it connects to Ollama at
`http://192.168.1.45:11434` using the `qwen4` model. Make sure that server
is running, reachable from this machine, and has that model installed. Then
install the agent dependencies:

```sh
python -m pip install ".[agent]"
python agent.py
# Or ask one question:
python agent.py "What are the income tax brackets for 2025?"
```

Set `OLLAMA_MODEL` or pass `--model` to select another model. Set `OLLAMA_HOST`
or pass `--host` for a different Ollama server; command-line options take precedence. The agent starts the MCP
server locally over stdio and retains conversation history during an interactive
session. Tool names appear on stderr; the model is instructed to cite sources
when available. Tool results and your questions are sent to the configured
Ollama server. MCP tools can have side effects, including profile writes when
configured; use an Ollama server and model you trust.

## Streamable HTTP hosting

HTTP is opt-in. The default command above still uses stdio. For a reverse
proxy on the same host, start a loopback listener:

```sh
BELASTING_MCP_TRANSPORT=streamable-http belasting-mcp
```

The MCP endpoint is `http://127.0.0.1:8000/mcp`. Configure the proxy to
authenticate clients and provide TLS before exposing this endpoint to the
internet. Profile writes also require `BELASTING_MCP_WRITE_TOKEN`; the server
does not provide TLS or authenticate read requests. Restrict direct access to
the listener with network controls as well.

The MCP SDK also protects against DNS rebinding by validating the `Host`
header. Configure the reverse proxy to send `Host: 127.0.0.1:8000` to this
backend while retaining the public host for TLS and authentication, for
example in nginx:

```nginx
proxy_set_header Host 127.0.0.1:8000;
proxy_pass http://127.0.0.1:8000;
```

| Variable | Default | Purpose |
| --- | --- | --- |
| `BELASTING_MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` |
| `BELASTING_MCP_HOST` | `127.0.0.1` | HTTP bind address |
| `BELASTING_MCP_PORT` | `8000` | HTTP port, 1–65535 |
| `BELASTING_MCP_PATH` | `/mcp` | MCP endpoint path |
| `BELASTING_MCP_STATELESS_HTTP` | `false` | Use stateless HTTP sessions (`true`/`false`) |
| `BELASTING_MCP_JSON_RESPONSE` | `false` | Return JSON instead of SSE for responses (`true`/`false`) |
| `BELASTING_MCP_ALLOW_PUBLIC_BIND` | `false` | Explicitly permit a non-loopback HTTP listener |
| `BELASTING_MCP_ALLOWED_HOSTS` | empty | Comma-separated Host values required for public binding |
| `BELASTING_MCP_ALLOWED_ORIGINS` | empty | Comma-separated Origin values required for public binding |

For a proxy in another container, set `BELASTING_MCP_HOST=0.0.0.0` and
`BELASTING_MCP_ALLOW_PUBLIC_BIND=true` only on a private container network.
Also set `BELASTING_MCP_ALLOWED_HOSTS` to the backend Host value and
`BELASTING_MCP_ALLOWED_ORIGINS` to the proxy's HTTPS origin. Keep the backend
port unpublished; the proxy must enforce TLS and authentication.

## Subsidy register

`search_subsidy_register` searches all bundled Flemish subsidy register
CSV releases (currently 2022–2025). It accepts an exact Belgian KBO number, recipient name, municipality, or
postal code. KBO matching takes precedence and ignores the other filters when
a KBO number is supplied. Name and municipality filters match substrings
without regard to case; postal code must match exactly. When combined without
a KBO number, the text and postal filters are applied together. Results
include both the amount awarded and the amount paid, dataset version and row
count, match ambiguity, and a bounded result list. The runtime reads CSV
directly and does not require an XLSX library. The large source CSV is
intentionally included in this repository and in installed packages.

`query_subsidy_register` runs one read-only SQLite `SELECT` over the packaged
2022–2025 CSV releases. It exposes `subsidies` with normalized text fields,
`kbo_number`, `year`, signed whole-euro `awarded_amount_eur` and
`paid_amount_eur`, plus `release_version`, `source_file`, `source_row_number`,
and `source_line_number`. The `dataset_releases` table contains each release's
year, version, source filename, SHA-256 digest, and record count. The response
includes the SQL, tables read, row limit, truncation flag, columns, rows, and
release metadata. Responses are size limited. For pagination use a unique ORDER BY and
repeat the identical SQL with `query.next_cursor` as `cursor` until it is null.
An optional positive `limit` caps rows per page. Only these two tables and
common analytical functions are available. For example:

```sql
SELECT year, COUNT(*) AS records, SUM(paid_amount_eur) AS paid
FROM subsidies GROUP BY year ORDER BY year
```

Python callers can use `SubsidyStore(import_path)` to import a directory of
versioned semicolon CSVs or one CSV file. Excel files are ignored. The store
is an in-memory SQLite snapshot, so the import path must be supplied again
after a process restart.

`research_subsidy_recipient` is a separate, opt-in action. Without a provider
it returns an explicit unavailable status. To configure an HTTP JSON API, set
`SUBSIDY_RESEARCH_API_URL` and optionally `SUBSIDY_RESEARCH_API_KEY` (sent as a
Bearer token). The server POSTs the supplied KBO/name/municipality as JSON and
expects a JSON object with `identity_confidence`, `activities`,
`positive_findings`, `critical_findings`, `incident_findings`, `citations`,
`retrieved_at`, and `uncertainty`. Citations are objects containing a `url`.
Provider findings are treated as reported claims, with uncertainty retained in
the response. The tool does not scrape search-result pages, and it withholds
claims when local identity matching is weak or ambiguous.

## Legacy enrichment data

`inspect_beneficiary_enrichment` and `get_enrichment_status` continue to read
existing discovery data from `BELASTING_ENRICHMENT_DB` (default:
`beneficiary_enrichment.sqlite3`). The server does not seed new discovery jobs
or start the Google search scheduler. Use manual profiles for new entity data.

## Manual beneficiary profiles

Use `save_beneficiary_profile` to submit or update a profile by KBO number and
`inspect_beneficiary_profile` to see the latest submission and up to 100 prior
versions. Submissions may include the head, owner, director, CEO, board members
and their roles, website, notes, source URLs, effective date, confidence
(`low`, `medium`, or `high`), provenance, and a submitter marker. The server
records `submitted_at` in UTC. These fields are user supplied; the server does
not verify their factual accuracy.

For people who hold several functions, include `people` in each entity profile.
Each entry has a stable, caller assigned `person_id`, a `name`, and a nonempty
`functions` list. Use the same `person_id` in profiles for different KBO numbers
to link that person across entities. A person can have several functions at one
entity. `inspect_person_roles(person_id)` returns functions from the latest
profile of each entity; old assignments remain in profile history. Names alone
are never used to link people, and these manually submitted roles are unverified.

Set `BELASTING_MCP_WRITE_TOKEN` to a nonempty secret to enable writes. Supply
that secret as `write_token` on every save call. If the setting is absent or the
secret differs, writes fail. Never put the secret in profile fields. For HTTP,
use a TLS terminating, authenticated proxy and restrict the backend listener;
the token is passed in the MCP tool request. Stdio remains the default local
transport. Profiles persist in `BELASTING_PROFILE_DB`, defaulting to
`beneficiary_profiles.sqlite3`. Protect this database with filesystem access
controls. The former background Google search scheduler is no longer started.

## Research profiles from chunk files

Run `tools/research_chunks.py` from the VS Code terminal to launch independent
Ollama research requests. Install the optional agent dependencies with
`.venv/bin/pip install -e ".[agent]"`, and configure `OLLAMA_HOST` and
`OLLAMA_MODEL` (or pass `--host` and `--model`). Their defaults match the
project Ollama agent: `http://192.168.1.45:11434` and `qwen4:35b-a3b`.
Run a SearXNG instance with JSON search output enabled (in its `settings.yml`,
include `json` under `search.formats`). The runner uses `http://localhost:8888`
by default; set `SEARXNG_URL` or pass `--searxng-url` to use another instance.
Set `BELASTING_MCP_WRITE_TOKEN` in the environment or project `.env` to enable
MCP profile writes. Search requests go to SearXNG and its configured upstream
search engines; page text is sent to the configured Ollama server.

```sh
.venv/bin/python tools/research_chunks.py --chunk chunk_0000.json
.venv/bin/python tools/research_chunks.py
```

The first command limits the run to one chunk; repeat `--chunk` to select more.
Add `--limit 2` to process at most two entries across the selected chunks.
Without it, the runner processes all `chunk_*.json` files in order. For each
entity it asks one agent to discover up to eight source pages, adds their URLs
in a `websites` list in the chunk, then asks a separate agent to research each
page. No more than two Ollama research requests run at once. Results are saved through
the MCP profile tool, and progress is checkpointed under `.research-state/` so
an interrupted run can be resumed. Failed pages are retried on the next run;
empty discoveries remain in the chunk and can be retried by removing their
`websites` field. Existing profiles are skipped by default; `--update-existing`
creates a new version instead. Completed checkpoints remain skipped even with
that flag; remove the corresponding checkpoint entry to research it again.

The full collection contains thousands
of chunks. Start with one chunk and inspect the results. Web findings and identity
matches are unverified research claims; review source URLs and provenance before
relying on them. Do not run multiple copies of the runner at the same time: the
two-agent limit and checkpoints apply per process.


To analyze a single web page independently, use the same helper as the chunk
runner. Supply the URL, your prompt, and the Ollama server URL; `--model` is
optional and defaults to `OLLAMA_MODEL` or `qwen4:35b-a3b`:

```sh
.venv/bin/python tools/analyze_url.py 'https://example.org' \
  'Summarize what this organization does.' 'http://192.168.1.45:11434'
```

The helper downloads public HTML or plain text (up to 500 KB), analyzes long
pages in sections with Ollama, and prints its answer. It does not follow links
automatically. PDF files are not currently supported. Municipal entries get an
additional search for council membership; search results can include deeper pages.

To refresh existing profiles by age, add `--refresh-after-minutes 1440` (one
day). The runner compares each profile's UTC `submitted_at` save time, repeats
website discovery and research for profiles at or beyond the threshold, and
saves a new version while retaining history. It resumes incomplete refreshes
from checkpoints. This applies only to entries reached by the current run;
`--limit` also counts skipped entries. Avoid running multiple copies at once.

Use `--max-context 32768` on either research script to configure the Ollama
context length (default 32768, or set `OLLAMA_MAX_CONTEXT`). Choose a value
supported by your model and hardware. Website text is split only when its
conservative UTF-8 byte budget exceeds the context after reserving 2,048 tokens
for output and additional space for the prompt and chat formatting. This is an
estimate rather than an exact model-token count; larger contexts can use more
memory, especially with two concurrent requests.

Pass `--no-think` to either research script to ask Ollama to disable thinking
for models that support it. Model and Ollama versions can vary in how they
handle this option; compare extraction quality before relying on the output.

By default, the runner prioritizes exact municipality-domain council pages. For
municipalities it may stop after a batch if a matched municipality-domain page
is reported by the model as a complete council list, includes at least five
people, cites the page, and the researched results identify one mayor without
conflicting mayor names. This is a conservative heuristic based on model output,
not independent verification or a guarantee of completeness. Non-municipal
entities still research every selected source. Pass `--all-sources` to disable
early stopping and analyze all selected pages. A saved checkpoint is skipped on
later runs; to research already-saved profiles again use the refresh option.

Use `--compare-thinking` to analyze every selected page twice, once with
thinking enabled and once disabled, using the same downloaded page. The runner
prints both responses, their durations, and field-level differences. It stores
the non-thinking response and comparison in the research checkpoint; only the
thinking response is used to build the saved profile. This comparison does not
establish which answer is correct. The option disables early stopping and is
mutually exclusive with `--no-think`. Existing saved profiles are still skipped
unless selected for refresh, and completed comparisons are reused on resume.
The two modes run sequentially per page; at most two pages run concurrently.

Before saving, the runner asks Ollama to reconcile leadership fields, board
members, people and source-attributed evidence across the matched pages. By default it uses the research model; pass `--reconcile-model`
to select another installed model. Source records, proposed groups and warnings
are retained in the research checkpoint. The runner validates that every record
is accounted for and refuses proposed merges without matching names and a common
role or identifier. Unresolved duplicates and conflicting mayor or council-chair
assignments are flagged in the profile notes. This is a heuristic and needs human
review; source reports remain in the checkpoint. Conflicting leadership values
are left empty and recorded in notes. Existing saved
profiles are not changed unless refreshed. If reconciliation input exceeds the
context budget, the profile is not saved and research remains checkpointed.

Search discovery uses `tools/search_cache.py`: successful, nonempty SearXNG
responses are stored in `.research-state/search_cache.sqlite3`, keyed by the
exact query and SearXNG endpoint. They include the full response, the retrieval
time, and any reported upstream-engine errors. By default the runner reuses
results for seven days (`--search-cache-age-minutes 10080`); use `0` to bypass
cache reads, or `--search-cache` to select another file. Failed or empty
searches are not cached. Profile refresh also uses cached searches within this
age unless cache reads are bypassed. Previously saved `websites` are still used
without searching until refreshed.

To use the search service directly and populate or inspect the cache:

```sh
.venv/bin/python tools/search_cache.py 'Farys Gent raad van bestuur'
```
