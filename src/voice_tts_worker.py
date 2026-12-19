#!/usr/bin/env python3
"""Spacedive — Persistent Natural Neural TTS Worker (`voice_tts_worker.py`).

Supports:
- Gemini 2.5 Flash Preview TTS (`gemini:Zephyr`, `gemini:Aoede`, `gemini:Puck`, `gemini:Kore`)
  via persistent HTTPS keep-alive (`x-goog-api-key` header) reading `SPACEDIVE_TTS_API_KEY`
  / `GEMINI_API_KEY` (respecting `SPACEDIVE_GEMINI_CLEARED == "1"`).
- Microsoft Edge Neural TTS (`edge:en-US-AvaMultilingualNeural`, `edge:id-ID-GadisNeural`, etc.)
  with 12s timeout and automatic fallback if Gemini TTS is unavailable or rate-limited.

Reads JSON-lines from stdin:
  {"seq": 1, "text": "...", "voice": "gemini:Zephyr"}
Writes JSON-lines to stdout:
  {"ev": "tts_audio", "seq": 1, "mime": "audio/wav", "b64": "...", "voice": "gemini:Zephyr", "ms": 1420}
"""

from __future__ import annotations

import array
import asyncio
import base64
import http.client
from io import BytesIO
import json
import os
import re
import sys
import threading
import time
import wave

GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_TTS_MODEL = os.environ.get("SPACEDIVE_GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts").strip() or "gemini-2.5-flash-preview-tts"
DEFAULT_FALLBACK_EDGE_VOICE = "en-US-AvaMultilingualNeural"
DEFAULT_FALLBACK_EDGE_VOICE_ID = "id-ID-GadisNeural"
EDGE_TTS_TIMEOUT_S = 12.0
GEMINI_429_COOLDOWN_S = 60.0
MAX_TTS_CHARS = 420

_MIME_RATE_RE = re.compile(r"(?:^|;)\s*rate\s*=\s*(\d+)", re.IGNORECASE)
_ID_HINT_RE = re.compile(
    r"\b(?:sudah|belum|tidak|bisa|akan|sedang|selesai|dibuka|ditutup|diputar|halo|hai|siap|"
    r"maaf|tolong|silakan|terima\s+kasih|ya|nih|dong|banget|lagi|kalau|untuk|dengan|yang|dari|"
    r"pada|dalam|sekarang|tugasnya|layar|suara|volume|aplikasi|jendela)\b",
    re.IGNORECASE,
)
_HTTP_LOCK = threading.Lock()
_HTTP_CONN: http.client.HTTPSConnection | None = None
_GEMINI_COOLDOWN_UNTIL: float = 0.0
_EDGE_TTS_MISSING: bool = False


class _GeminiRateLimitError(RuntimeError):
    """Raised when Gemini TTS returns HTTP 429 so we trip the 60s circuit-breaker."""


def _pick_edge_fallback_voice(text: str) -> str:
    """Select Indonesian neural voice for Indonesian replies, else multilingual English."""
    if _ID_HINT_RE.search(text or ""):
        return DEFAULT_FALLBACK_EDGE_VOICE_ID
    return DEFAULT_FALLBACK_EDGE_VOICE


