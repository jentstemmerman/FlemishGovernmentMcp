"""Drive the configured stdio MCP server through the real MCP protocol.

Loads BELASTING_MCP_WRITE_TOKEN from the project .env so writes can be exercised
without manually exporting environment variables. All profile operations go
through the MCP tool interface, never the SQLite files directly.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
SERVER_CMD = str(ROOT / ".venv" / "bin" / "belasting-mcp")


def load_token() -> str:
    env_file = ROOT / ".env"
    token = os.environ.get("BELASTING_MCP_WRITE_TOKEN", "")
    if token:
        return token
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line.startswith("BELASTING_MCP_WRITE_TOKEN="):
                return line.split("=", 1)[1].strip()
    return ""


def _result_text(result):
    """Best-effort extraction of text/JSON from an MCP tool result."""
    if result is None:
        return None
    content = getattr(result, "content", None)
    if content:
        parts = []
        for item in content:
            text = getattr(item, "text", None)
            if text is not None:
                parts.append(text)
        if parts:
            joined = "\n".join(parts)
            try:
                return json.loads(joined)
            except (json.JSONDecodeError, TypeError):
                return joined
    structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
    if structured is not None:
        return structured
    return None


async def run(calls):
    """Open one server session and run a list of (label, tool, args) calls."""
    token = load_token()
    env = dict(os.environ)
    if token:
        env["BELASTING_MCP_WRITE_TOKEN"] = token
    params = StdioServerParameters(command=SERVER_CMD, env=env, cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            results = {}
            for label, tool, args in calls:
                if tool == "list_tools":
                    listing = await session.list_tools()
                    names = [t.name for t in listing.tools]
                    print(f"\n=== {label} (list_tools) ===")
                    print(json.dumps(names, indent=2))
                    results[label] = names
                    continue
                result = await session.call_tool(tool, args)
                parsed = _result_text(result)
                results[label] = parsed
                is_error = bool(getattr(result, "is_error", getattr(result, "isError", False)))
                print(f"\n=== {label} ({tool}) ===")
                if is_error:
                    print("ERROR:", parsed)
                else:
                    print(json.dumps(parsed, indent=2, ensure_ascii=False) if isinstance(parsed, (dict, list)) else parsed)
            return results


def _save_calls(token: str, profiles: list[dict]) -> list[tuple]:
    """Build ordered (inspect, save) call pairs for a batch of profiles."""
    calls = []
    for profile in profiles:
        kbo = profile["kbo_number"]
        calls.append((f"inspect_{kbo}", "inspect_beneficiary_profile", {"kbo_number": kbo}))
        calls.append((f"save_{kbo}", "save_beneficiary_profile",
                      {"profile": profile, "write_token": token}))
    return calls


def run_batch(profiles_path: str, out_path: str | None = None) -> dict:
    """Save a batch of researched profiles, one session, recording failures."""
    profiles = json.loads(Path(profiles_path).read_text())
    token = load_token()
    if not token:
        print("FATAL: no write token", file=sys.stderr)
        sys.exit(3)
    calls = _save_calls(token, profiles)
    results = asyncio.run(run(calls))
    summary = {"saved": 0, "failed": 0, "failures": []}
    for profile in profiles:
        kbo = profile["kbo_number"]
        res = results.get(f"save_{kbo}")
        if isinstance(res, dict) and res.get("kbo_number") == kbo:
            summary["saved"] += 1
        else:
            summary["failed"] += 1
            summary["failures"].append({"kbo": kbo, "name": profile.get("name"),
                                        "error": str(res)[:300]})
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if out_path:
        Path(out_path).write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "batch":
        run_batch(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
        return
    spec_path = sys.argv[1] if len(sys.argv) > 1 else None
    if not spec_path:
        print("usage: mcp_client.py <calls.json> | mcp_client.py batch <profiles.json> [summary.json]",
              file=sys.stderr)
        sys.exit(2)
    spec = json.loads(Path(spec_path).read_text())
    calls = [(c["label"], c["tool"], c.get("args", {})) for c in spec]
    asyncio.run(run(calls))


if __name__ == "__main__":
    main()