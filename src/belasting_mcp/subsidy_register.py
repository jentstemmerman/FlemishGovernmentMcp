"""Read the bundled Flemish subsidy register and optionally research recipients."""

import csv
import json
import http.client
import os
import re
import socket
import ssl
import string
from datetime import datetime, timezone
from importlib.resources import files
from ipaddress import ip_address
from threading import Lock
from time import monotonic
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DATASET_NAME = "Flemish subsidy register"
_CACHE_TTL_SECONDS = 300
_MAX_RESULTS = 100
_REQUEST_TIMEOUT_SECONDS = 10
_MAX_RESPONSE_BYTES = 1_000_000
_MAX_PROVIDER_ITEMS = 50
_MAX_TEXT_LENGTH = 2_000
_rows_cache: tuple[float, list[dict[str, str]]] | None = None
_rows_lock = Lock()


## @brief Normalize registry identifiers to digits for reliable exact comparison.
## @details Belgian KBO identifiers may be entered with punctuation or a country prefix.
def _normalize_kbo(value: str | None) -> str:
    """Return the digits used to compare a Belgian enterprise number."""
    normalized = re.sub(r"\D", "", value or "")
    if normalized.startswith("32") and len(normalized) == 12:
        normalized = normalized[2:]
    return normalized


## @brief Load the packaged CSV once so searches remain independent of process cwd.
## @details The short bounded cache avoids reparsing the 100k-row register on every call.
def _load_rows() -> list[dict[str, str]]:
    global _rows_cache
    with _rows_lock:
        now = monotonic()
        if _rows_cache is not None and _rows_cache[0] > now:
            return _rows_cache[1]
        # Use the same release discovery and validation as the analytical tool.
        from .subsidy_sqlite import discover_csvs
        rows = []
        for path in discover_csvs(files("belasting_mcp").joinpath("data")):
            with path.open("r", encoding="utf-8-sig", newline="") as source:
                rows.extend(csv.DictReader(source, delimiter=";"))
        _rows_cache = (now + _CACHE_TTL_SECONDS, rows)
        return rows


## @brief Translate source columns into a stable, language-neutral record schema.
## @details Keeping source labels out of the tool contract makes client handling stable.
def _public_record(row: dict[str, str]) -> dict:
    """Convert one source row while preserving awarded and paid amounts separately."""
    return {
        "policy_domain": row["Beleidsdomein"],
        "theme": row["Thema"],
        "subtheme": row["Subthema"],
        "provider": row["Verstrekker"],
        "kbo_number": _normalize_kbo(row["KBO-nr"]),
        "establishment": row["Vestiging"],
        "recipient_name": row["Naam subsidieontvanger"],
        "postal_code": row["Postcode"],
        "municipality": row["Gemeente"],
        "country": row["Land"],
        "year": int(row["Jaar"]),
        "awarded_amount_eur": _parse_amount(row["Toegekend (EUR)"]),
        "paid_amount_eur": _parse_amount(row["Betaald (EUR)"]),
    }


## @brief Parse Belgian-formatted whole-euro source amounts without conflating fields.
## @details Thousands separators vary between rows; only digits are meaningful here.
def _parse_amount(value: str) -> int:
    """Parse an amount represented as whole euros in the source register."""
    digits = re.sub(r"\D", "", value)
    if not digits:
        raise ValueError("The subsidy register contains an invalid amount.")
    return -int(digits) if value.strip().startswith("-") else int(digits)


