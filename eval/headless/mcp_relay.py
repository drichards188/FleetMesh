"""An MCP endpoint for the headless watch officer's CLI, answered by the bridge's own code.

The live officer's CLI (`claude -p`, agents/watch/claude.py) reaches the bridge's `/mcp` over
HTTP. The headless episode (crates/fleetmesh-headless) has no HTTP listener: everything runs on
one paused clock that only the runner moves. So this module serves `/mcp` on 127.0.0.1 (an
ephemeral port the OS picks) with the MCP Python SDK's server, and:

- `tools/list` answers the bridge's own tool definitions, as its `tools/list` gives them (the
  episode's `tools` op with `defs`: name, description, input schema, annotations, `_meta`);
- `tools/call` is handed to the runner (`Relay.calls`, a thread-safe queue) and waits; the
  runner runs it at its simulated instant through the bridge's own `/mcp` handler in process
  (the episode's `mcp_http` op: the same rmcp service, so the call counts for the officer's
  presence, `Decision::agent_seen`, as a live call does), and the answer goes back to the CLI as
  the bridge would send it (the result's JSON as text, the same JSON as structured content, its
  error flag; a protocol error, an unknown tool or bad parameters, as a JSON-RPC error);
- `initialize` answers with the bridge's name and its instructions to agents (read from
  crates/fleetmesh-bridge/src/mcp/mod.rs, the text the bridge compiles in).

Only the agent the runner names may call (its `X-FleetMesh-Agent` header, as the live config
sends it). The relay keeps no state of the world: every answer comes from the episode.
"""

from __future__ import annotations

import asyncio
import json
import queue
import re
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import REPO

BRIDGE_MCP_SRC = REPO / "crates" / "fleetmesh-bridge" / "src" / "mcp" / "mod.rs"
BRIDGE_CARGO = REPO / "crates" / "fleetmesh-bridge" / "Cargo.toml"
AGENT_HEADER = "x-fleetmesh-agent"
# what the bridge's tools/list says of its lists' freshness (mcp/mod.rs LIST_TTL_MS)
LIST_TTL_MS = 300_000


