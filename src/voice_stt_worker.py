#!/usr/bin/env python3
"""
Spacedive — Zero-Idle On-Demand Speech-to-Text Worker (`voice_stt_worker.py`).

Design invariants:
- Cloud Gemini STT (`gemini-3.5-flash-lite` -> `gemini-2.5-flash` fallback) runs with
  zero ML dependencies (stdlib `wave` + `array` + persistent `http.client` keep-alive)
  so Freefall Python 3.12 works out of the box even without `numpy` or local models.
- Silero VAD v6 ONNX (`silero_vad_v6.onnx`, auto-discovered when `onnxruntime` is
  installed) gates speech before Cloud or Local inference to eliminate `"00:00"` and
  room-noise hallucinations; falls back cleanly to RMS + peak energy gating otherwise.
- Local `sherpa-onnx-whisper-tiny` is lazy-loaded only when needed (offline / no key /
  cloud fallback) and NEVER blocks partials with an 890ms cold-load when a cloud key
  is configured.
- Respects `SPACEDIVE_GEMINI_CLEARED == "1"` so cleared vault keys are never
  resurrected from Windows Registry.
- Always echoes `seq`, `gen`, and `final` on stdout JSON (including on errors) so
  `main.js` always unlinks `%TEMP%\\spacedive_ptt_*.wav` cleanly.
"""

from __future__ import annotations

import array
import base64
import http.client
import importlib.util
import json
import math
import os
import re
import sys
import time
import wave
from typing import Any

DEFAULT_MODEL_ROOT = (
    r"D:\VoiceStudio\runtime\VoiceStudio\models"
    r"\models--csukuangfj--sherpa-onnx-whisper-tiny\snapshots"
)
DEFAULT_SILERO_VAD_FALLBACK = (
    r"D:\VoiceStudio\runtime\VoiceStudio\project\.venv"
    r"\Lib\site-packages\faster_whisper\assets\silero_vad_v6.onnx"
)

