import asyncio
import io
import json
import sys
import unittest
import urllib.error
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import research_chunks as runner
from analyze_url import render_panel, split_page


class ResearchChunksTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_deduplicates_and_limits_urls(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        urls = [f'https://example.org/{i}' for i in range(6)]
        with patch.object(runner.asyncio, 'to_thread', return_value=[{'url': u} for u in urls]), patch.object(runner, 'agent', return_value={'websites': [urls[0], *urls]}):
            self.assertEqual(await runner.discover(entity, asyncio.Semaphore(2), 1), urls)

    async def test_discovery_includes_leadership_search_results(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        with patch.object(runner.asyncio, 'to_thread', side_effect=[[{'url': 'https://general.org'}], [{'url': 'https://board.org'}]]), \
             patch.object(runner, 'agent', return_value={'websites': ['https://general.org']}):
            urls = await runner.discover(entity, asyncio.Semaphore(2), 1)
        self.assertIn('https://board.org', urls)

    async def test_discovery_discards_invented_urls(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        with patch.object(runner.asyncio, 'to_thread', return_value=[{'url': 'https://real.org'}]), \
             patch.object(runner, 'agent', return_value={'websites': ['https://invented.org']}):
            self.assertEqual(await runner.discover(entity, asyncio.Semaphore(2), 1), ['https://real.org'])

    async def test_research_requires_citation_of_assigned_page(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        with patch.dict('os.environ', {'RESEARCH_OLLAMA_HOST': 'http://localhost:11434', 'RESEARCH_OLLAMA_MODEL': 'test'}), patch.object(runner, 'analyze_url', return_value=json.dumps({'matched': True, 'profile': {'source_urls': []}})):
            with self.assertRaises(ValueError):
                await runner.research(entity, 'https://example.org', asyncio.Semaphore(2), 1)

    async def test_blocked_page_is_skipped(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        error = urllib.error.HTTPError('https://example.org', 403, 'Forbidden', {}, None)
        with patch.dict('os.environ', {'RESEARCH_OLLAMA_HOST': 'http://localhost:11434', 'RESEARCH_OLLAMA_MODEL': 'test'}), patch.object(runner, 'analyze_url', side_effect=error):
            result = await runner.research(entity, 'https://example.org', asyncio.Semaphore(2), 1)
        self.assertFalse(result['matched'])
        self.assertEqual(result['reason'], 'HTTP 403')

    async def test_comparison_runs_both_modes_on_same_page(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        url = 'https://example.org'
        left = {'matched': True, 'profile': {'source_urls': [url], 'head': 'Alice'}}
        right = {'matched': True, 'profile': {'source_urls': [url], 'head': 'Bob'}}
        with patch.dict('os.environ', {'RESEARCH_OLLAMA_HOST': 'http://localhost:11434', 'RESEARCH_OLLAMA_MODEL': 'test', 'RESEARCH_COMPARE_THINKING': '1'}), \
             patch.object(runner.asyncio, 'to_thread', return_value='same page'), \
             patch.object(runner, 'analyze_url', side_effect=[json.dumps(left), json.dumps(right)]) as mock:
            result = await runner.research(entity, url, asyncio.Semaphore(2), 1)
        self.assertEqual(mock.call_args_list[0].kwargs['think'], True)
        self.assertEqual(mock.call_args_list[1].kwargs['think'], False)
        self.assertEqual(mock.call_args_list[0].kwargs['page_text'], 'same page')
        self.assertEqual(result['comparison']['differences']['head']['non_thinking'], 'Bob')
        self.assertEqual(result['profile']['head'], 'Alice')

    def test_search_uses_searxng_json_results(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        payload = {'results': [{'url': 'https://example.org', 'title': 'Example', 'content': 'A result'}]}
        class Response(io.BytesIO):
            pass
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'RESEARCH_SEARXNG_URL': 'http://searx.local:8080', 'RESEARCH_SEARCH_CACHE': str(Path(tmp) / 'cache.sqlite3')}), \
             patch.object(runner.urllib.request, 'urlopen', return_value=Response(json.dumps(payload).encode())) as opened:
            self.assertEqual(runner.search_web(entity)[0]['description'], 'A result')
            url = opened.call_args.args[0].full_url
            self.assertTrue(url.startswith('http://searx.local:8080/search?'))
            self.assertIn('format=json', url)
            self.assertIn('0123456789', url)

    def test_empty_search_with_unresponsive_engines_stops_run(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        payload = {'results': [], 'unresponsive_engines': [['engine', 'too many requests']]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'RESEARCH_SEARCH_CACHE': str(Path(tmp) / 'cache.sqlite3')}), patch.object(runner.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(payload).encode())):
            with self.assertRaises(runner.SearchUnavailable):
                runner.search_web(entity)

    async def test_empty_discovery_does_not_call_model(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        with patch.object(runner.asyncio, 'to_thread', return_value=[]), patch.object(runner, 'agent') as model:
            with self.assertRaises(runner.SearchUnavailable):
                await runner.discover(entity, asyncio.Semaphore(2), 1)
            model.assert_not_called()

    def test_output_panel_contains_full_response_and_escapes_control_characters(self):
        panel = render_panel('https://example.org', '1/1', 'Hello\nWorld\x1b[2J', width=60)
        self.assertIn('Hello', panel)
        self.assertIn('World\\x1b[2J', panel)
        self.assertNotIn('\x1b', panel)
        self.assertTrue(panel.startswith('+'))

    def test_page_splitting_respects_budget_and_preserves_unicode(self):
        page = ('Aé\n' * 10000)
        small = split_page(page, 'prompt', 'https://example.org', 4096)
        large = split_page(page, 'prompt', 'https://example.org', 32768)
        self.assertEqual(''.join(small), page)
        self.assertEqual(''.join(large), page)
        self.assertGreater(len(small), len(large))
        with self.assertRaises(ValueError):
            split_page('content', 'x' * 4096, 'https://example.org', 4096)

    def test_reconciliation_preserves_records_and_rejects_unsupported_merges(self):
        entries = [
            {'source': 'https://a.org', 'person': {'name': 'Alice', 'person_id': 'a', 'functions': ['Mayor']}},
            {'source': 'https://b.org', 'person': {'name': 'Alice', 'person_id': 'b', 'functions': ['Mayor', 'Chair']}},
            {'source': 'https://c.org', 'person': {'name': 'Bob', 'person_id': 'c', 'functions': ['Mayor']}},
        ]
        people, warnings = runner.reconcile_groups(entries, [[0, 1], [2]])
        self.assertEqual(len(people), 2)
        self.assertEqual(people[0]['functions'], ['Mayor', 'Chair'])
        self.assertTrue(any('Conflicting mayor' in warning for warning in warnings))
        people, warnings = runner.reconcile_groups(entries, [[0, 2], [1]])
        self.assertEqual(len(people), 3)
        self.assertTrue(any('Unresolved' in warning for warning in warnings))
        with self.assertRaises(ValueError):
            runner.reconcile_groups(entries, [[0, 1]])

    async def test_reconciliation_covers_board_people_and_scalar_conflicts(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        results = {
            'https://a.org': {'matched': True, 'profile': {'head': 'Alice', 'director': ['Alice'], 'people': [{'name': 'Alice', 'person_id': 'a', 'functions': ['Director']}], 'source_urls': ['https://a.org']}},
            'https://b.org': {'matched': True, 'profile': {'head': 'Bob', 'board_members': [{'name': 'Alice', 'role': 'Director'}], 'source_urls': ['https://b.org']}},
        }
        base = runner.combine(entity, list(results.values()))
        selection = {'head': 0, 'owner': None, 'director': None, 'ceo': None, 'website': None}
        with patch.object(runner, 'agent', return_value={'groups': [[0, 1, 2]], 'selected': selection, 'warnings': []}) as call:
            profile, audit = await runner.reconcile_profile(entity, results, base, 'my-model', asyncio.Semaphore(2), 5, 32768)
        self.assertEqual(call.call_args.kwargs['model'], 'my-model')
        self.assertIsNone(profile['head'])
        self.assertIn('Conflicting head', profile['notes'])
        self.assertEqual(len(profile['people']), 1)
        self.assertEqual(profile['board_members'], [{'name': 'Alice', 'role': 'Director'}])
        self.assertEqual(len(audit['person_sources']), 3)

    async def test_reconciliation_rejects_invented_scalar_choice(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        results = {'https://a.org': {'matched': True, 'profile': {'head': 'Alice', 'source_urls': ['https://a.org']}}}
        with patch.object(runner, 'agent', return_value={'groups': [], 'selected': {'head': 5}, 'warnings': []}):
            with self.assertRaises(ValueError):
                await runner.reconcile_profile(entity, results, runner.combine(entity, list(results.values())), 'model', asyncio.Semaphore(2), 5, 32768)

    def test_early_stop_needs_official_complete_council_and_consistent_mayor(self):
        entity = {'name': 'GEMEENTE SCHOTEN', 'municipality': 'SCHOTEN'}
        url = 'https://www.schoten.be/gemeenteraad'
        members = [{'name': f'Person {i}', 'role': 'gemeenteraadslid'} for i in range(5)]
        members[0]['role'] = 'burgemeester'
        result = {'matched': True, 'profile': {'board_members': members, 'council_complete': True, 'source_urls': [url]}}
        self.assertTrue(runner.municipal_research_complete(entity, {url: result}))
        self.assertFalse(runner.municipal_research_complete(entity, {'https://other.be': result}))
        result['profile']['council_complete'] = False
        self.assertFalse(runner.municipal_research_complete(entity, {url: result}))
        result['profile']['council_complete'] = True
        members[1]['role'] = 'burgemeester'
        self.assertFalse(runner.municipal_research_complete(entity, {url: result}))

    def test_refresh_uses_profile_save_timestamp(self):
        now = datetime(2026, 12, 13, 12, 30, tzinfo=timezone.utc)
        profile = {'submitted_at': '2026-12-13T12:00:00+00:00'}
        self.assertTrue(runner.needs_refresh(profile, 30, now))
        self.assertFalse(runner.needs_refresh(profile, 31, now))
        self.assertFalse(runner.needs_refresh(profile, None, now))
        self.assertFalse(runner.needs_refresh(None, 0, now))
        with self.assertRaises(ValueError):
            runner.needs_refresh({'submitted_at': '2026-12-13T12:00:00'}, 30, now)

    def test_director_lists_are_preserved_and_placeholders_omitted(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        results = [{'matched': True, 'profile': {'director': ['Anne Troch', 'Private person 11'],
                    'board_members': [{'name': 'Private person 12', 'role': 'Director'}],
                    'source_urls': ['https://example.org']}}]
        profile = runner.combine(entity, results)
        self.assertIsNone(profile['director'])
        self.assertEqual(profile['board_members'], [{'name': 'Anne Troch', 'role': 'Director'}])

    def test_combine_keeps_source_conflicts_and_excludes_unmatched(self):
        entity = {'kbo': '0123456789', 'name': 'Example', 'municipality': 'Gent'}
        results = [
            {'matched': True, 'profile': {'ceo': 'One', 'source_urls': ['https://a.org'], 'confidence': 'high', 'provenance': 'A'}},
            {'matched': True, 'profile': {'ceo': 'Two', 'source_urls': ['https://b.org'], 'confidence': 'low', 'provenance': 'B'}},
            {'matched': False, 'profile': {'ceo': 'Wrong'}},
        ]
        profile = runner.combine(entity, results)
        self.assertEqual(profile['ceo'], 'One')
        self.assertIn('Conflicting ceo: Two', profile['notes'])
        self.assertEqual(profile['confidence'], 'low')
        self.assertEqual(profile['source_urls'], ['https://a.org', 'https://b.org'])
        self.assertIsNone(runner.combine(entity, [results[2]]))


if __name__ == '__main__':
    unittest.main()
