#!/usr/bin/env python3
"""Search SearXNG and store full successful responses for reuse."""
import argparse
import json
import math
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE = ROOT / '.research-state' / 'search_cache.sqlite3'


class SearchUnavailable(RuntimeError):
    """The search service could not provide reliable results."""


def search(query, base_url, cache_path=DEFAULT_CACHE, max_age_minutes=10080):
    """Return (full response, cache hit); never cache empty or failed searches."""
    if not query.strip():
        raise ValueError('Search query must not be empty')
    if not math.isfinite(max_age_minutes) or max_age_minutes < 0:
        raise ValueError('Cache age must be a nonnegative finite number')
    base_url = base_url.rstrip('/')
    cache_path = Path(cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(cache_path, timeout=30) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS searches (
            endpoint TEXT NOT NULL, query TEXT NOT NULL, fetched_at REAL NOT NULL,
            response TEXT NOT NULL, PRIMARY KEY (endpoint, query))''')
        row = db.execute('SELECT fetched_at, response FROM searches WHERE endpoint=? AND query=?',
                         (base_url, query)).fetchone()
        if row and max_age_minutes > 0 and 0 <= time.time() - row[0] < max_age_minutes * 60:
            data = json.loads(row[1])
            if isinstance(data, dict) and isinstance(data.get('results'), list) and data['results']:
                return data, True
        params = urllib.parse.urlencode({'q': query, 'format': 'json'})
        request = urllib.request.Request(base_url + '/search?' + params,
            headers={'Accept': 'application/json', 'User-Agent': 'BelastingMcp research/1.0'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.load(response)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SearchUnavailable(f'SearXNG request failed: {exc}') from exc
        if not isinstance(data, dict) or not isinstance(data.get('results'), list):
            raise SearchUnavailable('SearXNG did not return a JSON results list; enable JSON search output')
        usable = [item for item in data['results'] if isinstance(item, dict) and isinstance(item.get('url'), str) and urllib.parse.urlparse(item['url']).scheme in ('http', 'https') and urllib.parse.urlparse(item['url']).hostname]
        if not usable:
            if data.get('unresponsive_engines'):
                raise SearchUnavailable('SearXNG returned no results and reported unavailable engines: ' + str(data['unresponsive_engines'])[:500])
            return data, False
        db.execute('''INSERT INTO searches(endpoint,query,fetched_at,response) VALUES(?,?,?,?)
                      ON CONFLICT(endpoint,query) DO UPDATE SET fetched_at=excluded.fetched_at,response=excluded.response''',
                   (base_url, query, time.time(), json.dumps(data, ensure_ascii=False)))
        return data, False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('query')
    parser.add_argument('--searxng-url', default=os.getenv('SEARXNG_URL', 'http://localhost:8888'))
    parser.add_argument('--cache', type=Path, default=DEFAULT_CACHE)
    parser.add_argument('--max-age-minutes', type=float, default=10080)
    args = parser.parse_args()
    try:
        data, hit = search(args.query, args.searxng_url, args.cache, args.max_age_minutes)
        print(json.dumps({'cached': hit, 'response': data}, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error, SearchUnavailable) as exc:
        print(f'Search error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