## @brief Search source records with exact KBO precedence and bounded results.
## @details KBO matching is exact and suppresses broad text matches to avoid mixed identities.
def search_register(
    kbo_number: str | None = None,
    name: str | None = None,
    municipality: str | None = None,
    postal_code: str | None = None,
    limit: int = 25,
) -> dict:
    """Search the local read-only subsidy register and report ambiguity explicitly."""
    if not 1 <= limit <= _MAX_RESULTS:
        raise ValueError(f"limit must be between 1 and {_MAX_RESULTS}.")
    normalized_kbo = _normalize_kbo(kbo_number)
    if kbo_number and len(normalized_kbo) != 10:
        raise ValueError("kbo_number must contain a valid 10-digit Belgian KBO number.")
    if not any((normalized_kbo, name, municipality, postal_code)):
        raise ValueError("Provide at least one KBO number, name, municipality, or postal code filter.")

    rows = _load_rows()
    if normalized_kbo:
        matches = [row for row in rows if _normalize_kbo(row["KBO-nr"]) == normalized_kbo]
        match_type = "exact_kbo"
    else:
        matches = rows
        match_type = "filters"
    if name and not normalized_kbo:
        wanted = name.casefold().strip()
        matches = [row for row in matches if wanted in row["Naam subsidieontvanger"].casefold()]
    if municipality and not normalized_kbo:
        wanted = municipality.casefold().strip()
        matches = [row for row in matches if wanted in row["Gemeente"].casefold()]
    if postal_code and not normalized_kbo:
        matches = [row for row in matches if row["Postcode"].strip() == postal_code.strip()]
    matches.sort(key=lambda row: (
        row["Naam subsidieontvanger"].casefold(),
        int(row["Jaar"]),
        row["Thema"].casefold(),
        row["Verstrekker"].casefold(),
    ))
    identities = {(row["KBO-nr"], row["Naam subsidieontvanger"], row["Gemeente"]) for row in matches}
    return {
        "dataset": {"name": DATASET_NAME, "version": "multiple", "record_count": len(rows), "source_file": "multiple"},
        "query": {"match_type": match_type, "kbo_number": normalized_kbo or None, "name": name, "municipality": municipality, "postal_code": postal_code},
        "total_matches": len(matches),
        "ambiguous": len(identities) > 1 and not normalized_kbo,
        "results_truncated": len(matches) > limit,
        "results": [_public_record(row) for row in matches[:limit]],
    }


## @brief Call a configured research API only after explicit user opt-in.
## @details Search-engine result pages are never fetched; the endpoint must return a JSON research object.
def research_recipient(
    kbo_number: str | None = None,
    name: str | None = None,
    municipality: str | None = None,
) -> dict:
    """Return cautious API research, or a clear unavailable-provider response."""
    endpoint = os.environ.get("SUBSIDY_RESEARCH_API_URL", "").strip()
    api_key = os.environ.get("SUBSIDY_RESEARCH_API_KEY", "").strip()
    base = {
        "provider": "http_json_api" if endpoint else None,
        "identity_confidence": "unverified",
        "identity_match_basis": "unresolved",
        "activities": [],
        "positive_findings": [],
        "critical_findings": [],
        "incident_findings": [],
        "citations": [],
        "retrieval": {"status": "unavailable", "retrieved_at": None},
        "uncertainty": "External research is opt-in and requires a configured JSON API provider.",
    }
    if not endpoint:
        return base
    if not _is_public_https_url(endpoint):
        base["retrieval"] = {"status": "invalid_provider_url", "retrieved_at": None}
        base["uncertainty"] = "The research provider must use HTTPS on a public hostname."
        return base
    if not kbo_number and not (name and municipality):
        base["retrieval"] = {"status": "identity_required", "retrieved_at": None}
        base["uncertainty"] = "Provide a KBO number or both recipient name and municipality before research."
        return base

    identity = _resolve_research_identity(kbo_number, name, municipality)
    base["identity_confidence"] = identity["confidence"]
    base["identity_match_basis"] = identity["basis"]
    if identity["confidence"] not in {"high", "medium"}:
        base["retrieval"] = {"status": "identity_ambiguous", "retrieved_at": None}
        base["uncertainty"] = "The register match is too weak to associate external claims with this recipient."
        return base
    payload = {"kbo_number": _normalize_kbo(kbo_number) or None, "name": name, "municipality": municipality}
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        data = _post_to_public_endpoint(endpoint, payload, headers)
        return _validated_research_result(base, data)
    except Exception:
        base["retrieval"] = {"status": "provider_error", "retrieved_at": None}
        base["uncertainty"] = "The configured provider could not return validated research; no external claims are included."
        return base


## @brief Prevent configured research calls from reaching local or plaintext services.
## @details The provider is deployment configuration and must not become an SSRF route.
def _is_public_https_url(endpoint: str) -> bool:
    """Reject malformed endpoints before DNS validation or outbound access."""
    parsed = urlparse(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.fragment or "\\" in endpoint
            or any(char.isspace() or char in string.whitespace for char in endpoint)):
        return False
    try:
        parsed.port
    except ValueError:
        return False
    try:
        address = ip_address(parsed.hostname)
    except ValueError:
        hostname = parsed.hostname.rstrip(".").casefold()
        labels = hostname.split(".")
        return ("." in hostname and hostname not in {"localhost", "localhost.localdomain"}
                and len(hostname) <= 253 and all(
                    label and len(label) <= 63 and label[0].isalnum() and label[-1].isalnum()
                    and all(char.isalnum() or char == "-" for char in label)
                    for label in labels))
    return address.is_global


