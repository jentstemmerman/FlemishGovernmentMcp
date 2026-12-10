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
