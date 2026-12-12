"""Persistent, bounded beneficiary source discovery without claim interpretation."""

import csv
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode, urlparse

from .subsidy_register import _normalize_kbo


def _now():
    return datetime.now(timezone.utc).isoformat()


def _positive_env(name, default):
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


## @brief Keep source discovery opt-in and workload finite.
## @details Settings are read at startup so a daemon cannot silently change its rate.
class EnrichmentConfig:
    def __init__(self):
        self.path = Path(os.getenv("BELASTING_ENRICHMENT_DB", "beneficiary_enrichment.sqlite3"))
        self.interval = _positive_env("BELASTING_ENRICHMENT_INTERVAL_SECONDS", 3600)
        self.batch = _positive_env("BELASTING_ENRICHMENT_BATCH_SIZE", 10)
        self.batch = min(self.batch, 100)
        self.delay = _positive_env("BELASTING_ENRICHMENT_REQUEST_DELAY_SECONDS", 2)
        self.refresh_days = _positive_env("BELASTING_ENRICHMENT_REFRESH_DAYS", 30)
        self.endpoint = os.getenv("BELASTING_ENRICHMENT_SOURCE_API_URL", "").strip()
        self.google_key = os.getenv("BELASTING_GOOGLE_API_KEY", "").strip()
        self.google_cx = os.getenv("BELASTING_GOOGLE_CSE_ID", "").strip()
        if self.endpoint and urlparse(self.endpoint).scheme != "https":
            raise ValueError("BELASTING_ENRICHMENT_SOURCE_API_URL must use HTTPS")


