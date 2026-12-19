"""Google OAuth (Plan Ultra) provider for Spacedive via official Antigravity (`agy acp`) stdio JSON-RPC.

Runs the user's own authenticated `agy` CLI in locked-down ACP stdio mode
(`agy acp --stdio --sandbox --include-default-customizations=false --disable-telemetry`).

Security & architecture guarantees:
- Never reads, copies, or forwards Google OAuth tokens or credential files.
- Reuses one persistent `agy acp` subprocess per event loop with a background `stderr`
  drain task (preventing 64KB Windows pipe deadlocks) and deterministic sandbox dir
  (`~/.spacedive/agy_sandbox` — zero `%TEMP%` directory leaks).
- Pre-warms a pure-text base session and forks per-turn ephemeral sessions via
  `session/fork` (~30ms) to eliminate the ~4.0s cold first-turn stall and preserve
  KV prefix caching (with automatic fallback to `session/new` if fork is unavailable).
- Sends `session/cancel` and resets the subprocess on `asyncio.CancelledError` or
  timeout so unread JSON-RPC frames never corrupt subsequent turns.
- Streams inline JPEG screenshots (`type: "image"`) natively and yields text
  chunks live into Spacedive's LineParser and SafetyGate.
"""

from __future__ import annotations

import asyncio
import atexit
from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import sys
import weakref
from typing import Any, AsyncIterator, Sequence

from freefall.providers.base import Frame, Message, ProviderError, StreamTiming, ToolSpec

DEFAULT_MODEL = "gemini-4-hydrogen-low"
READ_TIMEOUT_S = 120.0
INIT_TIMEOUT_S = 25.0
SESSION_TIMEOUT_S = 25.0

ACP_PLANNER_PREAMBLE = (
    "You are acting strictly as Spacedive's vision-to-command planner.\n"
    "CRITICAL RULES:\n"
    "- Do NOT call any tools, shell commands, file readers, web searches, or MCP tools.\n"
    "- Do NOT explain your reasoning outside the requested format.\n"
    "- Output ONLY the exact response or Spacedive DSL command lines requested below.\n"
    "- WAJIB berbahasa Indonesia yang natural, ramah, dan ringkas pada setiap isi `say \"...\"`, `done \"...\"`, dan `answer \"...\"` (kecuali pengguna secara eksplisit meminta bahasa lain). Tetap gunakan verb DSL berbahasa Inggris (`click`, `press`, `type`, `open`, `say`, `done`, dll.).\n"
)

MINIMAL_THINKING_DIRECTIVE = (
    "- THINKING MODE = MINIMAL: Respond immediately with minimal internal reasoning, "
    "zero chain-of-thought preamble, and direct concise DSL commands.\n"
)


def _get_sandbox_dir() -> str:
    sandbox = Path.home() / ".spacedive" / "agy_sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)
    return str(sandbox)


