"""Refresh DB-IP Country Lite over HTTPS and replace the active file atomically."""

from datetime import datetime, timezone
from pathlib import Path
from time import sleep, time
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
import gzip
from io import BytesIO
import os
import sys
import tempfile

import maxminddb
from policy import CONNECTOR_PATH, CONNECTOR_MAX_BYTES, connector_ranges


TARGET = Path("/geoip/dbip-country-lite.mmdb")
MAX_COMPRESSED = 32 * 1024 * 1024
MAX_UNCOMPRESSED = 64 * 1024 * 1024


def release_months():
    """Try the current month and previous month while a release is appearing."""
    now = datetime.now(timezone.utc)
    previous_year = now.year if now.month > 1 else now.year - 1
    previous_month = now.month - 1 if now.month > 1 else 12
    return ((now.year, now.month), (previous_year, previous_month))


def download_release(year, month):
    """Use the provider's monthly HTTPS artifact without storing credentials."""
    url = f"https://download.db-ip.com/free/dbip-country-lite-{year}-{month:02d}.mmdb.gz"
    request = Request(url, headers={"User-Agent": "SubsidieMCP-GeoIP-Updater/1.0 (+https://subsidiemcp.duckdns.org)"})
    with urlopen(request, timeout=30) as response:
        compressed = response.read(MAX_COMPRESSED + 1)
    if len(compressed) > MAX_COMPRESSED:
        raise ValueError("Compressed country database exceeds size budget")
    with gzip.GzipFile(fileobj=BytesIO(compressed)) as archive:
        return archive.read(MAX_UNCOMPRESSED + 1)


def validate_database(path):
    """Check schema and freshness before allowing a new database into service."""
    with maxminddb.open_database(str(path)) as reader:
        metadata = reader.metadata()
        if metadata.ip_version != 6 or metadata.node_count < 100_000:
            raise ValueError("Unexpected country database structure")
        if time() - metadata.build_epoch > 45 * 86400:
            raise ValueError("Country database is stale")
        record = reader.get("8.8.8.8")
        country = (record or {}).get("country", {}).get("iso_code")
        if not isinstance(country, str) or len(country) != 2:
            raise ValueError("Country database has no country code")


## @brief Replace the active database only after validating a complete download.
def update_once(target=TARGET):
    """Keep the old valid database if download or validation fails."""
    target.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    for year, month in release_months():
        temporary = None
        try:
            payload = download_release(year, month)
            if len(payload) > MAX_UNCOMPRESSED:
                raise ValueError("Country database exceeds size budget")
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".geoip-", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
            validate_database(temporary)
            os.chmod(temporary, 0o644)
            os.replace(temporary, target)
            print(f"Country database updated from {year}-{month:02d}", flush=True)
            return
        except Exception as error:
            status = getattr(error, "code", None)
            reason = f"HTTP {status}" if status is not None else type(error).__name__
            errors.append(f"{year}-{month:02d}: {reason}")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    raise RuntimeError("Country database update failed (" + ", ".join(errors) + ")")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def update_connectors(target=CONNECTOR_PATH):
    """Use only the official HTTPS origin and preserve the previous feed on failure."""
    url = "https://openai.com/chatgpt-connectors.json"
    request = Request(url, headers={"User-Agent": "SubsidieMCP/1.0", "Accept": "application/json"})
    with build_opener(NoRedirect).open(request, timeout=30) as response:
        payload = response.read(CONNECTOR_MAX_BYTES + 1)
    networks = connector_ranges(payload)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(payload)
            handle.flush()
            temporary.chmod(0o644)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"ChatGPT connector list updated ({len(networks)} prefixes)", flush=True)


if __name__ == "__main__":
    looping = "--loop" in sys.argv
    while True:
        try:
            update_connectors()
        except Exception as error:
            print(f"ChatGPT feed refresh failed: {error}", file=sys.stderr, flush=True)
            if not looping:
                raise
        try:
            update_once()
        except Exception as error:
            print(str(error), file=sys.stderr, flush=True)
            if not looping:
                raise
        if not looping:
            break
        sleep(24 * 60 * 60)
