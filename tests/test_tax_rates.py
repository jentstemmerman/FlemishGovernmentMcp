"""Regression checks for parsing and reporting the FPS Finance tax tables."""

import unittest
from unittest.mock import patch
from urllib.error import URLError

from belasting_mcp import tax_rates


DUTCH_RATES_PAGE = """
<table>
  <thead><tr><th></th><th>Inkomstenjaar 2025 (aanslagjaar 2026)</th>
  <th>Inkomstenjaar 2026 (aanslagjaar 2027)</th></tr></thead>
  <tbody>
    <tr><td>Belastingtarief</td><td>Inkomstenschijf</td><td>Inkomstenschijf</td></tr>
    <tr><td>25 %</td><td>0 - 16.320 euro</td><td>0 - 16.720 euro</td></tr>
    <tr><td>40 %</td><td>16.320 - 28.800 euro</td><td>16.720 - 29.510 euro</td></tr>
    <tr><td>45 %</td><td>28.800 - 49.840 euro</td><td>29.510 - 51.070 euro</td></tr>
    <tr><td>50 %</td><td>49.840 - … euro</td><td>51.070 - … euro</td></tr>
  </tbody>
</table>
<ul>
  <li><strong>10.910 euro</strong> voor inkomstenjaar 2025 (aanslagjaar 2026)</li>
  <li><strong>11.550 euro</strong> voor inkomstenjaar 2026 (aanslagjaar 2027)</li>
</ul>
"""


class TaxPageParsingTests(unittest.TestCase):
    """Keep the page parser aligned with the published, user-visible table."""

    def test_extracts_each_published_year(self):
        data = tax_rates._parse_tax_data(DUTCH_RATES_PAGE, "https://example.test/tax")

        self.assertEqual(data[2025]["assessment_year"], 2026)
        self.assertEqual(data[2025]["brackets"][0]["upper_bound"], 16_320)
        self.assertEqual(data[2026]["brackets"][2]["upper_bound"], 51_070)
        self.assertEqual(data[2026]["basic_tax_free_amount"], 11_550)

    def test_rejects_malformed_rate_rows(self):
        malformed = DUTCH_RATES_PAGE.replace("40 %", "20 %")

        with self.assertRaisesRegex(ValueError, "rate rows are not strictly increasing"):
            tax_rates._parse_tax_data(malformed, "https://example.test/tax")

    def test_rejects_malformed_threshold_amount(self):
        malformed = DUTCH_RATES_PAGE.replace("16.320", "16.32", 1)

        with self.assertRaisesRegex(ValueError, "threshold is malformed"):
            tax_rates._parse_tax_data(malformed, "https://example.test/tax")

    def test_rejects_missing_basic_allowance(self):
        malformed = DUTCH_RATES_PAGE.replace("11.550 euro", "eleven euro")

        with self.assertRaisesRegex(ValueError, "allowance entry is malformed"):
            tax_rates._parse_tax_data(malformed, "https://example.test/tax")


class TaxToolTests(unittest.TestCase):
    """Check unsupported years, access challenges, and malformed pages."""

    def test_unpublished_year_lists_published_years(self):
        with self.assertRaisesRegex(tax_rates.TaxRatesError, "Published income years: 2025, 2026"):
            tax_rates._select_tax_year(2024, {2025: {}, 2026: {}})

    def test_rejects_boolean_year(self):
        with self.assertRaisesRegex(tax_rates.TaxRatesError, "whole-number income year"):
            tax_rates._select_tax_year(True, {2025: {}})

    def test_network_failure_does_not_claim_human_verification(self):
        with patch.object(tax_rates, "_fetch_page", side_effect=URLError("offline")):
            with self.assertRaisesRegex(tax_rates.TaxRatesError, "currently unavailable") as error:
                tax_rates._load_tax_data()
        self.assertNotIn("human verification", str(error.exception))

    def test_malformed_pages_are_reported_as_malformed(self):
        with patch.object(tax_rates, "_fetch_page", return_value="<html>changed layout</html>"):
            with self.assertRaisesRegex(tax_rates.TaxRatesError, "could not be parsed"):
                tax_rates._load_tax_data()

    def test_official_english_page_is_used_after_access_challenge(self):
        with patch.object(
            tax_rates,
            "_fetch_page",
            side_effect=("support ID: verification", DUTCH_RATES_PAGE),
        ) as fetch:
            result = tax_rates._load_tax_data()
        self.assertEqual(fetch.call_args_list[1].args[0], tax_rates.FPS_TAX_RATES_EN_URL)
        self.assertEqual(result[2025]["source_url"], tax_rates.FPS_TAX_RATES_EN_URL)


class TaxCacheTests(unittest.TestCase):
    def test_reuses_table_until_expiration(self):
        original = {2025: {}, 2026: {}}
        updated = {2026: {}, 2027: {}}
        ttl = tax_rates._CACHE_TTL_SECONDS
        with (
            patch.object(tax_rates, "_tax_data_cache", None),
            patch.object(tax_rates, "monotonic", side_effect=[10, 10 + ttl - 1, 10 + ttl, 10 + ttl]),
            patch.object(tax_rates, "_load_tax_data", side_effect=[original, updated]) as load,
        ):
            self.assertEqual(tax_rates._get_cached_tax_data(), original)
            self.assertEqual(tax_rates._get_cached_tax_data(), original)
            self.assertEqual(load.call_count, 1)
            self.assertEqual(tax_rates._get_cached_tax_data(), updated)
            self.assertEqual(load.call_count, 2)

    def test_failed_fetch_can_be_retried(self):
        rates = {2026: {}}
        with (
            patch.object(tax_rates, "_tax_data_cache", None),
            patch.object(tax_rates, "_load_tax_data", side_effect=[tax_rates.TaxRatesError("offline"), rates]),
        ):
            with self.assertRaisesRegex(tax_rates.TaxRatesError, "offline"):
                tax_rates._get_cached_tax_data()
            self.assertEqual(tax_rates._get_cached_tax_data(), rates)


if __name__ == "__main__":
    unittest.main()