def _log_err(msg: str) -> None:
    try:
        sys.stderr.write(f"[voice_tts_worker] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _read_api_key() -> str:
    # Respect explicit key clearance from Spacedive Providers & Keys vault
    if os.environ.get("SPACEDIVE_GEMINI_CLEARED", "").strip() == "1":
        return ""
    for name in ("SPACEDIVE_TTS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    if os.name == "nt":
        try:
            import winreg

            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                sub = (
                    "Environment"
                    if root == winreg.HKEY_CURRENT_USER
                    else r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
                )
                try:
                    with winreg.OpenKey(root, sub) as k:
                        for name in ("SPACEDIVE_TTS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
                            try:
                                v, _ = winreg.QueryValueEx(k, name)
                                if isinstance(v, str) and v.strip():
                                    return v.strip()
                            except OSError:
                                pass
                except OSError:
                    pass
        except Exception:
            pass
    return ""


def _truncate_clean(text: str, limit: int = MAX_TTS_CHARS) -> str:
    """Truncate text cleanly at sentence or word boundaries (never mid-word)."""
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= limit:
        return s
    window = s[: limit + 1]
    min_sentence_idx = int(limit * 0.55)
    # Prefer sentence boundary (., !, ?) followed by space or end
    best_sent = -1
    for m in re.finditer(r"[\.!?](?:\s|$)", window):
        idx = m.start() + 1
        if min_sentence_idx <= idx <= limit:
            best_sent = idx
    if best_sent > 0:
        return window[:best_sent].strip()
    # Otherwise break at last whitespace boundary before limit
    sp = window.rfind(" ", 0, limit + 1)
    if sp >= int(limit * 0.4):
        return window[:sp].rstrip(" ,;:-")
    return s[:limit].strip()


def _parse_pcm_sample_rate(mime_type: str, default: int = 24000) -> int:
    m = _MIME_RATE_RE.search(mime_type or "")
    if not m:
        return default
    try:
        rate = int(m.group(1))
        if 8000 <= rate <= 96000:
            return rate
    except ValueError:
        pass
    return default


def _pcm_to_wav_bytes(pcm: bytes, sample_rate: int = 24000) -> bytes:
    even_len = len(pcm) & ~1
    samples = array.array("h")
    samples.frombytes(pcm[:even_len])
    n = len(samples)
    if n > 0:
        # Smooth 15ms fade-in + 35ms fade-out + 80ms digital silence tail to eliminate end-of-clip pops
        fade_in = min(max(1, int(sample_rate * 0.015)), n // 4)
        for i in range(fade_in):
            samples[i] = int(samples[i] * (i / fade_in))
        fade_out = min(max(1, int(sample_rate * 0.035)), n // 3)
        start_out = n - fade_out
        for i in range(fade_out):
            scale = (fade_out - 1 - i) / max(1, fade_out - 1)
            samples[start_out + i] = int(samples[start_out + i] * scale)
        tail_samples = max(1, int(sample_rate * 0.080))
        samples.extend([0] * tail_samples)
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def _gemini_post_json(path: str, payload_bytes: bytes, api_key: str, timeout: float = 22.0) -> tuple[int, bytes]:
    """Thread-safe persistent HTTPS keep-alive POST with automatic single reconnect."""
    global _HTTP_CONN
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
        "Connection": "keep-alive",
    }
    with _HTTP_LOCK:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                if _HTTP_CONN is None:
                    _HTTP_CONN = http.client.HTTPSConnection(GEMINI_HOST, timeout=timeout)
                _HTTP_CONN.request("POST", path, body=payload_bytes, headers=headers)
                resp = _HTTP_CONN.getresponse()
                body = resp.read()
                if resp.will_close:
                    try:
                        _HTTP_CONN.close()
                    except Exception:
                        pass
                    _HTTP_CONN = None
                return resp.status, body
            except (http.client.HTTPException, OSError, TimeoutError) as exc:
                last_exc = exc
                if _HTTP_CONN is not None:
                    try:
                        _HTTP_CONN.close()
                    except Exception:
                        pass
                    _HTTP_CONN = None
                if attempt == 0:
                    continue
        raise RuntimeError(f"Gemini TTS HTTPS failed: {last_exc}")


def _synth_gemini_sync(text: str, voice_name: str, api_key: str) -> tuple[str, bytes]:
    if not api_key:
        raise RuntimeError("No Gemini API key configured for TTS")
    payload = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice_name}
                }
            },
        },
    }
    path = f"/v1beta/models/{GEMINI_TTS_MODEL}:generateContent"
    status, body = _gemini_post_json(path, json.dumps(payload).encode("utf-8"), api_key, timeout=22.0)
    if status == 429:
        snippet = body.decode("utf-8", errors="replace")[:180].replace("\n", " ")
        raise _GeminiRateLimitError(f"Gemini TTS HTTP 429 (rate-limited): {snippet}")
    if status != 200:
        snippet = body.decode("utf-8", errors="replace")[:220].replace("\n", " ")
        raise RuntimeError(f"Gemini TTS HTTP {status}: {snippet}")
    data = json.loads(body.decode("utf-8"))
    candidates = data.get("candidates") or []
    parts = (candidates[0].get("content", {}).get("parts", []) if candidates and isinstance(candidates[0], dict) else [])
    inline = next((p.get("inlineData") for p in parts if isinstance(p, dict) and p.get("inlineData")), None)
    if not inline or not inline.get("data"):
        raise RuntimeError("Gemini TTS returned no inline audio")
    raw = base64.b64decode(inline["data"])
    raw_mime = str(inline.get("mimeType") or "")
    mime = raw_mime.split(";")[0].strip().lower()
    if raw.startswith(b"RIFF") or mime == "audio/wav":
        return "audio/wav", raw
    if mime in ("audio/mpeg", "audio/mp3", "audio/ogg", "audio/webm"):
        return mime, raw
    sample_rate = _parse_pcm_sample_rate(raw_mime, default=24000)
    return "audio/wav", _pcm_to_wav_bytes(raw, sample_rate=sample_rate)


