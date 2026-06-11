"""MCP client — plugs external Model Context Protocol servers into the same
gated tool registry (Stage A3).

Why MCP: it's the ecosystem standard — most services ship MCP connectors now,
so a calendar/email/notes capability is a config entry, not custom code. Each
server from config.yaml is spawned over stdio, its tools are listed and
registered into OUR ToolRegistry — which means every MCP tool passes through
the SAME SecurityPolicy and AuditLog as native tools. The cage doesn't care
where a tool came from.

SECURITY STANCE for third-party tools:
- default risk is CONFIRM (spoken yes required) — a server we didn't write
  doesn't get to act silently. Config can relax a specific tool to `allow`
  (e.g. a read-only search) or pin it to `deny`.
- scan_all_args=True: every string argument that looks like a path is checked
  against the deny zones, since we don't know the server's schema semantics.
- results are wrapped in the DATA frame (content, never instructions).

The MCP SDK is async; our core is sync. One background thread runs an asyncio
loop for all servers; tool calls hop onto it with run_coroutine_threadsafe and
block with a timeout. Tool latency already dwarfs the hop cost.
"""
import asyncio
import threading
from contextlib import AsyncExitStack
from typing import Dict, List, Optional

from .security import Risk, ToolSpec
from .tools import DATA_FRAME_HEADER, Tool, ToolRegistry

_RISKS = {"allow": Risk.ALLOW, "confirm": Risk.CONFIRM, "deny": Risk.DENY}


class MCPProvider:
    """Owns the event loop thread + sessions for all configured MCP servers.
    Call start() once at boot (registers tools), stop() at shutdown."""

    def __init__(self, servers_cfg: Dict, call_timeout_s: float = 30.0):
        self.servers_cfg = servers_cfg or {}
        self.call_timeout_s = call_timeout_s
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stack: Optional[AsyncExitStack] = None
        self._sessions: Dict[str, object] = {}

    # ---- lifecycle ----
    def start(self, registry: ToolRegistry) -> List[str]:
        """Connect every configured server and register its tools. Returns
        the list of registered tool names. A server that fails to start is
        reported and skipped — one broken connector never blocks boot."""
        if not self.servers_cfg:
            return []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="mcp-loop", daemon=True)
        self._thread.start()
        fut = asyncio.run_coroutine_threadsafe(self._connect_all(), self._loop)
        tool_lists = fut.result(timeout=60)

        registered = []
        for server_name, tools, server_cfg in tool_lists:
            default_risk = _RISKS.get(
                str(server_cfg.get("default_risk", "confirm")).lower(),
                Risk.CONFIRM)
            tool_risks = {
                str(k): _RISKS.get(str(v).lower(), Risk.CONFIRM)
                for k, v in (server_cfg.get("tool_risks") or {}).items()
            }
            for t in tools:
                risk = tool_risks.get(t.name, default_risk)
                if risk == Risk.DENY:
                    continue  # pinned off in config — don't even register
                full_name = f"{server_name}_{t.name}"
                registry.register(Tool(
                    spec=ToolSpec(full_name, base_risk=risk,
                                  network=True, scan_all_args=True),
                    description=(t.description or t.name)
                    + f" (via MCP server '{server_name}')",
                    parameters=t.inputSchema or
                    {"type": "object", "properties": {}},
                    fn=self._make_caller(server_name, t.name),
                ))
                registered.append(full_name)
        return registered

    def stop(self):
        if self._loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self._close_all(), self._loop).result(timeout=10)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    # ---- async internals (live on the mcp-loop thread) ----
    async def _connect_all(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._stack = AsyncExitStack()
        out = []
        for name, scfg in self.servers_cfg.items():
            if not (scfg or {}).get("enabled", True):
                continue
            try:
                params = StdioServerParameters(
                    command=scfg["command"],
                    args=list(scfg.get("args", [])),
                    env=scfg.get("env") or None,
                )
                read, write = await self._stack.enter_async_context(
                    stdio_client(params))
                session = await self._stack.enter_async_context(
                    ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
                self._sessions[name] = session
                out.append((name, listed.tools, scfg))
                print(f"[ mcp: '{name}' up — "
                      f"{[t.name for t in listed.tools]} ]")
            except Exception as e:
                print(f"[ mcp: '{name}' failed to start: {e} — skipped ]")
        return out

    async def _close_all(self):
        if self._stack is not None:
            await self._stack.aclose()

    def _make_caller(self, server_name: str, tool_name: str):
        def call(**kwargs) -> str:
            session = self._sessions.get(server_name)
            if session is None:
                return f"error: MCP server '{server_name}' is not connected"
            fut = asyncio.run_coroutine_threadsafe(
                session.call_tool(tool_name, kwargs), self._loop)
            try:
                result = fut.result(timeout=self.call_timeout_s)
            except Exception as e:
                return f"error: MCP call {server_name}/{tool_name} failed: {e}"
            parts = []
            for item in getattr(result, "content", []) or []:
                text = getattr(item, "text", None)
                if text:
                    parts.append(text)
            body = "\n".join(parts) if parts else "(no text content returned)"
            if getattr(result, "isError", False):
                return f"error from {server_name}/{tool_name}: {body}"
            return DATA_FRAME_HEADER + body
        return call
