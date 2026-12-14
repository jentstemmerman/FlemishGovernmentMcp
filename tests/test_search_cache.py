import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import search_cache


class SearchCacheTests(unittest.TestCase):
    def test_reuses_full_response_and_refreshes_when_requested(self):
        data = {'results': [{'url': 'https://example.org', 'title': 'Example'}],
                'unresponsive_engines': [['google', 'rate limited']]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cache.sqlite3'
            with patch.object(search_cache.urllib.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(json.dumps(data).encode())) as fetch:
                first, cached1 = search_cache.search('query', 'http://search', path)
                second, cached2 = search_cache.search('query', 'http://search', path)
                search_cache.search('query', 'http://search', path, max_age_minutes=0)
            self.assertFalse(cached1)
            self.assertTrue(cached2)
            self.assertEqual(first, second)
            self.assertEqual(fetch.call_count, 2)

    def test_empty_results_are_not_cached(self):
        responses = [{'results': []}, {'results': [{'url': 'https://example.org'}]}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cache.sqlite3'
            with patch.object(search_cache.urllib.request, 'urlopen', side_effect=[io.BytesIO(json.dumps(x).encode()) for x in responses]) as fetch:
                first, _ = search_cache.search('query', 'http://search', path)
                second, cached = search_cache.search('query', 'http://search', path)
            self.assertEqual(first['results'], [])
            self.assertFalse(cached)
            self.assertEqual(len(second['results']), 1)
            self.assertEqual(fetch.call_count, 2)


if __name__ == '__main__':
    unittest.main()