GEMINI_HOST = "generativelanguage.googleapis.com"
GEMINI_PRIMARY_MODEL = os.environ.get("SPACEDIVE_GEMINI_STT_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
GEMINI_FALLBACK_MODEL = os.environ.get("SPACEDIVE_GEMINI_STT_FALLBACK_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

GEMINI_STT_PROMPT = (
    "Transkripsikan ucapan manusia pada audio ini secara persis kata demi kata dalam bahasa aslinya "
    "(Bahasa Indonesia / Inggris / istilah teknis komputer). "
    "Kosakata domain yang sering muncul: Spacedive, TradingView, CapCut, Figma, Spotify, Chrome, "
    "VS Code, Visual Studio Code, Paint, Desktop 2, Supply, Demand, Volume, Brightness, Dark Mode, "
    "Dry-run, Drive, Background, Guide, DevTools, Gemini, API key, DPAPI, vault, npm run dev. "
    "Jika hanya noise ruangan, klik mikrofon, napas, atau hening tanpa ucapan jelas, balas kosong. "
    "Balas HANYA teks transkrip tanpa timestamp, tanda kutip, atau penjelasan."
)

# Timestamp-only hallucinations (e.g. Gemini emitting "00:00" on room noise)
_TIMESTAMP_ONLY_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?$")
# Pure punctuation / whitespace / ellipsis
_PUNCT_ONLY_RE = re.compile(r"^[\s\.,!?\-:;\[\]\(\)\"\'\u2026~_*]+$")
# Bracketed non-speech tags or truncated unclosed brackets like "[Spring] [Spring] [S"
_BRACKET_ONLY_RE = re.compile(r"^(?:\[[^\]]*(?:\]|$)|\([^\)]*(?:\)|$)|\s)+$")
# Known Whisper/YouTube filler hallucinations (intentionally DOES NOT block real "terima kasih" / "thank you")
_KNOWN_FILLER_RE = re.compile(
    r"^(?:"
    r"terima kasih (?:telah|sudah) menonton\.?|"
    r"selamat menonton\.?|"
    r"jangan lupa (?:like|subscribe|komen).*|"
    r"thanks? for watching\.?|"
    r"thank you for watching\.?|"
    r"please subscribe\.?|"
    r"subtitles? by.*|"
    r"transcribed by.*|"
    r"amara\.org|"
    r"mbc\s*뉴스.*|"
    r"you\.?"
    r")$",
    re.IGNORECASE,
)
# Repeated multi-word phrase loop (e.g. "Switch to Dryron mode ... Switch to Dryron mode ...")
_PHRASE_LOOP_RE = re.compile(r"\b((?:\w+\s+){2,10}\w+)(?:[\s,\.!]+\1\b)+", re.IGNORECASE)
# Single word repeated 4+ times consecutively (e.g. "ya ya ya ya")
_WORD_SPAM_RE = re.compile(r"^(?:(\w+)(?:[\s,\.!]+\1){3,})[\s\.,!?]*$", re.IGNORECASE)

_RECOGNIZER: Any = None
_RECOGNIZER_LAST_FAIL_TS: float = 0.0
_RECOGNIZER_RETRY_COOLDOWN_S: float = 30.0

_VAD_SESSION: Any = None
_VAD_UNAVAILABLE: bool = False
_VAD_LAST_FAIL_TS: float = 0.0

_HTTP_CONN: http.client.HTTPSConnection | None = None


def _log_err(msg: str) -> None:
    try:
        sys.stderr.write(f"[voice_stt_worker] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _get_model_root() -> str:
    env_root = os.environ.get("SPACEDIVE_STT_MODEL_ROOT", "").strip()
    return env_root if env_root else DEFAULT_MODEL_ROOT


def find_snapshot_dir() -> str:
    root = _get_model_root()
    if not os.path.isdir(root):
        return ""
    if os.path.isfile(os.path.join(root, "tiny-encoder.int8.onnx")):
        return root
    try:
        for entry in sorted(os.listdir(root)):
            cand = os.path.join(root, entry)
            if os.path.isfile(os.path.join(cand, "tiny-encoder.int8.onnx")):
                return cand
    except OSError:
        return ""
    return ""


def has_model_files() -> bool:
    sdir = find_snapshot_dir()
    if not sdir:
        return False
    return (
        os.path.isfile(os.path.join(sdir, "tiny-encoder.int8.onnx"))
        and os.path.isfile(os.path.join(sdir, "tiny-decoder.int8.onnx"))
        and os.path.isfile(os.path.join(sdir, "tiny-tokens.txt"))
    )


def find_silero_vad_onnx() -> str:
    env_path = os.environ.get("SPACEDIVE_SILERO_VAD_ONNX", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    try:
        spec = importlib.util.find_spec("faster_whisper")
        if spec and spec.submodule_search_locations:
            for loc in spec.submodule_search_locations:
                for fn in ("silero_vad_v6.onnx", "silero_vad.onnx"):
                    cand = os.path.join(loc, "assets", fn)
                    if os.path.isfile(cand):
                        return cand
    except Exception:
        pass
    if os.path.isfile(DEFAULT_SILERO_VAD_FALLBACK):
        return DEFAULT_SILERO_VAD_FALLBACK
    return ""


def _read_stt_api_key() -> str:
    # Respect explicit key clearance from Spacedive Providers & Keys vault
    if os.environ.get("SPACEDIVE_GEMINI_CLEARED", "").strip() == "1":
        return ""
    for name in ("SPACEDIVE_TTS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = os.environ.get(name, "").strip()
        if v:
            return v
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
                                val, _ = winreg.QueryValueEx(k, name)
                                if isinstance(val, str) and val.strip():
                                    return val.strip()
                            except OSError:
                                pass
                except OSError:
                    pass
        except Exception:
            pass
    return ""


def _read_wav_once(wav_path: str) -> tuple[bytes, int, array.array] | None:
    """Read WAV file once into (raw_wav_bytes, sample_rate, mono_int16_array) using stdlib only."""
    if not wav_path or not os.path.isfile(wav_path):
        return None
    try:
        with open(wav_path, "rb") as f:
            wav_bytes = f.read()
        if len(wav_bytes) < 44:
            return None
        from io import BytesIO

        with wave.open(BytesIO(wav_bytes), "rb") as wf:
            rate = int(wf.getframerate())
            nchannels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
            nframes = int(wf.getnframes())
            if rate <= 0 or nchannels <= 0 or sampwidth != 2 or nframes <= 0:
                return None
            raw_pcm = wf.readframes(nframes)
    except Exception as exc:
        _log_err(f"wav read failed ({wav_path}): {exc}")
        return None

    even_len = len(raw_pcm) & ~1
    samples = array.array("h")
    samples.frombytes(raw_pcm[:even_len])
    if sys.byteorder != "little":
        samples.byteswap()
    if nchannels > 1:
        # Downmix interleaved channels to mono
        total_frames = len(samples) // nchannels
        mono = array.array("h", [0] * total_frames)
        for i in range(total_frames):
            base = i * nchannels
            acc = 0
            for c in range(nchannels):
                acc += samples[base + c]
            mono[i] = acc // nchannels
        samples = mono
    return wav_bytes, rate, samples


def has_silero_vad() -> bool:
    return bool(find_silero_vad_onnx()) and importlib.util.find_spec("onnxruntime") is not None


def _energy_has_speech(samples: array.array, rate: int) -> bool:
    """Zero-dependency RMS + peak + adaptive-floor speech gate (rejects steady hum & clicks)."""
    n = len(samples)
    if n < int(rate * 0.18):
        return False
    # Inspect in 20ms frames to distinguish modulated speech from steady hum or 1-sample clicks
    frame_len = max(1, int(rate * 0.02))
    frame_rms_list: list[float] = []
    frame_peak_list: list[float] = []
    max_abs = 0
    total_sq = 0.0
    for start in range(0, n, frame_len):
        end = min(n, start + frame_len)
        frame = samples[start:end]
        if not frame:
            continue
        f_sq = 0.0
        f_max = 0
        for s in frame:
            a = -s if s < 0 else s
            if a > f_max:
                f_max = a
            f_sq += s * s
        if f_max > max_abs:
            max_abs = f_max
        total_sq += f_sq
        frame_rms_list.append(math.sqrt(f_sq / len(frame)) / 32768.0)
        frame_peak_list.append(f_max / 32768.0)

    if not frame_rms_list:
        return False
    peak = max_abs / 32768.0
    overall_rms = math.sqrt(total_sq / n) / 32768.0
    if peak < 0.020 or overall_rms < 0.005:
        return False

    # Estimate clip ambient floor from 20th-percentile frame RMS
    sorted_rms = sorted(frame_rms_list)
    floor_rms = sorted_rms[max(0, int(len(sorted_rms) * 0.20))]
    # Speech frames must exceed both absolute minimum (0.012) and adaptive floor (floor * 2.1)
    speech_thresh = max(0.012, floor_rms * 2.1)
    active_frames = sum(
        1
        for r, p in zip(frame_rms_list, frame_peak_list)
        if r >= speech_thresh and p >= 0.025
    )
    if active_frames >= 4:
        return True
    # Allow loud continuous utterances where even 20th-percentile is speech
    if overall_rms >= 0.032 and peak >= 0.065 and sum(1 for r in frame_rms_list if r >= 0.025) >= 4:
        return True
    return False


def _get_or_load_vad_session() -> Any:
    global _VAD_SESSION, _VAD_UNAVAILABLE, _VAD_LAST_FAIL_TS
    if _VAD_SESSION is not None:
        return _VAD_SESSION
    if _VAD_UNAVAILABLE:
        return None
    if _VAD_LAST_FAIL_TS and (time.monotonic() - _VAD_LAST_FAIL_TS) < _RECOGNIZER_RETRY_COOLDOWN_S:
        return None
    vad_path = find_silero_vad_onnx()
    if not vad_path:
        _VAD_UNAVAILABLE = True
        return None
    try:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4
        _VAD_SESSION = ort.InferenceSession(
            vad_path,
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        return _VAD_SESSION
    except ImportError:
        _VAD_UNAVAILABLE = True
        return None
    except Exception as exc:
        _VAD_LAST_FAIL_TS = time.monotonic()
        _log_err(f"silero_vad load failed: {exc}")
        return None


def _silero_vad_has_speech(samples: array.array, rate: int) -> bool | None:
    """Run Silero VAD v6 ONNX on mono int16 samples. Returns None if unavailable."""
    sess = _get_or_load_vad_session()
    if sess is None:
        return None
    try:
        import numpy as np

        pcm = np.frombuffer(samples, dtype=np.int16).astype(np.float32) / 32768.0
        if pcm.size == 0:
            return False
        if rate != 16000:
            new_len = max(1, int(round(pcm.size * (16000.0 / float(rate)))))
            xp = np.linspace(0.0, 1.0, num=pcm.size, dtype=np.float32)
            x = np.linspace(0.0, 1.0, num=new_len, dtype=np.float32)
            pcm = np.interp(x, xp, pcm).astype(np.float32)
        if pcm.size < int(16000 * 0.16):
            return False

        num_samples = 512
        context_size = 64
        rem = pcm.size % num_samples
        if rem:
            pcm = np.pad(pcm, (0, num_samples - rem), mode="constant")

        batched = pcm.reshape(-1, num_samples)
        context = batched[..., -context_size:].copy()
        context[-1] = 0.0
        context = np.roll(context, 1, axis=0)
        inp = np.concatenate([context, batched], axis=1).reshape(-1, num_samples + context_size)

        h = np.zeros((1, 1, 128), dtype=np.float32)
        c = np.zeros((1, 1, 128), dtype=np.float32)
        out, _, _ = sess.run(None, {"input": inp, "h": h, "c": c})
        probs = np.asarray(out, dtype=np.float32).reshape(-1)
        if probs.size == 0:
            return False
        max_p = float(np.max(probs))
        n_active = int(np.sum(probs >= 0.35))
        return (max_p >= 0.45 and n_active >= 2) or (max_p >= 0.65 and n_active >= 1)
    except Exception as exc:
        _log_err(f"silero_vad inference error (falling back to energy gate): {exc}")
        return None


def _wav_has_speech(wav_path: str, *, decoded: tuple[bytes, int, array.array] | None = None) -> bool:
    info = decoded if decoded is not None else _read_wav_once(wav_path)
    if info is None:
        return False
    _, rate, samples = info
    if len(samples) < int(rate * 0.18):
        return False
    vad_ok = _silero_vad_has_speech(samples, rate)
    if vad_ok is not None:
        return vad_ok
    return _energy_has_speech(samples, rate)


def get_or_load_recognizer() -> Any:
    global _RECOGNIZER, _RECOGNIZER_LAST_FAIL_TS
    if _RECOGNIZER is not None:
        return _RECOGNIZER
    if _RECOGNIZER_LAST_FAIL_TS and (time.monotonic() - _RECOGNIZER_LAST_FAIL_TS) < _RECOGNIZER_RETRY_COOLDOWN_S:
        return None
    sdir = find_snapshot_dir()
    if not sdir:
        return None
    try:
        import sherpa_onnx  # Lazy import: avoids ~339 MB peak RSS until actually needed

        lang = os.environ.get("SPACEDIVE_STT_LANG", "id").strip()
        _RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=os.path.join(sdir, "tiny-encoder.int8.onnx"),
            decoder=os.path.join(sdir, "tiny-decoder.int8.onnx"),
            tokens=os.path.join(sdir, "tiny-tokens.txt"),
            language=lang,
            task="transcribe",
            num_threads=4,
        )
        _RECOGNIZER_LAST_FAIL_TS = 0.0
    except Exception as exc:
        _RECOGNIZER = None
        _RECOGNIZER_LAST_FAIL_TS = time.monotonic()
        _log_err(f"sherpa_onnx whisper-tiny load failed: {exc}")
    return _RECOGNIZER


def _clean_and_filter_transcript(raw_txt: str) -> str:
    txt = re.sub(r"\s+", " ", (raw_txt or "")).strip().strip('"\' ')
    if not txt:
        return ""
    if _TIMESTAMP_ONLY_RE.match(txt):
        return ""
    if _PUNCT_ONLY_RE.match(txt):
        return ""
    if _BRACKET_ONLY_RE.match(txt):
        return ""
    if _KNOWN_FILLER_RE.match(txt):
        return ""
    if _WORD_SPAM_RE.match(txt):
        return ""
    # Collapse Whisper multi-word repetition loops (keep first occurrence)
    txt = _PHRASE_LOOP_RE.sub(r"\1", txt).strip()
    # Strip trailing unclosed bracket fragments (e.g. "Halo [S")
    txt = re.sub(r"\s*[\[\(][^\[\]\(\)]*$", "", txt).strip()
    if not txt or _PUNCT_ONLY_RE.match(txt) or _TIMESTAMP_ONLY_RE.match(txt):
        return ""
    return txt


def _gemini_post_json(path: str, payload_bytes: bytes, api_key: str, timeout: float = 12.0) -> tuple[int, bytes]:
    """Persistent HTTPS keep-alive POST with automatic single reconnect."""
    global _HTTP_CONN
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
        "Connection": "keep-alive",
    }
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
    raise RuntimeError(f"Gemini HTTPS request failed: {last_exc}")


def _build_gemini_stt_payload(wav_b64: str, model_id: str) -> bytes:
    gen_cfg: dict[str, Any] = {
        "temperature": 0.0,
        "maxOutputTokens": 256,
    }
    if "2.5" in model_id:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
    elif "3." in model_id or "3-" in model_id:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": "audio/wav", "data": wav_b64}},
                    {"text": GEMINI_STT_PROMPT},
                ],
            }
        ],
        "generationConfig": gen_cfg,
    }
    return json.dumps(payload).encode("utf-8")


