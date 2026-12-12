"""Chat with an Ollama model using the local Belasting MCP server."""

import argparse
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SYSTEM_PROMPT = (
    "You are an assistant for subsidy information. Use the "
    "available tools when relevant, cite source URLs provided by tools, and "
    "state uncertainty or tool errors rather than inventing facts."
)
MAX_TOOL_ROUNDS = 10

# The agent starts this MCP server locally; its tools are discovered at startup.
MCP_SERVER = {"name": "belasting-mcp", "module": "belasting_mcp.server"}


async def answer(session, client, model, messages, tools):
    """Run the model/tool loop, preserving the conversation in messages."""
    names = {tool["function"]["name"] for tool in tools}
    for _ in range(MAX_TOOL_ROUNDS + 1):
        response = await client.chat(model=model, messages=messages, tools=tools)
        message = response.message.model_dump(exclude_none=True)
        calls = message.get("tool_calls") or []
        if calls and _ == MAX_TOOL_ROUNDS:
            raise RuntimeError("Stopped after too many tool-call rounds.")
        messages.append(message)
        if not calls:
            return message.get("content") or "(The model returned an empty response.)"
        for call in calls:
            function = call.get("function") or {}
            name = function.get("name", "")
            args = function.get("arguments", {})
            try:
                if name not in names:
                    raise ValueError(f"Unknown tool: {name}")
                if isinstance(args, str):
                    args = json.loads(args)
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be an object")
                print(f"[Calling {name}]", file=sys.stderr)
                result = await session.call_tool(name, arguments=args)
                content = result.model_dump_json(exclude_none=True)
            except (ValueError, TypeError) as exc:
                content = json.dumps({"error": str(exc)})
            except Exception as exc:
                content = json.dumps({"error": f"Tool call failed: {exc}"})
            messages.append({"role": "tool", "tool_name": name, "content": content})
    raise AssertionError("unreachable")


async def run(args):
    try:
        from ollama import AsyncClient
    except ImportError as exc:
        raise RuntimeError('Install the agent dependencies with: python -m pip install ".[agent]"') from exc

    env = os.environ.copy()
    env["BELASTING_MCP_TRANSPORT"] = "stdio"
    params = StdioServerParameters(
        command=sys.executable, args=["-m", MCP_SERVER["module"]], env=env
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
           
            discovered = await session.list_tools()
            
            tools = [{"type": "function", "function": {
                "name": tool.name, "description": tool.description or "",
                "parameters": tool.input_schema,
            }} for tool in discovered.tools]
            
            print(f"MCP server: {MCP_SERVER['name']}", file=sys.stderr)
            
            for tool in discovered.tools:
                print(f"  - {tool.name}: {tool.description or 'No description'}", file=sys.stderr)
            
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            client = AsyncClient(host=args.host)
            
            if args.question:
                messages.append({"role": "user", "content": args.question})
                print(await answer(session, client, args.model, messages, tools))
                return
            
            print("Ask a question (Ctrl-D or Ctrl-C to exit).")
            
            while True:
                try:
                    question = await asyncio.to_thread(input, "\nYou: ")
                except EOFError:
                    print()
                    break
                if not question.strip():
                    continue
                messages.append({"role": "user", "content": question})
                print("\nAssistant:", await answer(session, client, args.model, messages, tools))


def error_details(exc):
    """Show errors nested by the MCP transport task groups."""
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(error_details(item) for item in exc.exceptions)
    return f"{type(exc).__name__}: {exc}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", help="Ask one question and exit")
    parser.add_argument("--model", default=os.getenv("OLLAMA_MODEL", " qwen4:35b-a3b"), help="Ollama model (default:  qwen4:35b-a3b or OLLAMA_MODEL)")
    parser.add_argument("--host", default=os.getenv("OLLAMA_HOST", "http://192.168.1.45:11434"), help="Ollama server URL (default: http://192.168.1.45:11434 or OLLAMA_HOST)")
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nGoodbye.", file=sys.stderr)
    except Exception as exc:
        print(f"Agent error: {error_details(exc)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
