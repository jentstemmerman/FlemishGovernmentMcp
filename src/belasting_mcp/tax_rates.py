"""Retrieve and cache Belgian income tax brackets from FPS Finance."""

from html.parser import HTMLParser
import re
from threading import Lock
from time import monotonic
from urllib.error import URLError
from urllib.request import Request, urlopen


## @brief Distinguish expected source problems from implementation failures.
## @details The MCP adapter can expose these lookup and selection errors with
## their useful context rather than replacing them with a generic failure.
class TaxRatesError(Exception):
    """An expected failure retrieving or selecting published tax rates."""


## @brief Official pages that publish federal rates by income year.
## @details The consolidated Justel code does not contain current indexed
## brackets, so these FPS Finance pages are the runtime source of truth.
FPS_TAX_RATES_URL = (
    "https://fin.belgium.be/nl/particulieren/belastingaangifte/"
    "inkomsten/belastingtarieven"
)
FPS_TAX_RATES_EN_URL = (
    "https://finances.belgium.be/en/private-individuals/tax-return/"
    "income/tax-rates"
)
REQUEST_TIMEOUT_SECONDS = 15
## @brief Match whole-euro values with the grouping used on FPS Finance pages.
## @details Restricting the text format prevents decimals or malformed groups
## from being silently converted into a different threshold.
_AMOUNT_PATTERN = r"(?:\d{1,3}(?:[., \u00a0\u202f]\d{3})+|\d+)"


## @brief Collect only the table and list content that carries published rates.
## @details Keeping table rows and cells intact lets validation compare the
## income-year columns without depending on unrelated page layout text.
class _TaxPageParser(HTMLParser):
    """Collect table cells and list items used on the official rates page."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.list_items: list[str] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell_parts: list[str] | None = None
        self._list_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell_parts = []
        elif tag == "li":
            self._list_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell_parts is not None and self._row is not None:
            self._row.append(" ".join(self._cell_parts).strip())
            self._cell_parts = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None
        elif tag == "li" and self._list_parts is not None:
            self.list_items.append(" ".join(self._list_parts).strip())
            self._list_parts = None

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if not text:
            return
        if self._cell_parts is not None:
            self._cell_parts.append(text)
        if self._list_parts is not None:
            self._list_parts.append(text)


## @brief Fetch one official page with a bounded wait.
## @details A request timeout prevents an unavailable government page from
## holding an MCP tool call open indefinitely.
def _fetch_page(url: str) -> str:
    """Read an FPS Finance page using a short timeout for tool calls."""
    request = Request(
        url,
        headers={"User-Agent": "BelastingMcp/0.1 (official tax table lookup)"},
    )
    with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8", errors="replace")


## @brief Detect actual human-verification responses.
## @details Drupal includes generic antibot CSS in normal pages, so the
## check uses visible challenge text and does not attempt to solve it.
def _has_access_challenge(html: str) -> bool:
    """Recognize the site's human verification page without trying to solve it."""
    lowered = html.lower()
    return any(
        marker in lowered
        for marker in (
            "enable javascript to view the page content",
            "support id:",
            "this question is for testing whether you are a human visitor",
        )
    )


## @brief Locate the published rate table and its stated year mapping.
## @details Reading both years from the header avoids mistaking an income
## year for an assessment year or assuming a year when the page changes.
## @param parser Parsed page content.
## @return Income years, assessment years, and the matching rows.
def _find_rate_table(
    parser: _TaxPageParser,
) -> tuple[list[int], list[int], list[list[str]]]:
    """Return the published income and assessment years with their table."""
    for table in parser.tables:
        for row in table:
            years = []
            assessment_years = []
            for cell in row:
                year_match = re.search(
                    r"(?:income tax year|inkomstenjaar)\s+(\d{4})", cell, re.I
                )
                if year_match:
                    assessment_match = re.search(
                        r"(?:assessment year|aanslagjaar)\s+(\d{4})", cell, re.I
                    )
                    if not assessment_match:
                        raise ValueError("An assessment year is missing from the tax table.")
                    years.append(int(year_match.group(1)))
                    assessment_years.append(int(assessment_match.group(1)))
            if years:
                if len(years) != len(set(years)) or len(assessment_years) != len(set(assessment_years)):
                    raise ValueError("The tax table contains duplicate years.")
                return years, assessment_years, table
    raise ValueError("The page does not contain a recognizable income tax table.")


## @brief Parse a whole-euro amount without lossy normalization.
## @details Mixed separators and decimals are rejected so a changed source
## format cannot silently produce a plausible but incorrect integer.
def _parse_integer_amount(value: str) -> int:
    """Parse a whole-euro amount with valid thousands grouping."""
    separators = re.findall(r"[., \u00a0\u202f]", value)
    if separators and any(separator != separators[0] for separator in separators):
        raise ValueError("An amount uses inconsistent thousands separators.")
    if not re.fullmatch(_AMOUNT_PATTERN, value):
        raise ValueError("An amount is not a grouped whole number.")
    return int(re.sub(r"[., \u00a0\u202f]", "", value))


