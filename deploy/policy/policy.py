"""Private country and request-rate gate for the public MCP endpoint."""

from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import ip_address, ip_network
from pathlib import Path
from threading import Lock
from time import time
import json
import os
import sys


DB_PATH = Path(os.environ.get("GEOIP_DB", "/geoip/dbip-country-lite.mmdb"))
MAX_AGE_SECONDS = int(os.environ.get("GEOIP_MAX_AGE_DAYS", "45")) * 86400
PER_IP_LIMIT = int(os.environ.get("GEOIP_PER_IP_PER_MINUTE", "60"))
GLOBAL_LIMIT = int(os.environ.get("GEOIP_GLOBAL_PER_MINUTE", "600"))
ALLOWED = frozenset({"BE", "NL"})


CONNECTOR_PATH = Path("/geoip/chatgpt-connectors.json")
CONNECTOR_MAX_BYTES = 512 * 1024


def connector_ranges(payload):
    """Validate the entire OpenAI feed before trusting any prefix."""
    if len(payload) > CONNECTOR_MAX_BYTES:
        raise ValueError("Oversized connector feed")
    entries = json.loads(payload)["prefixes"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 4096:
        raise ValueError("Invalid connector prefix count")
    networks = []
    for entry in entries:
        if not isinstance(entry, dict) or len(entry) != 1:
            raise ValueError("Invalid connector entry")
        key, value = next(iter(entry.items()))
        if not isinstance(value, str) or "/" not in value:
            raise ValueError("Expected a CIDR prefix")
        network = ip_network(value)
        minimum = 16 if network.version == 4 else 32
        if (key != f"ipv{network.version}Prefix" or not network.is_global
                or network.is_multicast or network.prefixlen < minimum):
            raise ValueError("Unexpected connector prefix")
        networks.append(network)
    return tuple(networks)


class ConnectorList:
    """Cache validated ranges until atomic replacement or expiry."""

    def __init__(self, path=CONNECTOR_PATH, now=time):
        self.path = path
        self.now = now
        self.identity = None
        self.networks = ()

    def contains(self, address):
        try:
            stat = self.path.stat()
            if not 0 <= self.now() - stat.st_mtime <= 72 * 3600:
                return False
            identity = (stat.st_ino, stat.st_mtime_ns)
            if identity != self.identity:
                with self.path.open("rb") as source:
                    self.networks = connector_ranges(source.read(CONNECTOR_MAX_BYTES + 1))
                self.identity = identity
            return any(address in network for network in self.networks)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return False


CONNECTORS = ConnectorList()


## @brief Keep the policy current when the updater replaces the MMDB file.
## @details Invalid or stale location data denies public traffic.
class CountryDatabase:
    """Reload an atomically replaced database while rejecting stale data."""

    def __init__(self, path=DB_PATH, now=time):
        self.path = Path(path)
        self.now = now
        self.reader = None
        self.identity = None
        self.lock = Lock()

    def country(self, address):
        """Return a country only when current signed-off location data is present."""
        import maxminddb

        with self.lock:
            stat = self.path.stat()
            identity = (stat.st_ino, stat.st_mtime_ns)
            if identity != self.identity:
                replacement = maxminddb.open_database(str(self.path))
                previous = self.reader
                self.reader = replacement
                self.identity = identity
                if previous is not None:
                    previous.close()
            metadata = self.reader.metadata()
            age = self.now() - metadata.build_epoch
            if age > MAX_AGE_SECONDS or age < -86400:
                raise ValueError("Country database is stale or dated in the future")
            record = self.reader.get(str(address))
        if not isinstance(record, dict):
            return None
        return (record.get("country") or {}).get("iso_code")


## @brief Bound unauthenticated traffic before a request reaches MCP.
## @details A rolling global queue also bounds memory use under many unique IPs.
class RequestQuota:
    """Bound anonymous request bursts before work reaches the MCP service."""

    def __init__(self, per_ip=PER_IP_LIMIT, global_limit=GLOBAL_LIMIT, now=time):
        self.per_ip = per_ip
        self.global_limit = global_limit
        self.now = now
        self.by_ip = Counter()
        self.all_requests = deque()
        self.lock = Lock()

    def allow(self, address):
        """Count only approved requests in a bounded rolling 60-second window."""
        with self.lock:
            cutoff = self.now() - 60
            while self.all_requests and self.all_requests[0][0] <= cutoff:
                _, expired_address = self.all_requests.popleft()
                self.by_ip[expired_address] -= 1
                if self.by_ip[expired_address] == 0:
                    del self.by_ip[expired_address]
            if len(self.all_requests) >= self.global_limit or self.by_ip.get(address, 0) >= self.per_ip:
                return False
            instant = self.now()
            self.all_requests.append((instant, address))
            self.by_ip[address] += 1
            return True


COUNTRIES = CountryDatabase()
QUOTA = RequestQuota()


## @brief Apply explicit BE/NL country rules to the connection peer.
## @details LAN mode exists only for private testing behind the loopback proxy.
def decision(raw_ip, mode, countries=COUNTRIES, quota=QUOTA, *, mcp=False, connectors=CONNECTORS):
    """Use only the Caddy connection peer and the route selected by Caddy."""
    try:
        address = ip_address(raw_ip)
    except ValueError:
        return 403
    if mode == "lan":
        if not (address.is_private or address.is_loopback):
            return 403
    elif mode == "public":
        if not address.is_global:
            return 403
        try:
            country = countries.country(address)
        except Exception as error:
            print(f"Country database unavailable: {type(error).__name__}", file=sys.stderr)
            return 503
        if country not in ALLOWED and not (mcp and connectors.contains(address)):
            return 403
    else:
        return 403
    if not quota.allow(str(address)):
        return 429
    return 204


## @brief Answer Caddy policy subrequests without retaining client content.
class Handler(BaseHTTPRequestHandler):
    """Serve the private Caddy authorization subrequest only."""

    def do_GET(self):
        if self.path not in ("/check", "/check-mcp"):
            self.send_error(404)
            return
        status = decision(self.headers.get("X-Client-IP", ""), self.headers.get("X-Geo-Mode", ""),
                          mcp=self.path == "/check-mcp")
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        """Keep client addresses and request content out of routine logs."""
        return


## @brief Avoid unbounded policy worker creation under connection bursts.
class PolicyServer(HTTPServer):
    """Handle one bounded internal check at a time to cap worker memory."""

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address


if __name__ == "__main__":
    PolicyServer(("0.0.0.0", 8080), Handler).serve_forever()