def transcribe_wav_gemini(wav_bytes: bytes, api_key: str) -> tuple[str, str, str]:
    """Return (text, engine_name, error_msg). Never logs or returns api_key."""
    if not api_key or not wav_bytes:
        return "", "none", "no_api_key"
    wav_b64 = base64.b64encode(wav_bytes).decode("ascii")
    models_to_try = [GEMINI_PRIMARY_MODEL]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_PRIMARY_MODEL:
        models_to_try.append(GEMINI_FALLBACK_MODEL)

    errors: list[str] = []
    for model_id in models_to_try:
        path = f"/v1beta/models/{model_id}:generateContent"
        payload_bytes = _build_gemini_stt_payload(wav_b64, model_id)
        try:
            status, body = _gemini_post_json(path, payload_bytes, api_key, timeout=12.0)
            if status != 200:
                snippet = body.decode("utf-8", errors="replace")[:220].replace("\n", " ")
                err = f"{model_id} HTTP {status}: {snippet}"
                _log_err(err)
                errors.append(err)
                continue
            data = json.loads(body.decode("utf-8"))
            candidates = data.get("candidates") or []
            parts = (candidates[0].get("content", {}).get("parts", []) if candidates and isinstance(candidates[0], dict) else [])
            raw_txt = "".join(
                str(p.get("text", ""))
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            )
            txt = _clean_and_filter_transcript(raw_txt)
            return txt, f"gemini:{model_id}", ""
        except Exception as exc:
            err = f"{model_id} error: {exc}"
            _log_err(err)
            errors.append(err)
    return "", "gemini:failed", " | ".join(errors)