def find_agy_bin() -> str | None:
    """Locate the installed `agy` CLI binary (preferring `.exe` on Windows)."""
    env_bin = os.environ.get("SPACEDIVE_AGY_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_absolute() and p.is_file():
            return str(p)

    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        cand = Path(local_app) / "agy" / "bin" / "agy.exe"
        if cand.is_file():
            return str(cand)

    fallback = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    if fallback.is_file():
        return str(fallback)

    if os.name == "nt":
        which_exe = shutil.which("agy.exe")
        if which_exe and Path(which_exe).is_file():
            return which_exe

    which_bin = shutil.which("agy")
    if which_bin and Path(which_bin).is_file():
        # If shutil.which returned a .cmd/.ps1 shim, prefer sibling agy.exe if present
        p = Path(which_bin)
        if os.name == "nt" and p.suffix.lower() != ".exe":
            sibling = p.with_suffix(".exe")
            if sibling.is_file():
                return str(sibling)
        return which_bin
    return None


def is_google_oauth_available() -> bool:
    """Return True if the `agy` CLI binary is installed locally."""
    return find_agy_bin() is not None


def _format_messages(messages: list[Message], *, minimal_thinking: bool = False) -> str:
    preamble = ACP_PLANNER_PREAMBLE + (MINIMAL_THINKING_DIRECTIVE if minimal_thinking else "")
    parts: list[str] = [preamble]
    system_blocks = [m.content.strip() for m in messages if m.role == "system" and m.content.strip()]
    if system_blocks:
        parts.append("=== SYSTEM INSTRUCTIONS ===\n" + "\n\n".join(system_blocks))

    conv_lines: list[str] = []
    for m in messages:
        if m.role == "system":
            continue
        role_label = "ASSISTANT" if m.role == "assistant" else "USER"
        conv_lines.append(f"[{role_label}]\n{m.content}")
    if conv_lines:
        parts.append("=== CONVERSATION ===\n" + "\n\n".join(conv_lines))

    return "\n\n".join(parts)


class _AgyAcpClient:
    """Persistent `agy acp --stdio` process shared per asyncio event loop."""

    def __init__(self, agy_bin: str) -> None:
        self.agy_bin = agy_bin
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: list[str] = []
        self._lock = asyncio.Lock()
        self._req_id = 0
        self._initialized = False
        self._sandbox_dir = _get_sandbox_dir()

        # Pre-warmed text-only base session for fast `session/fork` (~30ms) + KV cache reuse
        self._base_session_id: str | None = None
        self._base_model_id: str | None = None
        self._supports_fork: bool = True
        # Cache unsupported `-minimal` model IDs -> resolved fallback model (avoids +44ms double-RPC)
        self._model_alias_cache: dict[str, str] = {}

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        """Continuously drain stderr so the 64KB Windows pipe buffer never deadlocks `agy acp`."""
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                txt = line.decode("utf-8", errors="replace").strip()
                if txt:
                    self._stderr_tail.append(txt[:240])
                    if len(self._stderr_tail) > 12:
                        self._stderr_tail.pop(0)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.returncode is None and self._initialized:
            return
        await self.close()

        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self.agy_bin,
                "acp",
                "--stdio",
                "--sandbox",
                "--include-default-customizations=false",
                "--disable-telemetry",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._sandbox_dir,
                limit=16 * 1024 * 1024,
                creationflags=creationflags,
            )
        except Exception as exc:
            raise ProviderError(f"Failed to start agy ACP server ({self.agy_bin}): {exc}") from exc

        self._stderr_tail.clear()
        if self._proc.stderr is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc.stderr))

        init_id = self._next_id()
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            }
        )
        resp = await self._read_until_id(init_id, timeout=INIT_TIMEOUT_S)
        if "error" in resp:
            err_msg = resp["error"].get("message", str(resp["error"]))
            await self.close()
            raise ProviderError(f"agy ACP initialize failed: {err_msg}")

        caps = (resp.get("result") or {}).get("agentCapabilities") or {}
        sess_caps = caps.get("sessionCapabilities") or caps.get("session_capabilities") or {}
        self._supports_fork = "fork" in sess_caps
        self._initialized = True

    async def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise ProviderError("agy ACP process is not running")
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        proc.stdin.write(line)
        await proc.stdin.drain()

    async def _readline(self, timeout: float) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise ProviderError("agy ACP stdout unavailable")
        while True:
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise ProviderError(f"agy ACP timed out after {timeout:.0f}s") from exc
            if not raw:
                stderr_hint = " | ".join(self._stderr_tail[-4:])
                raise ProviderError(
                    f"agy ACP exited unexpectedly (code={proc.returncode})"
                    + (f": {stderr_hint}" if stderr_hint else "")
                )
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict):
                return msg

    async def _handle_server_request(self, msg: dict[str, Any]) -> None:
        """Deny any tool permission request so ACP stays pure text-DSL."""
        method = msg.get("method")
        req_id = msg.get("id")
        if req_id is None:
            return
        if method == "session/request_permission":
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"outcome": {"outcome": "cancelled"}},
                }
            )
        else:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not supported by Spacedive: {method}"},
                }
            )

    async def _read_until_id(self, target_id: int, timeout: float) -> dict[str, Any]:
        while True:
            msg = await self._readline(timeout)
            if "method" in msg and "id" in msg:
                await self._handle_server_request(msg)
                continue
            if msg.get("id") == target_id:
                return msg

    async def _set_session_model(self, session_id: str, model: str) -> str:
        """Switch session model with cached `-minimal` -> `-low` fallback (zero repeat double-RPC)."""
        if not model:
            return ""
        requested = self._model_alias_cache.get(model, model)
        minimal_mode = bool(model.lower().endswith("-minimal"))

        set_id = self._next_id()
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": set_id,
                "method": "session/set_model",
                "params": {"sessionId": session_id, "modelId": requested},
            }
        )
        set_resp = await self._read_until_id(set_id, timeout=SESSION_TIMEOUT_S)
        if "error" not in set_resp:
            return requested

        err_msg = set_resp["error"].get("message", str(set_resp["error"]))
        if minimal_mode and requested == model and "unknown model" in err_msg.lower():
            fallback_model = model[:-8] + "-low"
            fb_id = self._next_id()
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": fb_id,
                    "method": "session/set_model",
                    "params": {"sessionId": session_id, "modelId": fallback_model},
                }
            )
            fb_resp = await self._read_until_id(fb_id, timeout=SESSION_TIMEOUT_S)
            if "error" in fb_resp:
                fb_err = fb_resp["error"].get("message", str(fb_resp["error"]))
                raise ProviderError(f"agy ACP set_model({fallback_model!r}) failed: {fb_err}")
            # Cache unsupported `-minimal` alias so subsequent turns skip the failing RPC
            self._model_alias_cache[model] = fallback_model
            return fallback_model

        raise ProviderError(f"agy ACP set_model({requested!r}) failed: {err_msg}")

    async def _create_fresh_session(self) -> tuple[str, str]:
        new_id = self._next_id()
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": new_id,
                "method": "session/new",
                "params": {"cwd": self._sandbox_dir, "mcpServers": []},
            }
        )
        new_resp = await self._read_until_id(new_id, timeout=SESSION_TIMEOUT_S)
        if "error" in new_resp:
            err_msg = new_resp["error"].get("message", str(new_resp["error"]))
            if "auth" in err_msg.lower() or "login" in err_msg.lower() or "401" in err_msg:
                raise ProviderError(
                    "Google OAuth belum login di agy CLI. Jalankan `agy login` di terminal lalu coba lagi."
                )
            raise ProviderError(f"agy ACP session/new failed: {err_msg}")

        res = new_resp.get("result") or {}
        session_id = str(res.get("sessionId") or "")
        if not session_id:
            raise ProviderError("agy ACP session/new returned no sessionId")
        cur_model = str((res.get("models") or {}).get("currentModelId") or "")
        return session_id, cur_model

    async def _ensure_base_session_unlocked(self, model: str = "") -> str:
        """Ensure a pure-text base session exists for fast `session/fork`."""
        if self._base_session_id:
            if model:
                resolved = self._model_alias_cache.get(model, model)
                if self._base_model_id != resolved:
                    self._base_model_id = await self._set_session_model(self._base_session_id, model)
            return self._base_session_id

        sid, cur_model = await self._create_fresh_session()
        if model:
            resolved = self._model_alias_cache.get(model, model)
            if cur_model != resolved:
                cur_model = await self._set_session_model(sid, model)
        self._base_session_id = sid
        self._base_model_id = cur_model
        return sid

    async def _acquire_turn_session_unlocked(self, model: str) -> tuple[str, str]:
        """Acquire a clean ephemeral session for one turn (via `session/fork` when available, else `session/new`)."""
        if self._supports_fork:
            try:
                base_sid = await self._ensure_base_session_unlocked(model)
                fork_id = self._next_id()
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": fork_id,
                        "method": "session/fork",
                        "params": {"sessionId": base_sid, "cwd": self._sandbox_dir},
                    }
                )
                fork_resp = await self._read_until_id(fork_id, timeout=SESSION_TIMEOUT_S)
                if "error" not in fork_resp:
                    res = fork_resp.get("result") or {}
                    fsid = str(res.get("sessionId") or "")
                    cur_model = str((res.get("models") or {}).get("currentModelId") or self._base_model_id or "")
                    if fsid:
                        return fsid, cur_model
                else:
                    # Fork unsupported or base session expired -> reset base and fall back
                    err_code = (fork_resp.get("error") or {}).get("code")
                    if err_code == -32601:
                        self._supports_fork = False
                    self._base_session_id = None
                    self._base_model_id = None
            except ProviderError:
                raise
            except Exception:
                self._base_session_id = None
                self._base_model_id = None

        return await self._create_fresh_session()

    async def prewarm(self, model: str = "") -> bool:
        """Non-blocking startup pre-warm: boots `agy acp` + 1 pure-text base session."""
        async with self._lock:
            try:
                await self._ensure_started()
                await self._ensure_base_session_unlocked(model)
                return True
            except Exception:
                return False

    async def stream_turn(
        self,
        model: str,
        messages: list[Message],
        images: Sequence[Frame],
        timing: StreamTiming,
    ) -> AsyncIterator[str]:
        async with self._lock:
            await self._ensure_started()
            session_id, cur_model = await self._acquire_turn_session_unlocked(model)
            minimal_mode = bool(model and model.lower().endswith("-minimal"))
            stream_corrupted = False

            try:
                # Switch model only if forked/new session isn't already on the resolved target model
                resolved_target = self._model_alias_cache.get(model, model) if model else ""
                if model and cur_model != resolved_target:
                    await self._set_session_model(session_id, model)

                # Build multimodal prompt (images + formatted messages)
                prompt_blocks: list[dict[str, Any]] = []
                for frame in images:
                    prompt_blocks.append(
                        {
                            "type": "image",
                            "data": frame.b64(),
                            "mimeType": frame.mime,
                        }
                    )
                prompt_blocks.append(
                    {"type": "text", "text": _format_messages(messages, minimal_thinking=minimal_mode)}
                )

                prompt_id = self._next_id()
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": prompt_id,
                        "method": "session/prompt",
                        "params": {
                            "sessionId": session_id,
                            "prompt": prompt_blocks,
                        },
                    }
                )

                # Stream text chunks until prompt response arrives
                while True:
                    msg = await self._readline(timeout=READ_TIMEOUT_S)
                    if "method" in msg and "id" in msg:
                        await self._handle_server_request(msg)
                        continue
                    if msg.get("method") == "session/update":
                        params = msg.get("params") or {}
                        if params.get("sessionId") != session_id:
                            continue
                        update = params.get("update") or {}
                        if update.get("sessionUpdate") == "agent_message_chunk":
                            content = update.get("content") or {}
                            if content.get("type") == "text":
                                chunk = content.get("text") or ""
                                if chunk:
                                    timing.mark_token()
                                    yield chunk
                        continue
                    if msg.get("id") == prompt_id:
                        if "error" in msg:
                            err_msg = msg["error"].get("message", str(msg["error"]))
                            raise ProviderError(f"agy ACP prompt error: {err_msg}")
                        usage = (msg.get("result") or {}).get("usage") or {}
                        if isinstance(usage, dict):
                            if "inputTokens" in usage:
                                timing.input_tokens = usage.get("inputTokens")
                            if "outputTokens" in usage:
                                timing.output_tokens = usage.get("outputTokens")
                        timing.mark_done()
                        return
            except BaseException as exc:
                # On CancelledError, GeneratorExit, Timeout, or mid-stream error, send session/cancel
                # and mark subprocess corrupted so unread frames never poison subsequent turns!
                stream_corrupted = True
                if not isinstance(exc, GeneratorExit):
                    with suppress(Exception):
                        await asyncio.shield(
                            self._send(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "session/cancel",
                                    "params": {"sessionId": session_id},
                                }
                            )
                        )
                raise
            finally:
                if stream_corrupted:
                    # Reset process cleanly so unread in-flight frames never desync stdout
                    try:
                        await asyncio.shield(self.close())
                    except BaseException:
                        self.close_sync()
                else:
                    # Close ephemeral turn session cleanly (keep base session warm)
                    with suppress(Exception):
                        close_id = self._next_id()
                        await self._send(
                            {
                                "jsonrpc": "2.0",
                                "id": close_id,
                                "method": "session/close",
                                "params": {"sessionId": session_id},
                            }
                        )
                        await self._read_until_id(close_id, timeout=5.0)

    async def close(self) -> None:
        self._initialized = False
        self._base_session_id = None
        self._base_model_id = None
        st = self._stderr_task
        self._stderr_task = None
        if st is not None and not st.done():
            st.cancel()
            with suppress(BaseException):
                await st
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            with suppress(Exception):
                proc.terminate()
            with suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            if proc.returncode is None:
                with suppress(Exception):
                    proc.kill()

    def close_sync(self) -> None:
        self._initialized = False
        self._base_session_id = None
        self._base_model_id = None
        st = self._stderr_task
        self._stderr_task = None
        if st is not None and not st.done():
            with suppress(Exception):
                st.cancel()
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.returncode is None:
                with suppress(Exception):
                    proc.terminate()
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                with suppress(Exception):
                    transport.close()


