"""Transport selection must keep stdio as the safe default."""

import unittest
from unittest.mock import patch

from belasting_mcp import server


class ServerTransportTests(unittest.TestCase):
    def test_default_uses_stdio(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(server.mcp, "run") as run:
            server.main()
        run.assert_called_once_with(transport="stdio")

    def test_http_uses_loopback_defaults(self):
        with patch.dict("os.environ", {"BELASTING_MCP_TRANSPORT": "streamable-http"}, clear=True), \
                patch.object(server.mcp, "run") as run:
            server.main()
        run.assert_called_once_with(
            transport="streamable-http", host="127.0.0.1", port=8000,
            streamable_http_path="/mcp", stateless_http=False, json_response=False,
            transport_security=server.TransportSecuritySettings(
                allowed_hosts=["127.0.0.1", "127.0.0.1:8000"], allowed_origins=[]
            ),
        )

    def test_public_binding_needs_explicit_opt_in(self):
        env = {"BELASTING_MCP_TRANSPORT": "streamable-http", "BELASTING_MCP_HOST": "0.0.0.0"}
        with patch.dict("os.environ", env, clear=True), patch.object(server.mcp, "run") as run:
            with self.assertRaisesRegex(ValueError, "ALLOW_PUBLIC_BIND"):
                server.main()
        run.assert_not_called()

    def test_http_options(self):
        env = {
            "BELASTING_MCP_TRANSPORT": "streamable-http",
            "BELASTING_MCP_HOST": "0.0.0.0",
            "BELASTING_MCP_ALLOW_PUBLIC_BIND": "true",
            "BELASTING_MCP_ALLOWED_HOSTS": "mcp.example.com,mcp.example.com:9000",
            "BELASTING_MCP_ALLOWED_ORIGINS": "https://mcp.example.com",
            "BELASTING_MCP_PORT": "9000",
            "BELASTING_MCP_PATH": "/tax",
            "BELASTING_MCP_STATELESS_HTTP": "true",
            "BELASTING_MCP_JSON_RESPONSE": "true",
        }
        with patch.dict("os.environ", env, clear=True), patch.object(server.mcp, "run") as run:
            server.main()
        run.assert_called_once_with(
            transport="streamable-http", host="0.0.0.0", port=9000,
            streamable_http_path="/tax", stateless_http=True, json_response=True,
            transport_security=server.TransportSecuritySettings(
                allowed_hosts=["mcp.example.com", "mcp.example.com:9000"],
                allowed_origins=["https://mcp.example.com"],
            ),
        )

    def test_public_binding_requires_security_allowlists(self):
        env = {
            "BELASTING_MCP_TRANSPORT": "streamable-http",
            "BELASTING_MCP_HOST": "0.0.0.0",
            "BELASTING_MCP_ALLOW_PUBLIC_BIND": "true",
        }
        with patch.dict("os.environ", env, clear=True), patch.object(server.mcp, "run") as run:
            with self.assertRaisesRegex(ValueError, "ALLOWED_HOSTS"):
                server.main()
        run.assert_not_called()

    def test_ipv6_loopback_allowlist_uses_brackets_for_port(self):
        env = {
            "BELASTING_MCP_TRANSPORT": "streamable-http",
            "BELASTING_MCP_HOST": "::1",
        }
        with patch.dict("os.environ", env, clear=True), patch.object(server.mcp, "run") as run:
            server.main()
        security = run.call_args.kwargs["transport_security"]
        self.assertEqual(security.allowed_hosts, ["::1", "[::1]", "[::1]:8000"])
