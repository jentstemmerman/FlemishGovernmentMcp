# Belgian Tax Information MCP

This MCP server retrieves Belgian federal personal income tax brackets by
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

The server uses the MCP stdio transport. MCP clients can call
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
release metadata. Results are limited to 100 rows; only these two tables and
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

Set `BELASTING_MCP_WRITE_TOKEN` to a nonempty secret to enable writes. Supply
that secret as `write_token` on every save call. If the setting is absent or the
secret differs, writes fail. Never put the secret in profile fields. For HTTP,
use a TLS terminating, authenticated proxy and restrict the backend listener;
the token is passed in the MCP tool request. Stdio remains the default local
transport. Profiles persist in `BELASTING_PROFILE_DB`, defaulting to
`beneficiary_profiles.sqlite3`. Protect this database with filesystem access
controls. The former background Google search scheduler is no longer started.
