"""MCP server for official Belgian tax information."""

import asyncio
from collections import deque
from ipaddress import ip_address
from time import monotonic
import os
import hmac
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from .enrichment import EnrichmentStore, EnrichmentConfig
from .profiles import ProfileInput, ProfileStore, ProfileRecord, ProfileInspection, PersonRolesInspection
from .tax_rates import TaxRatesError, lookup_income_tax_rates
from .subsidy_register import research_recipient, search_register
from .subsidy_sqlite import query_subsidies

mcp = MCPServer("Belgian Tax Information")


## @brief Describe one register award without losing its distinct source fields.
## @details Concrete types let MCP publish the complete record schema to clients.
class SubsidyRecord(BaseModel):
    policy_domain: str
    theme: str
    subtheme: str
    provider: str
    kbo_number: str
    establishment: str
    recipient_name: str
    postal_code: str
    municipality: str
    country: str
    year: int
    awarded_amount_eur: int
    paid_amount_eur: int


## @brief Describe the source and version behind a subsidy search result.
## @details Clients need this provenance to interpret the register's coverage.
class SubsidyDataset(BaseModel):
    name: str
    version: str
    record_count: int
    source_file: str


## @brief Describe which filters and matching rule produced a search.
## @details Echoing normalized filters makes exact KBO precedence visible.
class SubsidyQuery(BaseModel):
    match_type: str
    kbo_number: str | None
    name: str | None
    municipality: str | None
    postal_code: str | None


## @brief Publish the full structured result of a local subsidy search.
## @details Explicit nested models avoid MCP's unsupported untyped dict schema.
class SubsidySearchResponse(BaseModel):
    dataset: SubsidyDataset
    query: SubsidyQuery
    total_matches: int
    ambiguous: bool
    results_truncated: bool
    results: list[SubsidyRecord]


## @brief Describe the execution boundary visible to analytical query clients.
## @details Echoing the SQL and tables makes generated answers auditable.
class SubsidySqlQuery(BaseModel):
    sql: str
    limit: int | None
    next_cursor: str | None
    row_count: int
    truncated: bool
    tables: list[str]


## @brief Keep each imported release traceable to its exact CSV bytes.
## @details Distinct releases can be compared without confusing calendar year and version.
class SubsidyRelease(BaseModel):
    year: int
    version: str
    source_file: str
    sha256: str
    record_count: int


## @brief Publish bounded rows with their source release metadata.
## @details Dynamic columns are needed for model-composed aggregates and groupings.
class SubsidySqlResponse(BaseModel):
    query: SubsidySqlQuery
    columns: list[str]
    rows: list[dict[str, str | int | float | None]]
    datasets: list[SubsidyRelease]


## @brief Represent an attributed research source returned by the provider.
## @details Separate citation metadata supports traceable client-side findings.
class ResearchCitation(BaseModel):
    url: str
    title: str


## @brief Represent one bounded research statement and its evidence context.
## @details Keeping attribution and uncertainty typed preserves cautious reporting.
class ResearchItem(BaseModel):
    text: str
    category: str
    status: str
    uncertainty: str
    citation_url: str
    attribution: str


## @brief Describe the provider's retrieval outcome and timestamp.
## @details The timestamp is absent on failure and populated after successful retrieval.
class ResearchRetrieval(BaseModel):
    status: str
    retrieved_at: str | None


## @brief Publish the stable shape returned by optional recipient research.
## @details Explicit item lists let MCP serialize every supported research field.
class SubsidyResearchResponse(BaseModel):
    provider: str | None
    identity_confidence: str
    identity_match_basis: str
    activities: list[ResearchItem]
    positive_findings: list[ResearchItem]
    critical_findings: list[ResearchItem]
    incident_findings: list[ResearchItem]
    citations: list[ResearchCitation]
    retrieval: ResearchRetrieval
    uncertainty: str


## @brief Look up tax brackets for local Python callers.
## @details The lookup runs off the asyncio event loop because it performs
## blocking HTTP work. Expected source and year errors become MCP tool errors,
## while valid values retain their official source URL and structured fields.
## @param income_year Year in which the income was earned.
## @return Federal brackets, tax-free amount, assessment year, and source URL.
async def get_income_tax_brackets(
    income_year: Annotated[int, Field(strict=True)],
) -> dict[str, int | str | list[dict[str, int | float | None]]]:
    """Return federal personal income tax brackets for a published income year.

    Bounds use euros. Each lower bound is inclusive and each upper bound is
    exclusive. A null upper bound means that the final bracket has no limit.
    """
    try:
        rates = await asyncio.to_thread(lookup_income_tax_rates, income_year)
    except TaxRatesError as error:
        raise ToolError(str(error)) from error
    except Exception as error:
        raise ToolError("FPS Finance tax-rate information is currently unavailable.") from error

    return {
        "tax_type": "Belgian federal personal income tax",
        "income_year": income_year,
        "assessment_year": rates["assessment_year"],
        "currency": "EUR",
        "bracket_boundaries": "Lower bounds are inclusive. Upper bounds are exclusive.",
        "brackets": rates["brackets"],
        "basic_tax_free_amount": rates["basic_tax_free_amount"],
        "source_url": rates["source_url"],
    }