def _transcribe_local_samples(samples: array.array, rate: int) -> tuple[str, str, str]:
    rec = get_or_load_recognizer()
    if rec is None:
        return "", "local:unavailable", "Local whisper-tiny model unavailable"
    try:
        import numpy as np

        pcm = np.frombuffer(samples, dtype=np.int16).astype(np.float32) / 32768.0
        stream = rec.create_stream()
        stream.accept_waveform(rate, pcm)
        rec.decode_stream(stream)
        txt = _clean_and_filter_transcript(stream.result.text or "")
        return txt, "local:whisper-tiny", ""
    except Exception as exc:
        _log_err(f"local transcribe error: {exc}")
        return "", "local:error", str(exc)


def transcribe_wav_detailed(wav_path: str, *, is_final: bool = True) -> tuple[str, str, str]:
    """Return (text, engine, error). Reads WAV once and gates with Silero VAD / RMS."""
    decoded = _read_wav_once(wav_path)
    if decoded is None:
        return "", "invalid_wav", ""
    wav_bytes, rate, samples = decoded
    if not _wav_has_speech(wav_path, decoded=decoded):
        return "", "vad_skip", ""

    api_key = _read_stt_api_key()

    # Partials: avoid 890ms cold-load + 339 MB RSS spike when Cloud Gemini key is active
    if not is_final:
        if api_key and _RECOGNIZER is None:
            return "", "partial_deferred_cloud", ""
        if has_model_files() or _RECOGNIZER is not None:
            return _transcribe_local_samples(samples, rate)
        return "", "partial_noop", ""

    # Final utterance: prefer Cloud Gemini if key configured, else local whisper-tiny
    cloud_err = ""
    if api_key:
        txt, engine, cloud_err = transcribe_wav_gemini(wav_bytes, api_key)
        if not cloud_err:
            # HTTP 200 succeeded (even if empty string -> Gemini determined noise/no speech)
            return txt, engine, ""
        # Cloud failed (429/5xx/network) -> try local fallback if model files exist
        if has_model_files():
            loc_txt, loc_eng, loc_err = _transcribe_local_samples(samples, rate)
            return loc_txt, f"{loc_eng}(fallback)", loc_err or cloud_err
        return "", engine, cloud_err

    if has_model_files():
        return _transcribe_local_samples(samples, rate)
    return "", "none", "No Gemini API key and no local STT model available"


