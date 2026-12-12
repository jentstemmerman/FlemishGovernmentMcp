"""Verify manual profile authorization, validation, and durable history."""

import asyncio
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