def _rust_str(src: str, name: str) -> str | None:
    """The value of `pub const NAME: &str = "...";` in Rust source, its escapes decoded (a
    backslash at a line's end drops the newline and the next line's leading blanks)."""
    m = re.search(r"const\s+" + re.escape(name) + r"\s*:\s*&str\s*=\s*\"", src)
    if not m:
        return None
    i, out = m.end(), []
    while i < len(src):
        c = src[i]
        if c == '"':
            return "".join(out)
        if c == "\\":
            nxt = src[i + 1] if i + 1 < len(src) else ""
            if nxt == "\n":
                i += 2
                while i < len(src) and src[i] in " \t\r\n":
                    i += 1
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "'": "'", "\\": "\\"}.get(nxt, nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    return None


def bridge_instructions() -> str | None:
    """What the bridge tells an agent at `initialize` (`mcp::instructions`: INSTRUCTIONS and
    NODE_LOSS_INSTRUCTIONS), from this tree's source; None when it cannot be read."""
    try:
        src = BRIDGE_MCP_SRC.read_text()
    except OSError:
        return None
    a, b = _rust_str(src, "INSTRUCTIONS"), _rust_str(src, "NODE_LOSS_INSTRUCTIONS")
    return None if a is None else a + (b or "")


def bridge_version() -> str:
    try:
        return str(tomllib.loads(BRIDGE_CARGO.read_text())["package"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "0"


def result_of(answer: dict) -> dict:
    """The CallToolResult the bridge sends for an episode's tool answer (`{is_error,
    structured}`): rmcp's `CallToolResult::structured(v)`, the JSON as one text block and as
    structured content."""
    structured = answer.get("structured")
    text = json.dumps(structured, separators=(",", ":"), ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "structuredContent": structured,
            "isError": bool(answer.get("is_error"))}


@dataclass
class Call:
    """One tool call the CLI made, waiting for the runner. `wall` is when it arrived
    (time.monotonic()); `answer` (from the runner's thread) sends the CLI its result."""

    tool: str
    args: dict
    wall: float
    loop: asyncio.AbstractEventLoop
    future: asyncio.Future
    answered_wall: float | None = None
    extra: dict = field(default_factory=dict)

    def answer(self, result: dict) -> None:
        """`result`: the episode's answer, `{is_error, structured}` or `{protocol_error}`."""
        self.answered_wall = time.monotonic()

        def put() -> None:
            if not self.future.done():
                self.future.set_result(result)

        self.loop.call_soon_threadsafe(put)


class Relay:
    """The officer's `/mcp`. `start()` and `stop()` run on the officer's event loop (another
    thread than the runner's); `calls` is read by the runner."""

    def __init__(self, defs: list[dict], agent: str, instructions: str | None = None,
                 server_name: str = "fleetmesh-bridge", server_version: str | None = None):
        self.defs = defs
        self.agent = agent
        self.instructions = instructions
        self.server_name = server_name
        self.server_version = server_version or bridge_version()
        self.calls: "queue.Queue[Call]" = queue.Queue()
        self.port: int | None = None
        self._server = None
        self._task: asyncio.Task | None = None
        self.refused: list[dict] = []  # calls refused here (another agent), for the record
        self.n_calls = 0

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("the relay is not serving")
        return f"http://127.0.0.1:{self.port}/mcp"

    def _app(self):
        import mcp_types as types
        from mcp.server.lowlevel import Server
        from mcp.shared.exceptions import MCPError

        tools = [types.Tool.model_validate(d) for d in self.defs]
        relay = self

        async def list_tools(ctx, params):
            return types.ListToolsResult(tools=tools, ttl_ms=LIST_TTL_MS, cache_scope="private")

        async def call_tool(ctx, params):
            req = getattr(ctx, "request", None)
            who = None
            if req is not None:
                try:
                    who = req.headers.get(AGENT_HEADER)
                except AttributeError:
                    who = None
            if who is not None and who.strip() != relay.agent:
                relay.refused.append({"tool": params.name, "agent": who})
                raise MCPError(types.INVALID_REQUEST, f"this endpoint serves {relay.agent} only, not {who}")
            loop = asyncio.get_running_loop()
            call = Call(tool=params.name, args=dict(params.arguments or {}), wall=time.monotonic(), loop=loop,
                        future=loop.create_future())
            relay.n_calls += 1
            relay.calls.put(call)
            answer = await call.future
            if "protocol_error" in answer:
                raise MCPError(types.INVALID_PARAMS, str(answer["protocol_error"]))
            return types.CallToolResult.model_validate(result_of(answer))

        server = Server(self.server_name, version=self.server_version, instructions=self.instructions,
                        on_list_tools=list_tools, on_call_tool=call_tool)
        server.middleware = []  # no tracing middleware: nothing here is exported
        return server.streamable_http_app(streamable_http_path="/mcp", json_response=True)

    async def start(self, host: str = "127.0.0.1") -> str:
        import socket

        import uvicorn

        app = self._app()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        self.port = sock.getsockname()[1]
        config = uvicorn.Config(app, log_level="warning", lifespan="on", access_log=False)
        self._server = uvicorn.Server(config)
        self._task = asyncio.ensure_future(self._server.serve(sockets=[sock]))
        for _ in range(200):
            if self._server.started:
                break
            if self._task.done():
                self._task.result()  # raises what stopped it
            await asyncio.sleep(0.02)
        if not self._server.started:
            raise RuntimeError("the officer's MCP relay did not start")
        return self.url

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, 5.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001 (closing is best effort)
                self._task.cancel()
        self._server = self._task = None


class LoopThread:
    """One asyncio event loop in a thread of its own (the officer's CLI and its relay), so the
    runner's thread can wait on the relay's calls while the CLI runs."""

    def __init__(self, name: str = "officer"):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):
        """A concurrent.futures.Future of the coroutine run on this loop."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def run(self, coro, timeout: float | None = None):
        return self.submit(coro).result(timeout)

    def close(self) -> None:
        async def cancel_rest() -> None:
            rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in rest:
                t.cancel()
            await asyncio.gather(*rest, return_exceptions=True)

        if self.loop.is_running():
            try:
                self.submit(cancel_rest()).result(5)
            except Exception:  # noqa: BLE001 (closing is best effort)
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=10)
        if not self.loop.is_running():
            self.loop.close()
