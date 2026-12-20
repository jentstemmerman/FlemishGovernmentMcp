"""Focused checks for local subsidy search and optional recipient research."""

import unittest
from unittest.mock import patch

from belasting_mcp import subsidy_register as register


class SubsidySearchTests(unittest.TestCase):
    """Protect exact identity matching and the stable register response."""

    def setUp(self):
        register._rows_cache = None

    def test_exact_kbo_takes_precedence_and_keeps_amounts_distinct(self):
        rows = register._load_rows()
        representative = next(row for row in rows if row["KBO-nr"])
        kbo_number = representative["KBO-nr"]
        result = register.search_register(kbo_number=kbo_number, name="does not match")
        self.assertEqual(result["query"]["match_type"], "exact_kbo")
        self.assertGreater(result["total_matches"], 0)
        row = result["results"][0]
        self.assertEqual(row["kbo_number"], register._normalize_kbo(kbo_number))
        matching_rows = [source for source in rows
                         if register._normalize_kbo(source["KBO-nr"]) == register._normalize_kbo(kbo_number)]
        expected = register._public_record(sorted(matching_rows, key=lambda source: (
            source["Naam subsidieontvanger"].casefold(), int(source["Jaar"]),
            source["Thema"].casefold(), source["Verstrekker"].casefold(),
        ))[0])
        self.assertEqual(row["awarded_amount_eur"], expected["awarded_amount_eur"])
        self.assertEqual(row["paid_amount_eur"], expected["paid_amount_eur"])

    def test_filters_return_ambiguity_and_bounded_result_metadata(self):
        result = register.search_register(name="A", limit=1)
        self.assertTrue(result["ambiguous"])
        self.assertTrue(result["results_truncated"])
        self.assertEqual(len(result["results"]), 1)
        self.assertIn("record_count", result["dataset"])

    def test_search_covers_all_packaged_years_and_preserves_negative_amounts(self):
        rows = register._load_rows()
        self.assertEqual({int(row["Jaar"]) for row in rows}, {2022, 2023, 2024, 2025})
        older = next(row for row in rows if row["Jaar"] == "2022" and row["KBO-nr"])
        result = register.search_register(kbo_number=older["KBO-nr"], limit=100)
        self.assertTrue(any(row["year"] == 2022 for row in result["results"]))
        self.assertEqual(register._parse_amount("-1.234"), -1234)

    def test_requires_a_search_filter_and_valid_limit(self):
        with self.assertRaises(ValueError):
            register.search_register()
        with self.assertRaises(ValueError):
            register.search_register(name="x", limit=101)

    def test_kbo_validation_and_conflicting_identity_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "valid 10-digit"):
            register.search_register(kbo_number="123")
        rows = [
            {"KBO-nr": "0834249686", "Naam subsidieontvanger": "One", "Gemeente": "Ghent"},
            {"KBO-nr": "0834249686", "Naam subsidieontvanger": "Two", "Gemeente": "Ghent"},
        ]
        with patch.object(register, "_load_rows", return_value=rows):
            resolved = register._resolve_research_identity("0834249686", None, None)
            self.assertEqual(resolved["confidence"], "low")

    def test_local_dataset_is_cached_and_loaded_from_package_resources(self):
        with patch.object(register, "files", wraps=register.files) as resources:
            first = register._load_rows()
            second = register._load_rows()
        self.assertIs(first, second)
        resources.assert_called_once_with("belasting_mcp")
        self.assertGreater(len(first), 0)
        self.assertEqual(len(second), len(first))

    def test_only_subsidy_tools_are_public_and_research_schema_is_local(self):
        from belasting_mcp.server import SubsidyResearchResponse, mcp

        tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
        search_schema = tools["search_subsidy_register"].output_schema
        self.assertEqual(set(tools), {"search_subsidy_register", "query_subsidy_register"})
        research_schema = SubsidyResearchResponse.model_json_schema()
        self.assertIn("results", search_schema["properties"])
        self.assertIn("critical_findings", research_schema["properties"])