## @brief Read the lower and upper values printed for a tax bracket.
## @details The final open-ended bracket has an ellipsis instead of a
## numeric upper value, which is represented as an absent upper bound.
def _parse_bracket_thresholds(text: str) -> list[int]:
    """Parse one displayed lower and upper limit without accepting decimals."""
    match = re.fullmatch(
        rf"\s*({_AMOUNT_PATTERN})\s*[-–]\s*({_AMOUNT_PATTERN}|[.…]+)"
        rf"\s*(?:euros?|€)\s*",
        text,
        re.I,
    )
    if not match:
        raise ValueError("A bracket threshold is not a valid whole-euro range.")
    lower_bound = _parse_integer_amount(match.group(1))
    upper_text = match.group(2)
    if re.fullmatch(r"[.…]+", upper_text):
        return [lower_bound]
    return [lower_bound, _parse_integer_amount(upper_text)]


## @brief Extract and validate all years shown on an official page.
## @details The tool fails closed when the table shape, rate order, year
## mapping, grouped thresholds, or allowance is inconsistent. Returning a
## partial or guessed table would present unsupported legal figures.
## @param html The response body from FPS Finance.
## @param source_url The official page that supplied the data.
## @return Validated data keyed by income year.
def _parse_tax_data(html: str, source_url: str) -> dict[int, dict]:
    """Extract the published year tables and basic allowances from official HTML."""
    parser = _TaxPageParser()
    parser.feed(html)
    years, assessment_years, table = _find_rate_table(parser)

    tax_rows = []
    for row in table:
        if len(row) != len(years) + 1:
            continue
        rate = re.search(r"(\d{2})\s*%", row[0])
        if rate:
            tax_rows.append((int(rate.group(1)), row[1:]))
    if len(tax_rows) != 4:
        raise ValueError("The tax table does not contain the expected four rate rows.")

    tax_free_amounts = {}
    for item in parser.list_items:
        year_match = re.search(r"(?:income tax year|inkomstenjaar)\s+(\d{4})", item, re.I)
        if not year_match:
            continue
        amount_match = re.match(
            rf"\s*({_AMOUNT_PATTERN})\s*(?:euros?|€)", item, re.I
        )
        if not amount_match:
            raise ValueError("A personal tax allowance entry is malformed.")
        amount = _parse_integer_amount(amount_match.group(1))
        year = int(year_match.group(1))
        if amount <= 0 or year in tax_free_amounts:
            raise ValueError("The tax table contains an invalid or duplicate allowance.")
        tax_free_amounts[year] = amount

    result: dict[int, dict] = {}
    for year_index, year in enumerate(years):
        bracket_rows = []
        for rate, year_cells in tax_rows:
            try:
                amounts = _parse_bracket_thresholds(year_cells[year_index])
            except ValueError as error:
                raise ValueError(f"A bracket threshold is malformed for {year}.") from error
            parsed_rate = rate / 100
            if parsed_rate <= 0 or parsed_rate >= 1:
                raise ValueError(f"A tax rate is outside its valid range for {year}.")
            bracket_rows.append((parsed_rate, amounts))

        rates = [rate for rate, _ in bracket_rows]
        if any(current <= previous for previous, current in zip(rates, rates[1:])):
            raise ValueError(f"The rate rows are not strictly increasing for {year}.")

        brackets = []
        for row_index, (rate, amounts) in enumerate(bracket_rows):
            expected_amount_count = 1 if row_index == len(bracket_rows) - 1 else 2
            if len(amounts) != expected_amount_count:
                raise ValueError(f"A bracket has malformed thresholds for {year}.")
            lower_bound = amounts[0]
            upper_bound = amounts[1] if len(amounts) == 2 else None
            brackets.append({
                "lower_bound": lower_bound,
                "upper_bound": upper_bound,
                "rate": rate,
            })

        if assessment_years[year_index] != year + 1:
            raise ValueError(f"The assessment year is invalid for income year {year}.")
        if brackets[0]["lower_bound"] != 0:
            raise ValueError(f"The first bracket does not start at zero for {year}.")
        for index, bracket in enumerate(brackets):
            upper_bound = bracket["upper_bound"]
            if upper_bound is not None and upper_bound <= bracket["lower_bound"]:
                raise ValueError(f"A bracket threshold is not increasing for {year}.")
            if index and brackets[index - 1]["upper_bound"] != bracket["lower_bound"]:
                raise ValueError(f"The bracket thresholds are inconsistent for {year}.")
            if index and bracket["rate"] <= brackets[index - 1]["rate"]:
                raise ValueError(f"The bracket rates are not increasing for {year}.")
        if year not in tax_free_amounts:
            raise ValueError(f"The basic tax-free amount is missing for {year}.")

        result[year] = {
            "assessment_year": assessment_years[year_index],
            "brackets": brackets,
            "basic_tax_free_amount": tax_free_amounts[year],
            "source_url": source_url,
        }
    return result