## @brief Validate DNS answers and issue HTTPS directly to the vetted address.
## @details Every DNS answer must be public, and the connection dials one validated IP directly.
##          This prevents mixed-answer bypasses and a second resolver lookup during connect.
def _post_to_public_endpoint(endpoint: str, payload: dict, headers: dict) -> dict:
    """POST JSON without redirects, after validating every resolved destination."""
    if not _is_public_https_url(endpoint):
        raise ValueError("Provider URL is invalid or not a public HTTPS URL.")
    parsed = urlparse(endpoint)
    port = parsed.port or 443
    host = parsed.hostname
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    try:
        addresses = {str(ip_address(answer[4][0])) for answer in answers}
    except (IndexError, ValueError, TypeError):
        raise ValueError("Provider hostname returned an invalid DNS answer.") from None
    if not addresses or any(not ip_address(address).is_global for address in addresses):
        raise ValueError("Provider hostname resolves to a non-public address.")
    address = sorted(addresses)[0]
    connection = _PinnedHTTPSConnection(host, address, port, timeout=_REQUEST_TIMEOUT_SECONDS)
    try:
        request_path = parsed.path or "/"
        if parsed.query:
            request_path += "?" + parsed.query
        connection.request("POST", request_path,
                           body=json.dumps(payload).encode(), headers=headers)
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            raise ValueError("Provider returned a non-success status.")
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise ValueError("Provider response exceeds the size limit.")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Provider response must be an object.")
        return data
    finally:
        connection.close()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Use the vetted IP for TCP while retaining the URL hostname for TLS checks."""

    def __init__(self, host: str, address: str, port: int, timeout: int):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._validated_address = address

    def connect(self):
        self.sock = socket.create_connection((self._validated_address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


## @brief Require strong local identity evidence before asking an API about a recipient.
## @details Natural-person-like register entries need exact KBO identity and are never name-only attributed.
def _resolve_research_identity(kbo_number: str | None, name: str | None, municipality: str | None) -> dict[str, str]:
    """Return confidence and evidence basis for a unique register identity."""
    rows = _load_rows()
    if kbo_number:
        kbo = _normalize_kbo(kbo_number)
        found = [row for row in rows if _normalize_kbo(row["KBO-nr"]) == kbo]
        identities = {_identity_key(row) for row in found}
        conflicting_records = len({row.get("Naam subsidieontvanger", "") for row in found}) > 1
        confidence = "high" if len(identities) == 1 and not conflicting_records else "low"
        return {"confidence": confidence, "basis": "exact_kbo" if confidence == "high" else "unresolved_kbo"}
    if not name or not municipality:
        return {"confidence": "low", "basis": "name_only_or_missing"}
    found = [row for row in rows if row["Naam subsidieontvanger"].casefold() == name.casefold().strip()
             and row["Gemeente"].casefold() == municipality.casefold().strip()]
    identities = {_identity_key(row) for row in found}
    unique_match = len(identities) == 1 and bool(found)
    if not unique_match or len(name.split()) < 2:
        return {"confidence": "low", "basis": "ambiguous_name_municipality" if found else "no_register_match"}
    return {"confidence": "medium", "basis": "unique_name_municipality"}


## @brief Collapse repeated subsidy rows into their underlying register identity.
## @details Multiple annual awards for one KBO must not be mistaken for ambiguity.
def _identity_key(row: dict[str, str]) -> str:
    """Return the normalized enterprise number, or stable natural-person tuple."""
    kbo = _normalize_kbo(row.get("KBO-nr"))
    return kbo or "|".join((row.get("Naam subsidieontvanger", "").casefold(), row.get("Gemeente", "").casefold()))


## @brief Whitelist provider fields so untrusted API output cannot alter identity or status.
## @details Claims are included only after source citations and explicit uncertainty pass validation.
def _validated_research_result(base: dict, data: dict) -> dict:
    """Normalize provider JSON into the stable research response contract."""
    allowed = {"identity_confidence", "retrieved_at", "uncertainty", "citations",
               "activities", "positive_findings", "critical_findings", "incident_findings"}
    if set(data) - allowed:
        raise ValueError("Provider response contains unsupported fields.")
    if not isinstance(data.get("uncertainty"), str) or not data["uncertainty"].strip():
        raise ValueError("Provider response requires explicit uncertainty.")
    citations = data.get("citations", [])
    lists = ("activities", "positive_findings", "critical_findings", "incident_findings")
    if (not isinstance(citations, list) or len(citations) > _MAX_PROVIDER_ITEMS
            or not all(isinstance(item, dict) and set(item) == {"url", "title"}
                       and _valid_text(item["url"], 2048) and _valid_text(item["title"], 300)
                       for item in citations)):
        raise ValueError("Provider citations must have bounded URL and title fields.")
    validated_citation_urls = set()
    for citation in citations:
        if not _is_public_https_url(citation["url"]):
            raise ValueError("Provider citations must use safe absolute HTTPS URLs.")
        validated_citation_urls.add(citation["url"])
    for key in lists:
        values = data.get(key, [])
        if not isinstance(values, list) or len(values) > _MAX_PROVIDER_ITEMS:
            raise ValueError("Provider findings must be bounded lists.")
        for item in values:
            _validate_provider_item(key, item, validated_citation_urls)
    identity = data.get("identity_confidence")
    if identity not in {"high", "medium"}:
        raise ValueError("Provider did not confirm identity confidence.")
    local_basis = base.get("identity_match_basis")
    if local_basis == "exact_kbo":
        local_is_safe = base["identity_confidence"] == "high"
    else:
        local_is_safe = (local_basis == "unique_name_municipality"
                         and base["identity_confidence"] == "medium")
    if not local_is_safe or identity != "high":
        raise ValueError("External claims require a unique local identity and provider confirmation.")
    base.update({key: data.get(key, []) for key in lists})
    base["citations"] = citations
    # Keep local confidence visible; provider confirmation cannot strengthen it.
    base["retrieval"] = {
        "status": "ok",
        "retrieved_at": data.get("retrieved_at") or datetime.now(timezone.utc).isoformat(),
    }
    base["uncertainty"] = data["uncertainty"]
    return base


## @brief Enforce the small provider item schema and attribution requirements.
## @details A URL alone does not establish a claim, especially for adverse reporting.
def _validate_provider_item(category: str, item: object, citation_urls: set[str]) -> None:
    """Reject findings without category, status, uncertainty, or linked citation."""
    expected = {"text", "category", "status", "uncertainty", "citation_url", "attribution"}
    if not isinstance(item, dict) or set(item) != expected:
        raise ValueError("Provider finding does not match the required schema.")
    if (not _valid_text(item["text"], _MAX_TEXT_LENGTH)
            or not _valid_text(item["category"], 80)
            or not _valid_text(item["status"], 40)
            or not _valid_text(item["uncertainty"], 500)
            or not _valid_text(item["citation_url"], 2048)):
        raise ValueError("Provider finding contains invalid or unbounded text.")
    if item["citation_url"] not in citation_urls:
        raise ValueError("Provider finding must link to a listed citation.")
    if category == "activities" and item["category"] != "activity":
        raise ValueError("Activity items must use the activity category.")
    if category != "activities" and item["category"] != category.removesuffix("_findings"):
        raise ValueError("Finding category does not match its response list.")
    if item["status"] not in {"reported", "confirmed", "disputed", "alleged"}:
        raise ValueError("Provider finding status is unsupported.")
    if category in {"critical_findings", "incident_findings"}:
        if (item["status"] not in {"reported", "disputed", "alleged"}
                or not item["attribution"].strip() or not item["uncertainty"].strip()):
            raise ValueError("Adverse claims must remain attributed and explicitly uncertain.")
    elif not _valid_text(item["attribution"], 500, allow_empty=True):
        raise ValueError("Provider attribution is invalid.")


## @brief Bound all provider-supplied strings before returning them to clients.
## @details Tight limits keep the JSON contract predictable for MCP consumers.
def _valid_text(value: object, maximum: int, allow_empty: bool = False) -> bool:
    """Check that a value is a bounded string with the required content."""
    return isinstance(value, str) and len(value) <= maximum and (allow_empty or bool(value.strip()))
