"""Read-only analytical SQLite layer for packaged subsidy CSV releases."""

import csv
import hashlib
import math
import re
import sqlite3
from importlib.resources import files
from pathlib import Path
from threading import Lock
from time import monotonic

from .subsidy_register import _normalize_kbo

_FILE_NAME = re.compile(r"subsidieregister_(\d{4})_(V\d+)_CSV\.csv\Z", re.IGNORECASE)
_AMOUNT = re.compile(r"-?(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3})+|\d{1,3}(?: \d{3})+)")
_HEADERS = (
    "Beleidsdomein", "Thema", "Subthema", "Verstrekker", "KBO-nr",
    "Vestiging", "Naam subsidieontvanger", "Postcode", "Gemeente", "Land",
    "Jaar", "Toegekend (EUR)", "Betaald (EUR)",
)
_FIELDS = (
    "policy_domain", "theme", "subtheme", "provider", "kbo_number", "establishment",
    "recipient_name", "postal_code", "municipality", "country", "year",
    "awarded_amount_eur", "paid_amount_eur", "release_version", "source_file",
    "source_row_number", "source_line_number",
)
_FUNCTIONS = {"abs", "avg", "coalesce", "count", "ifnull", "length", "lower", "max", "min",
              "nullif", "round", "substr", "sum", "total", "trim", "upper"}
_MAX_RESULTS = 100
_MAX_SQL_LENGTH = 10_000
_MAX_QUERY_SECONDS = 5
_store_lock = Lock()
_default_store = None


## @brief Discover only named CSV releases from the package or an explicit path.
## @details A fixed release pattern keeps Excel exports and unrelated files out of totals.
def discover_csvs(import_path: str | Path | None = None) -> list:
    """Find versioned CSV releases while ignoring unrelated files such as Excel exports."""
    if import_path is None:
        root = files("belasting_mcp").joinpath("data")
        sources = list(root.iterdir())
    else:
        root = Path(import_path)
        if not root.exists():
            raise ValueError(f"Import path does not exist: {root}")
        sources = [root] if root.is_file() else list(root.iterdir())
    found = sorted((source for source in sources if _FILE_NAME.fullmatch(source.name)),
                   key=lambda source: source.name)
    if not found:
        raise ValueError("No versioned subsidy CSV files were found.")
    years = [_FILE_NAME.fullmatch(source.name).group(1) for source in found]
    if len(set(years)) != len(years):
        raise ValueError("Import path contains multiple releases for one year.")
    return found


def _amount(value: str, source: str, row_number: int) -> int:
    """Reject malformed monetary values so aggregates cannot silently change meaning."""
    value = value.strip()
    if not _AMOUNT.fullmatch(value):
        raise ValueError(f"Invalid amount in {source}, row {row_number}: {value!r}")
    return int(value.replace(",", "").replace(".", "").replace(" ", ""))


def _row_values(row: dict, year: int, version: str, source: str,
                row_number: int, line_number: int) -> tuple:
    """Keep the source row identity alongside normalized values for audit trails."""
    try:
        row_year = int(row["Jaar"].strip())
    except (ValueError, AttributeError) as error:
        raise ValueError(f"Invalid year in {source}, row {row_number}.") from error
    if row_year != year:
        raise ValueError(f"Year mismatch in {source}, row {row_number}.")
    fields = [row[header].strip() for header in _HEADERS[:10]]
    fields[4] = _normalize_kbo(fields[4])
    return (*fields, row_year, _amount(row[_HEADERS[11]], source, row_number),
            _amount(row[_HEADERS[12]], source, row_number), version, source,
            row_number, line_number)


def _create_schema(connection: sqlite3.Connection) -> None:
    """Expose a small stable schema so model queries have an explicit boundary."""
    connection.executescript("""
        CREATE TABLE dataset_releases (
            year INTEGER PRIMARY KEY, version TEXT NOT NULL, source_file TEXT NOT NULL,
            sha256 TEXT NOT NULL, record_count INTEGER NOT NULL
        );
        CREATE TABLE subsidies (
            policy_domain TEXT, theme TEXT, subtheme TEXT, provider TEXT,
            kbo_number TEXT, establishment TEXT, recipient_name TEXT,
            postal_code TEXT, municipality TEXT, country TEXT, year INTEGER,
            awarded_amount_eur INTEGER, paid_amount_eur INTEGER,
            release_version TEXT, source_file TEXT, source_row_number INTEGER,
            source_line_number INTEGER
        );
        CREATE INDEX subsidies_year ON subsidies(year);
        CREATE INDEX subsidies_kbo ON subsidies(kbo_number);
    """)


