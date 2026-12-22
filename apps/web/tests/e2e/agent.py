"""An external agent for the live tests: a separate process that uses Forge over MCP stdio.

Without arguments it reads one JSON line per call, `{"name": ..., "args": {...}}`, and prints one per result.
With `script <project id>` it designs the pan-tilt mount from `tests/e2e/pan_tilt.py`. It prints a line after
every call and at every gate, and goes on when it reads one, so that the test can look at the page in between.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


def say(**message: Any) -> None:
    print(json.dumps(message), flush=True)


async def answer_calls(client: Client) -> None:
    say(ready=True)
    while line := await asyncio.to_thread(sys.stdin.readline):
        call = json.loads(line)
        result = await client.call_tool(call["name"], call["args"], raise_on_error=False)
        say(ok=not result.is_error, data=result.structured_content)


async def run_script(client: Client, project_id: str) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests" / "e2e"))
    import pan_tilt

    takes_project = {t.name for t in await client.list_tools() if "project_id" in t.inputSchema["properties"]}
    loop = asyncio.get_running_loop()

    def wait() -> None:
        if not sys.stdin.readline():
            raise SystemExit("the test has ended")

    def call(name: str, /, **args: Any) -> dict[str, Any]:
        project = {"project_id": project_id} if name in takes_project else {}
        made = client.call_tool(name, {**project, **args})
        data = asyncio.run_coroutine_threadsafe(made, loop).result().structured_content
        assert data is not None
        say(called=name, args=args, data=data)
        wait()
        return data

    def run() -> None:
        wait()
        for gate in pan_tilt.script(call):
            say(gate=gate)
            wait()
        say(done=True)

    say(ready=True)
    await asyncio.to_thread(run)


async def main() -> None:
    transport = StdioTransport(sys.executable, ["-m", "forge_mcp"], env=dict(os.environ), keep_alive=False)
    async with Client(transport) as client:
        if sys.argv[1:2] == ["script"]:
            await run_script(client, sys.argv[2])
        else:
            await answer_calls(client)


asyncio.run(main())