async def _synth_edge_async(text: str, edge_voice: str) -> tuple[str, bytes]:
    global _EDGE_TTS_MISSING
    if _EDGE_TTS_MISSING:
        raise RuntimeError("edge_tts package not installed (install via `pip install edge-tts`)")
    try:
        import edge_tts
    except ImportError as exc:
        _EDGE_TTS_MISSING = True
        raise RuntimeError("edge_tts package not installed (install via `pip install edge-tts`)") from exc

    async def _run() -> bytes:
        comm = edge_tts.Communicate(text, voice=edge_voice)
        chunks: list[bytes] = []
        async for msg in comm.stream():
            if msg.get("type") == "audio" and msg.get("data"):
                chunks.append(msg["data"])
        return b"".join(chunks)

    raw = await asyncio.wait_for(_run(), timeout=EDGE_TTS_TIMEOUT_S)
    if not raw:
        raise RuntimeError(f"Edge TTS returned no audio for {edge_voice}")
    return "audio/mpeg", raw


async def synthesize(text: str, voice_spec: str) -> tuple[str, bytes, str]:
    global _GEMINI_COOLDOWN_UNTIL
    spec = (voice_spec or "gemini:Zephyr").strip()
    kind, _, name = spec.partition(":")
    kind = kind.lower().strip()
    name = name.strip()
    fb_edge_voice = _pick_edge_fallback_voice(text)

    if kind == "gemini":
        vname = name or "Zephyr"
        api_key = _read_api_key()
        now = time.monotonic()
        if api_key and now >= _GEMINI_COOLDOWN_UNTIL:
            try:
                mime, raw = await asyncio.to_thread(_synth_gemini_sync, text, vname, api_key)
                return mime, raw, f"gemini:{vname}"
            except _GeminiRateLimitError as exc:
                _GEMINI_COOLDOWN_UNTIL = time.monotonic() + GEMINI_429_COOLDOWN_S
                _log_err(f"{exc}; tripped {GEMINI_429_COOLDOWN_S:.0f}s cooldown -> fallback Edge ({fb_edge_voice})")
            except Exception as exc:
                _log_err(f"Gemini TTS failed ({exc}); falling back to Edge TTS ({fb_edge_voice})")
        elif now < _GEMINI_COOLDOWN_UNTIL:
            rem = round(_GEMINI_COOLDOWN_UNTIL - now, 1)
            _log_err(f"Gemini TTS in 429 cooldown ({rem}s remaining); routing directly to Edge ({fb_edge_voice})")

        mime, raw = await _synth_edge_async(text, fb_edge_voice)
        return mime, raw, f"edge:{fb_edge_voice}"

    if kind == "edge":
        ename = name or fb_edge_voice
        mime, raw = await _synth_edge_async(text, ename)
        return mime, raw, f"edge:{ename}"

    mime, raw = await _synth_edge_async(text, fb_edge_voice)
    return mime, raw, f"edge:{fb_edge_voice}"


async def main_async() -> int:
    if "--selftest" in sys.argv:
        print(f"TTS_WORKER_READY=True GEMINI_MODEL={GEMINI_TTS_MODEL} CLOUD_KEY={bool(_read_api_key())}")
        return 0

    sys.stdout.write(json.dumps({"ev": "tts_status", "ready": True, "model": GEMINI_TTS_MODEL}) + "\n")
    sys.stdout.flush()

    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        seq = 0
        try:
            req = json.loads(line)
            seq = int(req.get("seq", 0))
            text = _truncate_clean(str(req.get("text", "")), MAX_TTS_CHARS)
            voice = str(req.get("voice", "gemini:Zephyr")).strip()
            if not text:
                sys.stdout.write(json.dumps({"ev": "tts_audio", "seq": seq, "b64": "", "error": "empty"}) + "\n")
                sys.stdout.flush()
                continue
            t0 = time.perf_counter()
            mime, raw, used_voice = await synthesize(text, voice)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            out = {
                "ev": "tts_audio",
                "seq": seq,
                "mime": mime,
                "b64": base64.b64encode(raw).decode("ascii"),
                "voice": used_voice,
                "ms": ms,
            }
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
        except Exception as exc:
            _log_err(f"request failed (seq={seq}): {exc}")
            sys.stdout.write(
                json.dumps({"ev": "tts_audio", "seq": seq, "b64": "", "error": str(exc)}) + "\n"
            )
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
