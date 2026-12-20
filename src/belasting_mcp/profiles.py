"""Validated, manually submitted beneficiary profiles with immutable history."""

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BoardMember(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    role: str = Field(min_length=1, max_length=500)


## @brief Identify a person across entity profiles without guessing identity from names.
## @details The caller reuses this opaque ID wherever the same person appears.
class ProfilePerson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
    name: str = Field(min_length=1, max_length=200)
    functions: list[str] = Field(min_length=1, max_length=100)

    @field_validator("functions")
    @classmethod
    def valid_functions(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value or len(value) > 500 for value in normalized):
            raise ValueError("functions must contain 1 to 500 characters")
        if len({value.casefold() for value in normalized}) != len(normalized):
            raise ValueError("functions must be unique for each person and entity")
        return normalized


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kbo_number: str
    name: str = Field(min_length=1, max_length=200)
    head: str | None = Field(default=None, max_length=200)
    owner: str | None = Field(default=None, max_length=200)
    director: str | None = Field(default=None, max_length=200)
    ceo: str | None = Field(default=None, max_length=200)
    board_members: list[BoardMember] = Field(default_factory=list, max_length=500)
    people: list[ProfilePerson] = Field(default_factory=list, max_length=500)
    website: str | None = None
    notes: str | None = Field(default=None, max_length=10000)
    source_urls: list[str] = Field(default_factory=list, max_length=100)
    effective_date: date | None = None
    confidence: str = Field(pattern=r"^(low|medium|high)$")
    provenance: str = Field(min_length=1, max_length=500)
    submitter: str = Field(min_length=1, max_length=200)

    @field_validator("kbo_number")
    @classmethod
    def valid_kbo(cls, value: str) -> str:
        digits = re.sub(r"[ .-]", "", value.removeprefix("BE").strip(), flags=re.IGNORECASE)
        if not re.fullmatch(r"\d{10}", digits):
            raise ValueError("kbo_number must contain 10 digits")
        return digits

    @field_validator("website")
    @classmethod
    def valid_website(cls, value: str | None) -> str | None:
        return _valid_url(value) if value is not None else None

    @field_validator("source_urls")
    @classmethod
    def valid_sources(cls, values: list[str]) -> list[str]:
        return [_valid_url(value) for value in values]

    @model_validator(mode="after")
    def unique_people(self):
        ids = [person.person_id for person in self.people]
        if len(set(ids)) != len(ids):
            raise ValueError("person_id must be unique within an entity profile")
        return self



class ProfileRecord(ProfileInput):
    version: int
    submitted_at: datetime


class ProfileInspection(BaseModel):
    current: ProfileRecord | None
    history: list[ProfileRecord]


## @brief Describe one person's functions in the current profile of one entity.
## @details Keep the entity name and profile version beside each manual claim.
class PersonRoleAssignment(BaseModel):
    kbo_number: str
    entity_name: str
    person_name: str
    functions: list[str]
    profile_version: int


## @brief Group current entity assignments under the explicit person reference.
## @details An empty list means no current entity profile uses that reference.
class PersonRolesInspection(BaseModel):
    person_id: str
    assignments: list[PersonRoleAssignment]


def _valid_url(value: str) -> str:
    """Reject unsafe or ambiguous URLs before retaining user supplied evidence."""
    parsed = urlparse(value)
    if (len(value) > 2048 or parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or any(ord(char) < 33 for char in value)):
        raise ValueError("URL must be a valid HTTP(S) URL without credentials")
    return value


class ProfileStore:
    """Keep the latest submission and every prior version in one SQLite transaction."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.getenv("BELASTING_PROFILE_DB", "beneficiary_profiles.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            # Keep schema creation and history backfill atomic if an old payload is unreadable.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS profile_history (
                id INTEGER PRIMARY KEY, kbo_number TEXT NOT NULL, submitted_at TEXT NOT NULL,
                payload TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS profile_history_kbo ON profile_history(kbo_number, id)")
            has_roles = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='current_person_roles'").fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS current_person_roles (
                person_id TEXT NOT NULL, kbo_number TEXT NOT NULL, entity_name TEXT NOT NULL,
                person_name TEXT NOT NULL, functions TEXT NOT NULL, profile_version INTEGER NOT NULL,
                PRIMARY KEY (person_id, kbo_number))""")
            db.execute("CREATE INDEX IF NOT EXISTS current_person_roles_kbo ON current_person_roles(kbo_number)")
            if not has_roles:
                self._backfill_roles(db)

    ## @brief Build the current index from existing versioned profiles during migration.
    ## @details Legacy payloads without people produce no assignments.
    def _backfill_roles(self, db: sqlite3.Connection) -> None:
        rows = db.execute("""SELECT p.id, p.payload FROM profile_history AS p
            JOIN (SELECT kbo_number, MAX(id) AS latest_id FROM profile_history
                  GROUP BY kbo_number) AS latest ON p.id = latest.latest_id""").fetchall()
        for row in rows:
            self._insert_roles(db, json.loads(row["payload"]), row["id"])

    ## @brief Keep the query index aligned with one submitted profile version.
    def _insert_roles(self, db: sqlite3.Connection, payload: dict, version: int) -> None:
        db.executemany("""INSERT INTO current_person_roles
            (person_id, kbo_number, entity_name, person_name, functions, profile_version)
            VALUES (?, ?, ?, ?, ?, ?)""", [
                (person["person_id"], payload["kbo_number"], payload["name"],
                 person["name"], json.dumps(person["functions"]), version)
                for person in payload.get("people", [])
            ])

    @contextmanager
    def _connect(self):
        """Close connections promptly so writes do not retain file handles."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, profile: ProfileInput) -> dict:
        """Append a version so corrections remain attributable and auditable."""
        payload = profile.model_dump(mode="json")
        submitted_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO profile_history(kbo_number,submitted_at,payload) VALUES (?,?,?)",
                (profile.kbo_number, submitted_at, json.dumps(payload)),
            )
            db.execute("DELETE FROM current_person_roles WHERE kbo_number=?", (profile.kbo_number,))
            self._insert_roles(db, payload, cursor.lastrowid)
            return payload | {"version": cursor.lastrowid, "submitted_at": submitted_at}

    def inspect(self, kbo_number: str) -> dict:
        """Return current data with bounded history for manual review."""
        kbo = ProfileInput.valid_kbo(kbo_number)
        with self._connect() as db:
            rows = db.execute("SELECT id,submitted_at,payload FROM profile_history WHERE kbo_number=? ORDER BY id DESC LIMIT 101", (kbo,)).fetchall()
        history = [json.loads(row["payload"]) | {"version": row["id"], "submitted_at": row["submitted_at"]} for row in rows]
        return {"current": history[0] if history else None, "history": history[1:101]}

    ## @brief Read cross-entity assignments from current profile versions.
    ## @details Historical corrections stay in profile_history but do not appear as current roles.
    def inspect_person_roles(self, person_id: str) -> dict:
        """Use the current index so lookup cost follows this person's assignments."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}", person_id):
            raise ValueError("person_id has an invalid format")
        with self._connect() as db:
            rows = db.execute("""SELECT kbo_number, entity_name, person_name, functions, profile_version
                FROM current_person_roles WHERE person_id=? ORDER BY kbo_number""", (person_id,)).fetchall()
        assignments = [{"kbo_number": row["kbo_number"], "entity_name": row["entity_name"],
                        "person_name": row["person_name"], "functions": json.loads(row["functions"]),
                        "profile_version": row["profile_version"]} for row in rows]
        return {"person_id": person_id, "assignments": assignments}