class SubsidyResearchTests(unittest.TestCase):
    """Ensure external claims require explicit configuration and adequate identity."""

    def setUp(self):
        register._rows_cache = None

    def test_unconfigured_provider_returns_explicit_unavailable_shape(self):
        with patch.dict("os.environ", {}, clear=True):
            result = register.research_recipient(name="Example")
        self.assertEqual(result["retrieval"]["status"], "unavailable")
        self.assertEqual(result["critical_findings"], [])
        self.assertTrue(result["uncertainty"])

    def test_weak_name_match_never_calls_provider(self):
        rows = [{"KBO-nr": "0834249686", "Naam subsidieontvanger": "Example Foundation", "Gemeente": "Ghent"}]
        with patch.dict("os.environ", {"SUBSIDY_RESEARCH_API_URL": "https://api.example.test"}):
            with patch.object(register, "_load_rows", return_value=rows), \
                 patch.object(register, "_post_to_public_endpoint") as fetch:
                result = register.research_recipient(name="Example Foundation", municipality="Brussels")
        fetch.assert_not_called()
        self.assertEqual(result["retrieval"]["status"], "identity_ambiguous")
        self.assertEqual(result["critical_findings"], [])

    def test_non_https_or_private_provider_is_rejected(self):
        for endpoint in ("http://research.example.test", "https://127.0.0.1/api", "https://localhost/api"):
            with self.subTest(endpoint=endpoint):
                with patch.dict("os.environ", {"SUBSIDY_RESEARCH_API_URL": endpoint}):
                    result = register.research_recipient(kbo_number="0834249686")
                self.assertEqual(result["retrieval"]["status"], "invalid_provider_url")

    def test_provider_cannot_upgrade_a_weak_local_identity(self):
        base = {"identity_confidence": "medium", "identity_match_basis": "name_only_or_missing"}
        data = {"identity_confidence": "high", "citations": [], "uncertainty": "unknown"}
        with self.assertRaisesRegex(ValueError, "unique local identity"):
            register._validated_research_result(base, data)

    def test_unique_name_municipality_researches_with_explicit_basis(self):
        rows = [{"KBO-nr": "0834249686", "Naam subsidieontvanger": "Example Foundation", "Gemeente": "Ghent"}]
        response = {"identity_confidence": "high", "uncertainty": "Coverage is incomplete.", "citations": [],
                    "activities": [], "positive_findings": [], "critical_findings": [], "incident_findings": []}
        with patch.object(register, "_load_rows", return_value=rows):
            resolved = register._resolve_research_identity(None, "Example Foundation", "Ghent")
        self.assertEqual(resolved["confidence"], "medium")
        with patch.dict("os.environ", {"SUBSIDY_RESEARCH_API_URL": "https://research.example.test"}), \
             patch.object(register, "_load_rows", return_value=rows), \
             patch.object(register, "_post_to_public_endpoint", return_value=response) as post:
            result = register.research_recipient(name="Example Foundation", municipality="Ghent")
        post.assert_called_once()
        self.assertEqual(result["identity_confidence"], "medium")
        self.assertEqual(result["identity_match_basis"], "unique_name_municipality")

    def test_ambiguous_and_name_only_matches_remain_blocked(self):
        rows = [
            {"KBO-nr": "0834249686", "Naam subsidieontvanger": "Example Foundation", "Gemeente": "Ghent"},
            {"KBO-nr": "0123456789", "Naam subsidieontvanger": "Example Foundation", "Gemeente": "Ghent"},
        ]
        with patch.object(register, "_load_rows", return_value=rows):
            resolved = register._resolve_research_identity(None, "Example Foundation", "Ghent")
        self.assertEqual(resolved["confidence"], "low")
        with patch.dict("os.environ", {"SUBSIDY_RESEARCH_API_URL": "https://research.example.test"}), \
             patch.object(register, "_load_rows", return_value=rows), \
             patch.object(register, "_post_to_public_endpoint") as post:
            name_only = register.research_recipient(name="Example Foundation")
            ambiguous = register.research_recipient(name="Example Foundation", municipality="Ghent")
        post.assert_not_called()
        self.assertEqual(name_only["identity_match_basis"], "unresolved")
        self.assertEqual(ambiguous["identity_match_basis"], "ambiguous_name_municipality")

    def test_provider_findings_require_closed_schema_and_adverse_attribution(self):
        base = {"identity_confidence": "high", "identity_match_basis": "exact_kbo"}
        citation = {"url": "https://news.example.test/story", "title": "Report"}
        finding = {"text": "Allegation", "category": "critical", "status": "alleged",
                   "uncertainty": "Not independently verified.", "citation_url": citation["url"],
                   "attribution": "According to the report"}
        valid = {"identity_confidence": "high", "uncertainty": "Coverage may be incomplete.",
                 "citations": [citation], "activities": [], "positive_findings": [],
                 "critical_findings": [finding], "incident_findings": []}
        self.assertEqual(register._validated_research_result(base.copy(), valid)["critical_findings"], [finding])
        invalid_responses = (
            {**valid, "critical_findings": [{k: v for k, v in finding.items() if k != "status"}]},
            {**valid, "critical_findings": [{**finding, "citation_url": "https://other.example.test/"}]},
            {**valid, "critical_findings": [{**finding, "attribution": ""}]},
            {**valid, "unexpected": "provider field"},
        )
        for data in invalid_responses:
            with self.subTest(data=data), self.assertRaises(ValueError):
                register._validated_research_result(base.copy(), data)

    def test_provider_citations_reject_unsafe_urls(self):
        base = {"identity_confidence": "high", "identity_match_basis": "exact_kbo"}
        safe = {"identity_confidence": "high", "uncertainty": "Coverage may be incomplete.",
                "citations": [{"url": "https://news.example.test/story", "title": "Report"}]}
        for url in ("javascript:alert(1)", "data:text/plain,x", "http://news.example.test/",
                    "https://user:pass@news.example.test/", "https:///missing-host",
                    "https://localhost/story", "https://127.0.0.1/story", "https://bad host.test/"):
            data = {**safe, "citations": [{"url": url, "title": "Report"}]}
            with self.subTest(url=url), self.assertRaises(ValueError):
                register._validated_research_result(base.copy(), data)

    def test_dns_private_address_and_redirect_fail_closed(self):
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaisesRegex(ValueError, "non-public"):
                register._post_to_public_endpoint("https://research.example.test", {}, {})

    def test_dns_mixed_public_and_private_answers_fail_closed(self):
        answers = [(2, 1, 6, "", (address, 443)) for address in ("8.8.8.8", "10.0.0.1")]
        with patch("socket.getaddrinfo", return_value=answers), \
             patch.object(register, "_PinnedHTTPSConnection") as connection:
            with self.assertRaisesRegex(ValueError, "non-public"):
                register._post_to_public_endpoint("https://research.example.test", {}, {})
        connection.assert_not_called()

    def test_connection_uses_validated_ip_without_second_dns_lookup(self):
        answers = [(2, 1, 6, "", ("8.8.8.8", 443))]
        response = type("Response", (), {"status": 200, "read": lambda self, size: b"{}"})()
        connection = type("Connection", (), {
            "request": lambda *args, **kwargs: None,
            "getresponse": lambda self: response,
            "close": lambda self: None,
        })()
        with patch("socket.getaddrinfo", return_value=answers) as resolve, \
             patch.object(register, "_PinnedHTTPSConnection", return_value=connection) as pinned:
            result = register._post_to_public_endpoint("https://research.example.test", {}, {})
        self.assertEqual(result, {})
        resolve.assert_called_once_with("research.example.test", 443, type=register.socket.SOCK_STREAM)
        pinned.assert_called_once_with("research.example.test", "8.8.8.8", 443,
                                       timeout=register._REQUEST_TIMEOUT_SECONDS)
        response = type("Response", (), {"status": 302})()
        connection = type("Connection", (), {
            "request": lambda *args, **kwargs: None,
            "getresponse": lambda self: response,
            "close": lambda self: None,
        })()
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]), \
             patch.object(register, "_PinnedHTTPSConnection", return_value=connection):
            with self.assertRaisesRegex(ValueError, "non-success status"):
                register._post_to_public_endpoint("https://research.example.test", {}, {})


if __name__ == "__main__":
    unittest.main()