def _import_csv(connection: sqlite3.Connection, source) -> None:
    """Fail the whole import on a bad release instead of serving partial totals."""
    match = _FILE_NAME.fullmatch(source.name)
    year, version = int(match.group(1)), match.group(2).upper()
    digest = hashlib.sha256()
    with source.open("rb") as raw:
        for chunk in iter(lambda: raw.read(1024 * 1024), b""):
            digest.update(chunk)
    count = 0
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=";")
        if tuple(reader.fieldnames or ()) != _HEADERS:
            raise ValueError(f"Unexpected CSV header in {source.name}.")
        for row in reader:
            count += 1
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Malformed CSV in {source.name}, row {count}.")
            values = _row_values(row, year, version, source.name, count, reader.line_num)
            connection.execute(f"INSERT INTO subsidies ({', '.join(_FIELDS)}) VALUES ({', '.join('?' for _ in _FIELDS)})", values)
    connection.execute("INSERT INTO dataset_releases VALUES (?, ?, ?, ?, ?)",
                       (year, version, source.name, digest.hexdigest(), count))


def _column_names(description) -> list[str]:
    """Disambiguate joins so duplicate SQL column names cannot overwrite a result value."""
    used = set()
    names = []
    for column in description:
        name = column[0]
        candidate = name
        suffix = 2
        while candidate in used:
            candidate = f"{name}_{suffix}"
            suffix += 1
        names.append(candidate)
        used.add(candidate)
    return names


def _result_rows(columns: list[str], fetched: list[tuple]) -> list[dict]:
    """Require JSON-compatible scalar values in the public MCP response."""
    if any(not isinstance(value, (str, int, float, type(None)))
           or isinstance(value, float) and not math.isfinite(value)
           for row in fetched for value in row):
        raise ValueError("Query returned a value that cannot be represented as JSON.")
    return [dict(zip(columns, row)) for row in fetched]


## @brief Hold an immutable snapshot of imported releases for safe repeated queries.
## @details In-memory SQLite avoids an unmanaged database file with unclear freshness.
class SubsidyStore:
    """Own one immutable SQLite snapshot of selected subsidy CSV releases."""

    def __init__(self, import_path: str | Path | None = None):
        self._connection = sqlite3.connect(":memory:", check_same_thread=False)
        self._lock = Lock()
        try:
            _create_schema(self._connection)
            with self._connection:
                for source in discover_csvs(import_path):
                    _import_csv(self._connection, source)
            self._connection.execute("PRAGMA query_only = ON")
        except Exception:
            self._connection.close()
            raise

    def close(self) -> None:
        """Release the snapshot when an explicit import is no longer needed."""
        self._connection.close()

    ## @brief Execute model SQL only within the approved read boundary.
    ## @details Validation and a row cap prevent accidental mutation or oversized replies.
    def query(self, sql: str, limit: int = 50) -> dict:
        """Run bounded analytics without giving model SQL access to SQLite internals."""
        if not isinstance(sql, str) or len(sql) > _MAX_SQL_LENGTH or not re.match(r"\s*(SELECT|WITH)\b", sql, re.I):
            raise ValueError("Query must be a single SELECT statement.")
        if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {_MAX_RESULTS}.")
        with self._lock:
            return self._run_query(sql, limit)

    def _run_query(self, sql: str, limit: int) -> dict:
        """Apply SQLite's authorizer during prepare and execution to enforce read scope."""
        connection = self._connection
        read_tables = set()

        def authorize(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if (action == sqlite3.SQLITE_READ and database in {"main", None}
                    and arg1 in {"subsidies", "dataset_releases"}):
                read_tables.add(arg1)
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _FUNCTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        deadline = monotonic() + _MAX_QUERY_SECONDS
        connection.set_authorizer(authorize)
        connection.set_progress_handler(lambda: monotonic() > deadline, 1_000)
        try:
            cursor = connection.execute(sql)
            if not read_tables:
                raise ValueError("Query must read an approved subsidy table.")
            columns = _column_names(cursor.description)
            fetched = cursor.fetchmany(limit + 1)
            query_tables = sorted(read_tables)
            rows = _result_rows(columns, fetched[:limit])
            releases = [dict(zip(("year", "version", "source_file", "sha256", "record_count"), row))
                        for row in connection.execute("SELECT * FROM dataset_releases ORDER BY year")]
        except sqlite3.Error as error:
            raise ValueError(f"Invalid or disallowed SELECT: {error}") from error
        finally:
            connection.set_progress_handler(None, 0)
            connection.set_authorizer(None)
        return {"query": {"sql": sql, "limit": limit, "row_count": min(len(fetched), limit),
                          "truncated": len(fetched) > limit, "tables": query_tables},
                "columns": columns, "rows": rows,
                "datasets": releases}


## @brief Share the packaged snapshot across tool calls.
## @details Reuse avoids reparsing hundreds of thousands of CSV rows per request.
def query_subsidies(sql: str, limit: int = 50, import_path: str | Path | None = None) -> dict:
    """Reuse the packaged snapshot so repeated MCP calls do not reparse four large CSVs."""
    global _default_store
    if import_path is not None:
        store = SubsidyStore(import_path)
        try:
            return store.query(sql, limit)
        finally:
            store.close()
    with _store_lock:
        if _default_store is None:
            _default_store = SubsidyStore()
        store = _default_store
    return store.query(sql, limit)
