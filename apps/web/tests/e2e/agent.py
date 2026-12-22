"""An external agent for the live tests: a separate process that uses Forge over MCP stdio, as Claude Code would.

Reads one JSON line per call, `{"name": ..., "args": {...}}`, and prints one JSON line per result.
"""

import asyncio
import json
import os
import sys

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def main() -> None:
    transport = StdioTransport(sys.executable, ["-m", "forge_mcp"], env=dict(os.environ), keep_alive=False)
    async with Client(transport) as client:
        print(json.dumps({"ready": True}), flush=True)
        while line := await asyncio.to_thread(sys.stdin.readline):
            call = json.loads(line)
            result = await client.call_tool(call["name"], call["args"], raise_on_error=False)
            print(json.dumps({"ok": not result.is_error, "data": result.structured_content}), flush=True)


asyncio.run(main())
