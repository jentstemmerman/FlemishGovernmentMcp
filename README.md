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

## Subsidy register

`search_subsidy_register` searches the bundled 2025 Flemish subsidy register
CSV. It accepts an exact Belgian KBO number, recipient name, municipality, or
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
