import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

spec = importlib.util.spec_from_file_location("agent", Path(__file__).resolve().parents[1] / "agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def response(message):
    return SimpleNamespace(message=SimpleNamespace(model_dump=lambda **_: message))


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_result_is_returned_to_model(self):
        call = {"role": "assistant", "tool_calls": [{"function": {"name": "lookup", "arguments": {"year": 2025}}}]}
        client = SimpleNamespace(chat=AsyncMock(side_effect=[response(call), response({"role": "assistant", "content": "See example.be"})]))
        session = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(model_dump_json=lambda **_: '{"source":"example.be"}')))
        messages = [{"role": "user", "content": "Tax?"}]
        tools = [{"function": {"name": "lookup"}}]
        self.assertEqual(await agent.answer(session, client, "model", messages, tools), "See example.be")
        session.call_tool.assert_awaited_once_with("lookup", arguments={"year": 2025})
        self.assertEqual(messages[2]["tool_name"], "lookup")
        self.assertIn("example.be", messages[2]["content"])

    async def test_invalid_tool_is_reported_to_model(self):
        call = {"role": "assistant", "tool_calls": [{"function": {"name": "missing", "arguments": {}}}]}
        client = SimpleNamespace(chat=AsyncMock(side_effect=[response(call), response({"role": "assistant", "content": "Could not look up."})]))
        session = SimpleNamespace(call_tool=AsyncMock())
        messages = []
        await agent.answer(session, client, "model", messages, [])
        session.call_tool.assert_not_awaited()
        self.assertIn("Unknown tool", messages[1]["content"])

    async def test_repeated_calls_stop(self):
        call = {"role": "assistant", "tool_calls": [{"function": {"name": "missing", "arguments": {}}}]}
        client = SimpleNamespace(chat=AsyncMock(return_value=response(call)))
        with self.assertRaisesRegex(RuntimeError, "too many"):
            await agent.answer(SimpleNamespace(), client, "model", [], [])