## @brief Select by income year, the year the income was earned.
## @details FPS Finance labels both income and assessment years. An
## unsupported year is reported with the years actually published there.
## @param income_year Year in which the income was earned.
## @param rates_by_year Data read from the official page.
## @return The rates and allowance for the requested income year.
## @throws TaxRatesError When the year is invalid or absent from the source.
def _select_tax_year(
    income_year: int,
    rates_by_year: dict[int, dict],
) -> dict:
    """Return one published year or explain which years are available."""
    if isinstance(income_year, bool) or not isinstance(income_year, int):
        raise TaxRatesError("income_year must be a whole-number income year")

    rates = rates_by_year.get(income_year)
    if rates is None:
        available_years = ", ".join(map(str, sorted(rates_by_year)))
        raise TaxRatesError(
            f"Income year {income_year} is not published on the FPS Finance rate page. "
            f"Published income years: {available_years}."
        )
    return rates


## @brief Retrieve rates from FPS Finance and its official English page.
## @details The English URL is a published locale of the same official
## guidance, so it provides an accessible alternative when the Dutch page
## requires verification or changes format. No challenge is bypassed.
## @return Validated rates for every year on one accessible official page.
## @throws TaxRatesError When neither official page can provide valid data.
def _load_tax_data() -> dict[int, dict]:
    """Fetch an official language page, trying the official English page as fallback."""
    parse_errors = []
    last_network_error: Exception | None = None
    challenge_seen = False
    for url in (FPS_TAX_RATES_URL, FPS_TAX_RATES_EN_URL):
        try:
            html = _fetch_page(url)
        except (OSError, URLError, TimeoutError) as error:
            last_network_error = error
            continue
        if _has_access_challenge(html):
            challenge_seen = True
            continue
        try:
            return _parse_tax_data(html, url)
        except ValueError as error:
            parse_errors.append(error)

    if parse_errors:
        details = "; ".join(str(error) for error in parse_errors)
        raise TaxRatesError(f"FPS Finance tax-rate page could not be parsed: {details}") from parse_errors[-1]

    unavailable_reason = "The official pages did not return usable content."
    if challenge_seen:
        unavailable_reason = "The official pages returned human verification pages."
    raise TaxRatesError(
        f"FPS Finance tax-rate information is currently unavailable. {unavailable_reason}"
    ) from last_network_error


## @brief Refresh once per day to balance freshness with source request load.
## @details Consecutive calls reuse a validated table, and the next lookup
## after expiry observes the latest official publication.
_CACHE_TTL_SECONDS = 24 * 60 * 60

## @brief Protect the process-wide cache during reads and refreshes.
## @details Holding the lock through refresh prevents duplicate concurrent
## requests and keeps callers from observing partially updated data.
_tax_data_lock = Lock()

## @brief Store one validated table and its monotonic expiration deadline.
## @details Keeping the deadline with the rates makes the snapshot's freshness
## explicit and lets expiry remain stable across wall-clock corrections.
_tax_data_cache: tuple[float, dict[int, dict]] | None = None


## @brief Return a validated table or refresh an expired one.
## @details A monotonic deadline cannot move backward when the system clock
## is corrected, keeping expiry behavior stable across wall-clock changes.
## @return Cached rates or a newly fetched validated page.
def _get_cached_tax_data() -> dict[int, dict]:
    """Refresh the shared table on demand after 24 hours."""
    global _tax_data_cache
    with _tax_data_lock:
        if _tax_data_cache is not None:
            expires_at, rates = _tax_data_cache
            if monotonic() < expires_at:
                return rates

        rates = _load_tax_data()
        _tax_data_cache = (monotonic() + _CACHE_TTL_SECONDS, rates)
        return rates


## @brief Resolve one published income year from the shared source data.
## @details The cache stores all years from a single official page fetch so
## each requested year's thresholds and allowance remain from one snapshot.
## @param income_year The year in which the income was earned.
## @return Validated progressive brackets and the basic tax-free amount.
## @throws TaxRatesError When the source is unavailable or the year is absent.
def lookup_income_tax_rates(income_year: int) -> dict:
    """Get published rates for one year, refreshing the shared cache as needed."""
    return _select_tax_year(income_year, _get_cached_tax_data())