## @brief Expose the bundled register as a bounded, read-only MCP search.
## @details Local data avoids external lookups and preserves exact KBO precedence.
@mcp.tool(structured_output=True)
async def search_subsidy_register(
    kbo_number: Annotated[str | None, Field(default=None, max_length=32)] = None,
    name: Annotated[str | None, Field(default=None, max_length=200)] = None,
    municipality: Annotated[str | None, Field(default=None, max_length=100)] = None,
    postal_code: Annotated[str | None, Field(default=None, max_length=16)] = None,
    limit: Annotated[int, Field(default=25, strict=True, ge=1, le=100)] = 25,
) -> SubsidySearchResponse:
    """Search all bundled Flemish subsidy releases by KBO number, name, or location."""
    try:
        return await asyncio.to_thread(search_register, kbo_number, name, municipality, postal_code, limit)
    except ValueError as error:
        raise ToolError(str(error)) from error


# Caddy overwrites X-Client-IP on the isolated Compose network. Only enable
# this setting behind that proxy. The single event loop updates the window
# synchronously, before handing work to a worker thread.
_sql_window: deque[tuple[float, str]] = deque()


def _check_sql_quota(peer: str, maximum: int) -> None:
    address = str(ip_address(peer))
    now = monotonic()
    while _sql_window and _sql_window[0][0] <= now - 60:
        _sql_window.popleft()
    if len(_sql_window) >= 600 or sum(ip == address for _, ip in _sql_window) >= maximum:
        raise ToolError("SQL request limit reached. Try again in one minute.")
    _sql_window.append((now, address))


## @brief Allow model-composed cross-year analysis of the local CSV releases.
## @details The SQLite authorizer restricts reads and limits response size.
@mcp.tool(structured_output=True)
async def query_subsidy_register(
    sql: Annotated[str, Field(min_length=1, max_length=10_000)],
    limit: Annotated[int | None, Field(ge=1, strict=True)] = None,
    cursor: Annotated[str | None, Field(max_length=84)] = None,
    ctx: Context = None,
) -> SubsidySqlResponse:
    """Read subsidies and dataset_releases with one SELECT. Use a unique ORDER BY
    (e.g. year, source_row_number). Repeat identical SQL with query.next_cursor
    as cursor until null. Optional limit sets a smaller page size.
    """
    try:
        quota = os.getenv("BELASTING_MCP_SQL_PER_MINUTE")
        if quota is not None and os.getenv("BELASTING_MCP_TRANSPORT") == "streamable-http":
            headers = ctx.headers if ctx else None
            if not headers or not headers.get("x-client-ip"):
                raise ToolError("Missing client address from reverse proxy.")
            _check_sql_quota(headers["x-client-ip"], int(quota))
        return await asyncio.to_thread(query_subsidies, sql, limit, cursor=cursor)
    except ValueError as error:
        raise ToolError(str(error)) from error


## @brief Run recipient research on explicit request from Python.
## @details The provider contract accepts JSON APIs and never scrapes search result pages.
async def research_subsidy_recipient(
    kbo_number: Annotated[str | None, Field(default=None, max_length=32)] = None,
    name: Annotated[str | None, Field(default=None, max_length=200)] = None,
    municipality: Annotated[str | None, Field(default=None, max_length=100)] = None,
) -> SubsidyResearchResponse:
    """Research a subsidy recipient through an optional configured HTTP JSON provider."""
    return await asyncio.to_thread(research_recipient, kbo_number, name, municipality)


class EnrichmentSource(BaseModel):
    url: str
    discovered_at: str


class EnrichmentJob(BaseModel):
    id: int
    kbo: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    error: str | None


class EnrichmentHistory(BaseModel):
    id: int
    kbo: str
    job_id: int
    status: str
    refreshed_at: str
    error: str | None


class BeneficiaryEnrichment(BaseModel):
    kbo: str
    name: str
    municipality: str
    website_url: str | None
    last_refreshed_at: str | None
    sources: list[EnrichmentSource]
    jobs: list[EnrichmentJob]
    history: list[EnrichmentHistory]


class BeneficiaryEnrichmentResponse(BaseModel):
    beneficiary: BeneficiaryEnrichment | None


class EnrichmentStatusResponse(BaseModel):
    beneficiaries: int
    jobs: dict[str, int]


