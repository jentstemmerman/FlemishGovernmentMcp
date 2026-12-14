"""Verify manual profile authorization, validation, and durable history."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from mcp.server.mcpserver.exceptions import ToolError
from belasting_mcp.profiles import ProfileInput, ProfileStore
from belasting_mcp import server


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "profiles.db"
        self.profile = ProfileInput(kbo_number="BE 0834.249.686", name="Example", head="A Person",
            board_members=[{"name": "B Person", "role": "Chair"}], website="https://example.org",
            source_urls=["https://example.org/about"], confidence="high", provenance="manual review",
            submitter="analyst-1")

    def test_authentication_and_secret_not_returned(self):
        with patch.dict("os.environ", {"BELASTING_PROFILE_DB": str(self.path)}, clear=True):
            for token in ("", "wrong"):
                with self.assertRaises(ToolError):
                    asyncio.run(server.save_beneficiary_profile(self.profile, token))
            self.assertIsNone(ProfileStore(self.path).inspect(self.profile.kbo_number)["current"])
        with patch.dict("os.environ", {"BELASTING_PROFILE_DB": str(self.path), "BELASTING_MCP_WRITE_TOKEN": "secret"}, clear=True):
            with self.assertRaises(ToolError):
                asyncio.run(server.save_beneficiary_profile(self.profile, "wrong"))
            saved = asyncio.run(server.save_beneficiary_profile(self.profile, "secret"))
            self.assertNotIn("secret", str(saved))
            self.assertEqual(saved["submitter"], "analyst-1")

    def test_validation(self):
        for change in ({"kbo_number": "bad"}, {"website": "file:///etc/passwd"},
                       {"source_urls": ["https://user:pass@example.org"]}, {"confidence": "certain"},
                       {"board_members": [{"name": "X", "role": ""}]}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                ProfileInput.model_validate(self.profile.model_dump() | change)

    def test_upsert_and_history_survive_reopen(self):
        store = ProfileStore(self.path)
        first = store.save(self.profile)
        second = store.save(self.profile.model_copy(update={"head": "New Person"}))
        result = ProfileStore(self.path).inspect("0834249686")
        self.assertEqual(result["current"]["head"], "New Person")
        self.assertEqual(result["history"][0]["head"], "A Person")
        self.assertEqual(result["current"]["version"], second["version"])
        self.assertEqual(result["history"][0]["version"], first["version"])
        self.assertIsNotNone(result["current"]["submitted_at"])

    def test_one_person_can_hold_multiple_functions_across_entities(self):
        store = ProfileStore(self.path)
        first = self.profile.model_dump() | {"people": [
            {"person_id": "person-1", "name": "A Person", "functions": ["Director", "Treasurer"]}
        ]}
        second = self.profile.model_dump() | {"kbo_number": "0123456789", "name": "Second Entity",
            "people": [{"person_id": "person-1", "name": "A Person", "functions": ["Chair"]},
                       {"person_id": "person-2", "name": "A Person", "functions": ["Secretary"]}]}
        store.save(ProfileInput.model_validate(first))
        store.save(ProfileInput.model_validate(second))
        result = ProfileStore(self.path).inspect_person_roles("person-1")
        self.assertEqual([(item["kbo_number"], item["functions"]) for item in result["assignments"]],
                         [("0123456789", ["Chair"]), ("0834249686", ["Director", "Treasurer"])])
        self.assertEqual(len(store.inspect_person_roles("person-2")["assignments"]), 1)

        store.save(ProfileInput.model_validate(first | {"people": []}))
        self.assertEqual([item["kbo_number"] for item in store.inspect_person_roles("person-1")["assignments"]],
                         ["0123456789"])
        self.assertEqual(len(store.inspect("0834249686")["history"]), 1)

    def test_person_validation_and_tool_lookup(self):
        for people in ([{"person_id": "bad id", "name": "X", "functions": ["Director"]}],
                       [{"person_id": "person-1", "name": "X", "functions": [" "]}],
                       [{"person_id": "person-1", "name": "X", "functions": ["Chair", " chair "]}],
                       [{"person_id": "person-1", "name": "X", "functions": ["Chair"]},
                        {"person_id": "person-1", "name": "X", "functions": ["Director"]}]):
            with self.subTest(people=people), self.assertRaises(ValidationError):
                ProfileInput.model_validate(self.profile.model_dump() | {"people": people})
        with patch.dict("os.environ", {"BELASTING_PROFILE_DB": str(self.path)}, clear=True):
            with self.assertRaises(ToolError):
                asyncio.run(server.inspect_person_roles("bad id"))
            self.assertEqual(asyncio.run(server.inspect_person_roles("unknown"))["assignments"], [])

    def test_existing_history_is_backfilled_from_latest_profiles(self):
        legacy = self.profile.model_dump(mode="json")
        older = legacy | {"people": [{"person_id": "person-1", "name": "A Person",
                                       "functions": ["Former role"]}]}
        current = legacy | {"people": [{"person_id": "person-1", "name": "A Person",
                                         "functions": ["Director", "Treasurer"]}]}
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE profile_history (
                id INTEGER PRIMARY KEY, kbo_number TEXT NOT NULL, submitted_at TEXT NOT NULL,
                payload TEXT NOT NULL)""")
            for payload in (older, current, legacy | {"kbo_number": "0123456789"}):
                db.execute("INSERT INTO profile_history(kbo_number,submitted_at,payload) VALUES (?,?,?)",
                           (payload["kbo_number"], "2026-01-01T00:00:00+00:00", json.dumps(payload)))
        result = ProfileStore(self.path).inspect_person_roles("person-1")
        self.assertEqual(len(result["assignments"]), 1)
        self.assertEqual(result["assignments"][0]["functions"], ["Director", "Treasurer"])
        self.assertEqual(result["assignments"][0]["profile_version"], 2)
        self.assertEqual(ProfileStore(self.path).inspect_person_roles("person-1"), result)

    def test_current_role_index_replaces_prior_entity_assignment(self):
        store = ProfileStore(self.path)
        source = self.profile.model_dump() | {"people": [
            {"person_id": "person-1", "name": "A Person", "functions": ["Director"]}]}
        store.save(ProfileInput.model_validate(source))
        replacement = source | {"name": "Renamed Entity", "people": [
            {"person_id": "person-1", "name": "A Person", "functions": ["Chair", "Treasurer"]}]}
        store.save(ProfileInput.model_validate(replacement))
        roles = store.inspect_person_roles("person-1")["assignments"]
        self.assertEqual(len(roles), 1)
        self.assertEqual((roles[0]["entity_name"], roles[0]["functions"]),
                         ("Renamed Entity", ["Chair", "Treasurer"]))
        with sqlite3.connect(self.path) as db:
            count = db.execute("SELECT COUNT(*) FROM current_person_roles WHERE person_id=?", ("person-1",)).fetchone()[0]
            self.assertEqual(count, 1)
            plan = db.execute("EXPLAIN QUERY PLAN SELECT * FROM current_person_roles WHERE person_id=?",
                              ("person-1",)).fetchall()
            self.assertTrue(any("INDEX" in step[3] for step in plan))
        store.save(ProfileInput.model_validate(source | {"people": []}))
        self.assertEqual(store.inspect_person_roles("person-1")["assignments"], [])
        self.assertEqual(len(store.inspect("0834249686")["history"]), 2)

    def test_failed_backfill_rolls_back_schema_for_retry(self):
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE profile_history (
                id INTEGER PRIMARY KEY, kbo_number TEXT NOT NULL, submitted_at TEXT NOT NULL,
                payload TEXT NOT NULL)""")
            db.execute("INSERT INTO profile_history(kbo_number,submitted_at,payload) VALUES (?,?,?)",
                       ("0834249686", "2026-01-01T00:00:00+00:00", "broken json"))
        with self.assertRaises(json.JSONDecodeError):
            ProfileStore(self.path)
        with sqlite3.connect(self.path) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='current_person_roles'").fetchone())
            valid = self.profile.model_dump(mode="json") | {"people": [
                {"person_id": "person-1", "name": "A Person", "functions": ["Director"]}]}
            db.execute("UPDATE profile_history SET payload=?", (json.dumps(valid),))
        self.assertEqual(ProfileStore(self.path).inspect_person_roles("person-1")["assignments"][0]
                         ["functions"], ["Director"])