_LOOP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _AgyAcpClient]]" = (
    weakref.WeakKeyDictionary()
)
_ALL_CLIENTS: list[_AgyAcpClient] = []


def _cleanup_all_clients() -> None:
    for client in list(_ALL_CLIENTS):
        client.close_sync()
    _ALL_CLIENTS.clear()


atexit.register(_cleanup_all_clients)


def _get_client(agy_bin: str) -> _AgyAcpClient:
    loop = asyncio.get_running_loop()
    by_bin = _LOOP_CLIENTS.get(loop)
    if by_bin is None:
        by_bin = {}
        _LOOP_CLIENTS[loop] = by_bin
    client = by_bin.get(agy_bin)
    if client is None:
        client = _AgyAcpClient(agy_bin)
        by_bin[agy_bin] = client
        _ALL_CLIENTS.append(client)
    return client


async def prewarm_async(model: str = DEFAULT_MODEL) -> bool:
    """Pre-warm persistent `agy acp` process + pure-text base session at bridge startup."""
    agy_bin = find_agy_bin()
    if not agy_bin:
        return False
    client = _get_client(agy_bin)
    return await client.prewarm(model=model)


class GoogleOAuthAcpProvider:
    """Spacedive Provider backed by the user's Google OAuth Plan Ultra via `agy acp`."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "norm1000"

    def __init__(self, model: str, agy_bin: str | None = None) -> None:
        self.model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        self.name = f"google-oauth:{self.model}"
        self._agy_bin = agy_bin or find_agy_bin()
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self._agy_bin:
            raise ProviderError(
                "Antigravity CLI (`agy`) tidak ditemukan. Pastikan `agy` terpasang dan sudah login (`agy login`)."
            )
        self.timing = StreamTiming()
        client = _get_client(self._agy_bin)
        async for chunk in client.stream_turn(self.model, messages, images, self.timing):
            yield chunk


def create(model: str, config: Any = None) -> GoogleOAuthAcpProvider:
    return GoogleOAuthAcpProvider(model)
