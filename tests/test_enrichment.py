"""Exercise persistent enrichment without external HTTP calls."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from belasting_mcp.enrichment import EnrichmentConfig, EnrichmentScheduler, EnrichmentStore, discover
from belasting_mcp import server


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.store = EnrichmentStore(self.path / "enrichment.db")
        source = self.path / "register.csv"
        with source.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["KBO-nr", "Naam subsidieontvanger", "Gemeente"], delimiter=";")
            writer.writeheader()
            writer.writerows([
                {"KBO-nr": "BE 0834.249.686", "Naam subsidieontvanger": "One", "Gemeente": "Gent"},
                {"KBO-nr": "0834249686", "Naam subsidieontvanger": "Another award", "Gemeente": "Gent"},
            ])
        self.store.seed(source)

    def test_deduplicates_jobs_and_persists_sources(self):
        self.assertEqual(self.store.status()["beneficiaries"], 1)
        self.assertEqual(self.store.enqueue_due(30, 10), 1)
        self.assertEqual(self.store.enqueue_due(30, 10), 0)
        self.assertEqual(self.store.status()["jobs"], {"pending": 1})
        job = self.store.claim()
        self.store.finish(job, "completed", "https://example.org", ["https://example.org/about"])
        fresh = EnrichmentStore(self.path / "enrichment.db")
        result = fresh.inspect("BE 0834.249.686")
        self.assertEqual(result["website_url"], "https://example.org")
        self.assertEqual(result["sources"][0]["url"], "https://example.org/about")
        self.assertEqual(result["history"][0]["status"], "completed")
        self.assertEqual(fresh.status()["jobs"], {"completed": 1})
        self.assertEqual(fresh.enqueue_due(30, 10), 0)

    def test_google_query_and_results(self):
        job = {"kbo": "0834249686", "name": "Café & Co", "municipality": "Gent"}
        with patch.dict("os.environ", {"BELASTING_GOOGLE_API_KEY": "secret key", "BELASTING_GOOGLE_CSE_ID": "engine:id", "BELASTING_ENRICHMENT_SOURCE_API_URL": ""}):
            config = EnrichmentConfig()
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self, size):
                assert size == 65537
                return json.dumps({"items": [{"link": "https://example.org", "snippet": "ignored"}, {"link": "https://example.org/about"}]}).encode()
        with patch("belasting_mcp.enrichment.urlopen", return_value=Response()) as open_url:
            website, urls = discover(config, job)
        request = open_url.call_args.args[0]
        self.assertEqual(open_url.call_args.kwargs["timeout"], 10)
        self.assertEqual(urlparse(request.full_url).path, "/customsearch/v1")
        self.assertEqual(parse_qs(urlparse(request.full_url).query), {"key": ["secret key"], "cx": ["engine:id"], "q": ["Café & Co Gent 0834249686"]})
        self.assertEqual(website, "https://example.org")
        self.store.enqueue_due(30, 1)
        self.store.finish(self.store.claim(), "completed", website, urls, provider="google_cse")
        self.assertEqual({source["provider"] for source in self.store.inspect(job["kbo"])["sources"]}, {"google_cse"})

    def test_google_response_validation_and_empty_results(self):
        from belasting_mcp.enrichment import _google_results
        self.assertEqual(_google_results({}), (None, []))
        for data in ([], {"items": {}}, {"items": [{}]}, {"items": [{"link": "javascript:alert(1)"}]}, {"items": [{"link": "https:///missing-host"}]}, {"items": [{}] * 101}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                _google_results(data)

    def test_missing_google_configuration(self):
        with patch.dict("os.environ", {"BELASTING_GOOGLE_API_KEY": "key", "BELASTING_GOOGLE_CSE_ID": "", "BELASTING_ENRICHMENT_SOURCE_API_URL": ""}):
            config = EnrichmentConfig()
        with self.assertRaisesRegex(ValueError, "BELASTING_GOOGLE_CSE_ID"):
            discover(config, {"kbo": "1", "name": "One", "municipality": "Gent"})

    def test_interrupted_job_recovers(self):
        self.store.enqueue_due(30, 1)
        self.store.claim()
        self.store.recover()
        self.assertEqual(self.store.status()["jobs"], {"pending": 1})

    def test_scheduler_is_not_started_by_transport(self):
        with patch.object(server.mcp, "run") as run, patch("belasting_mcp.enrichment.EnrichmentScheduler") as scheduler:
            server.main()
        run.assert_called_once_with(transport="stdio")
        scheduler.assert_not_called()

    def test_enrichment_schemas_are_local_only(self):
        tools = {tool.name: tool for tool in server.mcp._tool_manager.list_tools()}
        self.assertNotIn("inspect_beneficiary_enrichment", tools)
        self.assertNotIn("get_enrichment_status", tools)
        self.assertIn("beneficiary", server.BeneficiaryEnrichmentResponse.model_json_schema()["properties"])
        self.assertIn("jobs", server.EnrichmentStatusResponse.model_json_schema()["properties"])