## @brief Persist one identity per KBO across repeated register awards.
## @details Job and refresh rows preserve discovery failures and source provenance.
class EnrichmentStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS beneficiaries (
                    kbo TEXT PRIMARY KEY, name TEXT NOT NULL, municipality TEXT NOT NULL,
                    website_url TEXT, last_refreshed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY, kbo TEXT NOT NULL REFERENCES beneficiaries(kbo),
                    status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT,
                    finished_at TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);
                CREATE TABLE IF NOT EXISTS sources (
                    kbo TEXT NOT NULL REFERENCES beneficiaries(kbo), url TEXT NOT NULL,
                    discovered_at TEXT NOT NULL, provider TEXT NOT NULL DEFAULT 'source_api',
                    PRIMARY KEY(kbo, url)
                );
                CREATE TABLE IF NOT EXISTS refresh_history (
                    id INTEGER PRIMARY KEY, kbo TEXT NOT NULL REFERENCES beneficiaries(kbo),
                    job_id INTEGER NOT NULL REFERENCES jobs(id), status TEXT NOT NULL,
                    refreshed_at TEXT NOT NULL, error TEXT
                );
            """)
            if "provider" not in {row[1] for row in db.execute("PRAGMA table_info(sources)")}:
                db.execute("ALTER TABLE sources ADD COLUMN provider TEXT NOT NULL DEFAULT 'source_api'")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover(self):
        """Return interrupted jobs to the queue after an unclean shutdown."""
        with self._connect() as db:
            db.execute("UPDATE jobs SET status='pending',started_at=NULL WHERE status='running'")

    def seed(self, source=None):
        """Stream the register to avoid holding its award rows in the daemon."""
        source = source or files("belasting_mcp").joinpath("data", "subsidieregister_2025_V01_CSV.csv")
        with self._connect() as db, source.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle, delimiter=";"):
                kbo = _normalize_kbo(row["KBO-nr"])
                if len(kbo) != 10:
                    continue
                db.execute("INSERT OR IGNORE INTO beneficiaries(kbo, name, municipality) VALUES (?, ?, ?)",
                           (kbo, row["Naam subsidieontvanger"].strip(), row["Gemeente"].strip()))

    def enqueue_due(self, refresh_days, limit):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=refresh_days)).isoformat()
        with self._connect() as db:
            rows = db.execute("""SELECT b.kbo FROM beneficiaries b WHERE
                (b.last_refreshed_at IS NULL OR b.last_refreshed_at < ?)
                AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kbo=b.kbo AND j.status IN ('pending','running'))
                ORDER BY b.last_refreshed_at, b.kbo LIMIT ?""", (cutoff, limit)).fetchall()
            db.executemany("INSERT INTO jobs(kbo,status,created_at) VALUES (?,'pending',?)",
                           [(row["kbo"], _now()) for row in rows])
            return len(rows)

    def claim(self):
        with self._connect() as db:
            row = db.execute("SELECT id,kbo FROM jobs WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (_now(), row["id"]))
            identity = db.execute("SELECT name,municipality FROM beneficiaries WHERE kbo=?", (row["kbo"],)).fetchone()
            return dict(row) | dict(identity)

    def finish(self, job, status, website=None, urls=(), error=None, provider="source_api"):
        now = _now()
        with self._connect() as db:
            db.execute("UPDATE jobs SET status=?,finished_at=?,error=? WHERE id=?", (status, now, error, job["id"]))
            db.execute("UPDATE beneficiaries SET website_url=COALESCE(?,website_url),last_refreshed_at=? WHERE kbo=?",
                       (website, now, job["kbo"]))
            db.executemany("INSERT OR IGNORE INTO sources(kbo,url,discovered_at,provider) VALUES (?,?,?,?)",
                           [(job["kbo"], url, now, provider) for url in urls])
            db.execute("INSERT INTO refresh_history(kbo,job_id,status,refreshed_at,error) VALUES (?,?,?,?,?)",
                       (job["kbo"], job["id"], status, now, error))

    def inspect(self, kbo):
        kbo = _normalize_kbo(kbo)
        if len(kbo) != 10:
            raise ValueError("kbo_number must contain 10 digits")
        with self._connect() as db:
            row = db.execute("SELECT * FROM beneficiaries WHERE kbo=?", (kbo,)).fetchone()
            if row is None:
                return None
            return dict(row) | {
                "sources": [dict(r) for r in db.execute("SELECT url,discovered_at,provider FROM sources WHERE kbo=? ORDER BY url LIMIT 100", (kbo,))],
                "jobs": [dict(r) for r in db.execute("SELECT * FROM jobs WHERE kbo=? ORDER BY id DESC LIMIT 20", (kbo,))],
                "history": [dict(r) for r in db.execute("SELECT * FROM refresh_history WHERE kbo=? ORDER BY id DESC LIMIT 20", (kbo,))],
            }

    def status(self):
        with self._connect() as db:
            return {"beneficiaries": db.execute("SELECT COUNT(*) FROM beneficiaries").fetchone()[0],
                    "jobs": {row[0]: row[1] for row in db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status")}}


def _url(value):
    parsed = urlparse(value) if isinstance(value, str) else None
    if (not parsed or len(value) > 2048 or parsed.scheme not in ("http", "https")
            or not parsed.hostname or parsed.username or parsed.password
            or any(ord(char) < 32 for char in value)):
        raise ValueError("Discovery returned an invalid URL")
    return value


def _read_json(request):
    """Bound remote responses so one search cannot consume unbounded memory."""
    with urlopen(request, timeout=10) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("Discovery response is too large")
    return json.loads(raw)


def _google_query(job):
    """Use register identity fields to narrow search without interpreting results."""
    return f'{job["name"]} {job["municipality"]} {job["kbo"]}'


def _google_results(data):
    """Keep only bounded result links; search snippets are untrusted claims."""
    if not isinstance(data, dict):
        raise ValueError("Google response must be an object")
    items = data.get("items", [])
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("Google response requires bounded items")
    urls = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Google result must be an object")
        urls.append(_url(item.get("link")))
    return (urls[0] if urls else None, urls)


## @brief Store source links only, leaving interpretation for a later phase.
## @details The optional source API retains precedence for existing deployments.
def discover(config, job):
    if config.endpoint:
        payload = json.dumps({key: job[key] for key in ("kbo", "name", "municipality")}).encode()
        request = Request(config.endpoint, data=payload, headers={"Content-Type": "application/json"})
        data = _read_json(request)
        if not isinstance(data, dict) or not isinstance(data.get("source_urls"), list) or len(data["source_urls"]) > 100:
            raise ValueError("Source API response requires bounded source_urls")
        website = data.get("website_url")
        return (_url(website) if website is not None else None, [_url(url) for url in data["source_urls"]])
    if not config.google_key or not config.google_cx:
        raise ValueError("Google discovery requires BELASTING_GOOGLE_API_KEY and BELASTING_GOOGLE_CSE_ID")
    query = urlencode({"key": config.google_key, "cx": config.google_cx, "q": _google_query(job)})
    request = Request(f"https://www.googleapis.com/customsearch/v1?{query}")
    return _google_results(_read_json(request))


## @brief Stop the worker promptly when the MCP transport exits.
## @details A daemon thread and bounded join prevent shutdown from hanging on HTTP.
class EnrichmentScheduler:
    def __init__(self, config=None):
        self.config = config or EnrichmentConfig()
        self.store = EnrichmentStore(self.config.path)
        self.stop_event = threading.Event()
        self.thread = None

    def start(self):
        self.store.recover()
        self.store.seed()
        if not self.config.endpoint and not (self.config.google_key and self.config.google_cx):
            return
        self.thread = threading.Thread(target=self._run, name="enrichment-scheduler", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=1)

    def _run(self):
        while not self.stop_event.is_set():
            self.store.enqueue_due(self.config.refresh_days, self.config.batch)
            for _ in range(self.config.batch):
                if self.stop_event.is_set():
                    return
                job = self.store.claim()
                if job is None:
                    break
                try:
                    website, urls = discover(self.config, job)
                    self.store.finish(job, "completed", website, urls,
                                      provider="source_api" if self.config.endpoint else "google_cse")
                except Exception as error:
                    self.store.finish(job, "failed", error=str(error)[:500])
                if self.stop_event.wait(self.config.delay):
                    return
            self.stop_event.wait(self.config.interval)