def transcribe_wav(wav_path: str, *, use_gemini: bool = False) -> str:
    txt, _, _ = transcribe_wav_detailed(wav_path, is_final=use_gemini)
    return txt


def main() -> int:
    has_local = has_model_files()
    has_cloud = bool(_read_stt_api_key())
    has_vad = has_silero_vad()

    if "--selftest" in sys.argv:
        ready = has_local or has_cloud
        print(f"STT_WORKER_READY={ready} LOCAL_MODEL={has_local} CLOUD_KEY={has_cloud} SILERO_VAD={has_vad}")
        return 0

    # Stay alive even if local model is missing (Cloud Gemini or future key works)
    sys.stdout.write(
        json.dumps(
            {
                "ev": "stt_status",
                "ready": True,
                "lazy": True,
                "hasLocalModel": has_local,
                "hasCloudKey": has_cloud,
                "hasSileroVad": has_vad,
            }
        )
        + "\n"
    )
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        seq = 0
        gen = 0
        is_final = True
        try:
            req = json.loads(line)
            wav_path = str(req.get("wav", ""))
            seq = int(req.get("seq", 0))
            gen = int(req.get("gen", 0))
            is_final = bool(req.get("final", False))
            t0 = time.perf_counter()
            text, engine, err = transcribe_wav_detailed(wav_path, is_final=is_final)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            ev_name = "you_stt" if is_final else "you_partial"
            out: dict[str, Any] = {
                "ev": ev_name,
                "seq": seq,
                "gen": gen,
                "text": text,
                "final": is_final,
                "ms": elapsed_ms,
                "engine": engine,
            }
            if err:
                out["error"] = err
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except Exception as exc:
            _log_err(f"request failed (seq={seq}, gen={gen}): {exc}")
            ev_name = "you_stt" if is_final else "you_partial"
            sys.stdout.write(
                json.dumps(
                    {
                        "ev": ev_name,
                        "seq": seq,
                        "gen": gen,
                        "text": "",
                        "final": is_final,
                        "ms": 0.0,
                        "engine": "error",
                        "error": str(exc),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
