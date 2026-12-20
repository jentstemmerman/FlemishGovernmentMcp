"""Checks for CSV provenance and bounded, read-only cross-year analytics."""

import csv
import tempfile
import unittest
from pathlib import Path

from belasting_mcp.subsidy_sqlite import SubsidyStore, discover_csvs

HEADERS = (
    "Beleidsdomein", "Thema", "Subthema", "Verstrekker", "KBO-nr", "Vestiging",
    "Naam subsidieontvanger", "Postcode", "Gemeente", "Land", "Jaar",
    "Toegekend (EUR)", "Betaald (EUR)",
)


class SubsidySqliteTests(unittest.TestCase):
    """Use small releases to check import behavior independent of repository size."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for year in range(2022, 2026):
            self.write_release(year)
        (self.root / "subsidieregister_2025_V01_XLS.xlsx").write_bytes(b"not a CSV")

    def write_release(self, year, awarded="1,000", paid="-200"):
        path = self.root / f"subsidieregister_{year}_V01_CSV.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(HEADERS)
            writer.writerow((" Domain ", "Theme", "Subtheme", "Provider", "BE 0834.249.686",
                             "", " Example ", "1000", "Brussels", "Belgium", str(year),
                             awarded, paid))
        return path

    def test_discovers_only_four_csv_releases(self):
        self.assertEqual(len(discover_csvs()), 4)
        self.assertEqual(len(discover_csvs(self.root)), 4)
        one_file = self.root / "subsidieregister_2022_V01_CSV.csv"
        self.assertEqual([source.name for source in discover_csvs(one_file)], [one_file.name])

    def test_import_normalizes_fields_and_keeps_provenance(self):
        store = SubsidyStore(self.root)
        self.addCleanup(store.close)
        result = store.query("SELECT * FROM subsidies WHERE year = 2022")
        row = result["rows"][0]
        self.assertEqual(row["policy_domain"], "Domain")
        self.assertEqual(row["kbo_number"], "0834249686")
        self.assertEqual((row["awarded_amount_eur"], row["paid_amount_eur"]), (1000, -200))
        self.assertEqual((row["source_file"], row["source_row_number"], row["source_line_number"]),
                         ("subsidieregister_2022_V01_CSV.csv", 1, 2))
        self.assertEqual([release["year"] for release in result["datasets"]], list(range(2022, 2026)))
        self.assertEqual(result["datasets"][0]["record_count"], 1)
        self.assertEqual(len(result["datasets"][0]["sha256"]), 64)

    def test_cross_year_aggregate_and_output_limit(self):
        store = SubsidyStore(self.root)
        self.addCleanup(store.close)
        aggregate = store.query("SELECT kbo_number, SUM(awarded_amount_eur) AS awarded, "
                                "SUM(paid_amount_eur) AS paid FROM subsidies GROUP BY kbo_number")
        self.assertEqual(aggregate["rows"], [{"kbo_number": "0834249686", "awarded": 4000, "paid": -800}])
        limited = store.query("SELECT year FROM subsidies ORDER BY year", limit=2)
        self.assertEqual([row["year"] for row in limited["rows"]], [2022, 2023])
        self.assertTrue(limited["query"]["truncated"])
        self.assertEqual(limited["query"]["tables"], ["subsidies"])

    def test_cursor_resumes_the_same_query(self):
        store = SubsidyStore(self.root)
        self.addCleanup(store.close)
        sql = "SELECT year FROM subsidies ORDER BY year"
        cursor = store.query(sql, limit=2)["query"]["next_cursor"]
        self.assertTrue(cursor)
        with self.assertRaisesRegex(ValueError, "cursor"):
            store.query(sql + " DESC", cursor=cursor)
        last = store.query(sql, limit=2, cursor=cursor)
        self.assertEqual(last["rows"], [{"year": 2024}, {"year": 2025}])
        self.assertIsNone(last["query"]["next_cursor"])
        self.assertFalse(last["query"]["truncated"])

    def test_join_keeps_duplicate_columns_and_rejects_binary_output(self):
        store = SubsidyStore(self.root)
        self.addCleanup(store.close)
        joined = store.query("SELECT s.year, r.year FROM subsidies s "
                             "JOIN dataset_releases r ON s.year = r.year ORDER BY s.year", limit=1)
        self.assertEqual(joined["columns"], ["year", "year_2"])
        self.assertEqual(joined["rows"], [{"year": 2022, "year_2": 2022}])
        with self.assertRaisesRegex(ValueError, "cannot be represented"):
            store.query("SELECT CAST(source_file AS BLOB) FROM subsidies")
        with self.assertRaisesRegex(ValueError, "cannot be represented"):
            store.query("SELECT 1e999 FROM subsidies")

    def test_rejects_non_select_multiple_statements_and_private_tables(self):
        store = SubsidyStore(self.root)
        self.addCleanup(store.close)
        invalid = (
            "DELETE FROM subsidies", "SELECT * FROM subsidies; DELETE FROM subsidies",
            "SELECT * FROM sqlite_master", "SELECT * FROM pragma_table_info('subsidies')",
            "WITH x AS (SELECT 1) DELETE FROM subsidies", "SELECT 1",
            "SELECT load_extension('example') FROM subsidies",
        )
        for sql in invalid:
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                store.query(sql)
        self.assertEqual(store.query("SELECT COUNT(*) AS n FROM subsidies")["rows"][0]["n"], 4)

    def test_bad_release_fails_instead_of_partially_importing(self):
        self.write_release(2024, awarded="1,2,3")
        with self.assertRaisesRegex(ValueError, "Invalid amount"):
            SubsidyStore(self.root)

    def test_mcp_tool_has_structured_response_and_existing_search_still_works(self):
        from belasting_mcp.server import mcp

        tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
        self.assertIn("rows", tools["query_subsidy_register"].output_schema["properties"])
        self.assertIn("results", tools["search_subsidy_register"].output_schema["properties"])


if __name__ == "__main__":
    unittest.main()