## @brief Expose persisted discovery state without inferring claims.
## @details Bounded history gives clients a traceable view of each KBO refresh.
async def inspect_beneficiary_enrichment(
    kbo_number: Annotated[str, Field(min_length=1, max_length=32)],
) -> BeneficiaryEnrichmentResponse:
    """Inspect one beneficiary, its source URLs, jobs, and refresh history."""
    try:
        store = EnrichmentStore(EnrichmentConfig().path)
        return {"beneficiary": await asyncio.to_thread(store.inspect, kbo_number)}
    except ValueError as error:
        raise ToolError(str(error)) from error


## @brief Read background job counts for local monitoring.
## @details Counts allow operators to spot a stalled or failing source API.
async def get_enrichment_status() -> EnrichmentStatusResponse:
    """Return beneficiary and research job counts."""
    store = EnrichmentStore(EnrichmentConfig().path)
    return await asyncio.to_thread(store.status)


## @brief Require an explicit secret for every profile mutation.
## @details A missing configuration disables writes; comparison never exposes the secret.
def _authorize_write(token: str) -> None:
    expected = os.getenv("BELASTING_MCP_WRITE_TOKEN", "")
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise ToolError("Profile write authorization failed")


## @brief Persist a manually supplied profile and retain its previous versions.
async def save_beneficiary_profile(profile: ProfileInput, write_token: str) -> ProfileRecord:
    """Save a validated beneficiary profile. Requires BELASTING_MCP_WRITE_TOKEN."""
    _authorize_write(write_token)
    return ProfileStore().save(profile)


## @brief Read the current profile and prior submissions locally.
async def inspect_beneficiary_profile(kbo_number: str) -> ProfileInspection:
    """Inspect manual profile data and up to 100 previous versions by KBO number."""
    try:
        return ProfileStore().inspect(kbo_number)
    except ValueError as error:
        raise ToolError(str(error)) from error


## @brief Show all current entity functions linked by an explicit person reference.
## @details Only the latest submitted profile for each KBO contributes roles.
async def inspect_person_roles(person_id: str) -> PersonRolesInspection:
    """Inspect a person's current functions across entity profiles."""
    try:
        return ProfileStore().inspect_person_roles(person_id)
    except ValueError as error:
        raise ToolError(str(error)) from error


## @brief Parse an explicit HTTP boolean setting.
## @details Reject typos so deployment settings cannot silently change behavior.
def _http_bool(name: str) -> bool:
    value = os.getenv(name, "false").lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


## @brief Read a comma-separated security allowlist.
## @details Public listeners must declare their expected Host and Origin values.
def _http_allowlist(name: str) -> list[str]:
    return [item.strip() for item in os.getenv(name, "").split(",") if item.strip()]


## @brief Start the selected MCP transport.
## @details Loopback is the safe default; public binding requires an explicit
## opt-in because this server has no built-in authentication or TLS.
def main() -> None:
    """Start the server using its configured transport."""
    transport = os.getenv("BELASTING_MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    if transport != "streamable-http":
        raise ValueError("BELASTING_MCP_TRANSPORT must be stdio or streamable-http")

    host = os.getenv("BELASTING_MCP_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "::1", "localhost"} and not _http_bool("BELASTING_MCP_ALLOW_PUBLIC_BIND"):
        raise ValueError("Non-loopback HTTP binding requires BELASTING_MCP_ALLOW_PUBLIC_BIND=true")
    port = int(os.getenv("BELASTING_MCP_PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("BELASTING_MCP_PORT must be between 1 and 65535")
    path = os.getenv("BELASTING_MCP_PATH", "/mcp")
    if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
        raise ValueError("BELASTING_MCP_PATH must be an absolute URL path")
    public_bind = _http_bool("BELASTING_MCP_ALLOW_PUBLIC_BIND")
    if public_bind:
        allowed_hosts = _http_allowlist("BELASTING_MCP_ALLOWED_HOSTS")
        allowed_origins = _http_allowlist("BELASTING_MCP_ALLOWED_ORIGINS")
        if not allowed_hosts or not allowed_origins:
            raise ValueError(
                "Public HTTP binding requires BELASTING_MCP_ALLOWED_HOSTS and "
                "BELASTING_MCP_ALLOWED_ORIGINS"
            )
    else:
        host_for_url = f"[{host}]" if ":" in host and not host.startswith("[") else host
        allowed_hosts = list(dict.fromkeys([host, host_for_url, f"{host_for_url}:{port}"]))
        allowed_origins = []
    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path=path,
        stateless_http=_http_bool("BELASTING_MCP_STATELESS_HTTP"),
        json_response=_http_bool("BELASTING_MCP_JSON_RESPONSE"),
        transport_security=TransportSecuritySettings(
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        ),
    )


if __name__ == "__main__":
    main()
