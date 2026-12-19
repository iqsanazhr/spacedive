"""Spacedive Windows 11 Session Bridge (v0.6.0).

Connects the native Windows Spacedive 120Hz overlay/popover UI to Spacedive's
patched Python brain (`spacedive_serve.py` on ws://127.0.0.1:8765/v1/session)
and native x64 UI Automation & OS Symbiosis daemon (`SpacediveUia.exe`).

Key SOTA Architecture:
  - Demand-Driven `0%` Idle CPU Capture via `wgc_capture.SpacediveSmartBackend`
    with synchronous fail-closed `IsPassword` blackout and `<5ms` 1:1 HiDPI RAM crops.
  - Per-HWND Occlusion-Free Background `Private Mode` via `capture_window_jpeg(hwnd)`
    + `ax_query(hwnd=...)` + 120Hz DWM Thumbnail PiP (`emit_ui("pip_target", ...)`).
  - UIPI-Immune `GetCursorPos()` Mouse Takeover (`>= 110px` human nudge over Admin
    windows, UAC Secure Desktop detection), High-IL Foreground `frames_held` guard,
    and zero-hang `OSError` handling (`uipi_elevated_window`).
  - Immediate post-injection `"at"` command timestamps + `"observed.opened_app"` +
    async state pushes (eliminating `+1.5s` `_settle()` stalls & `done` refusals).
  - Serialized `handle_commands`, lock-safe `SpacediveUiaClient` with 2-timeout
    auto-restart, ctypes `iphlpapi.GetExtendedTcpTable`, Win32 Job Object lifecycle,
    and speculative `voice_partial` UIA/HWND pre-warming.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import suppress
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import inspect
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import winreg

from PIL import Image, ImageChops, ImageDraw, ImageFont

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import spacedive_win_patch

spacedive_win_patch.apply()

try:
    from wgc_capture import (
        SpacediveSmartBackend as _SpacediveSmartBackend,
        capture_window_jpeg as _capture_window_jpeg,
    )
except ImportError:
    _SpacediveSmartBackend = None
    _capture_window_jpeg = None

try:
    from freefall.open_links import instant_link as _ff_instant_link
except ImportError:
    _ff_instant_link = None
_ff_link_error = spacedive_win_patch.patched_link_error

from websockets.asyncio.client import connect as ws_connect

from freefall import draw
from freefall._win32 import ensure_dpi_aware
from freefall.act.backend import make_input_backend
from freefall.act.executor import Executor
from freefall.act.interrupt import UserInputMonitor
from freefall.act.mapping import Mapping
from freefall.capture.backends import make_backend
from freefall.capture.capturer import Capturer
from freefall.capture.displays import cursor_position, list_displays, pick_display
from freefall.capture.gate import ChangeGate, downscale, encode_jpeg
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import ELEMENT_REF_VERBS, Command, describe_command, parse_line
from freefall.config import load_config
from freefall.safety import KillSwitch
from freefall.server import OWNER_APP_ROLE, OWNER_BRAIN_ROLE, socket_path
from freefall.server.dispatch import crop_png
from freefall.types import DisplayGeometry, Frame

try:
    from freefall.live.base import resample_pcm16 as _ff_resample_pcm16
except ImportError:
    _ff_resample_pcm16 = None

HEADER = struct.Struct(">BdI")
DEFAULT_LIVE_PROVIDER = "gemini-live:gemini-4-live"
_OBSOLETE_LIVE_PROVIDERS = frozenset({"gemini-live:gemini-live-1", "gemini:gemini-live-1"})
DEFAULT_PORT = int(os.environ.get("SPACEDIVE_PORT", "8765"))
VALID_MODES = ("dry-run", "background", "drive", "guide")
DRIVE_GLIDE_VERBS = ("move", "click", "double", "scroll", "drag")
MOUSE_TAKEOVER_DISTANCE_PX = 110.0
MOUSE_TAKEOVER_WINDOW_S = 0.30
DEFAULT_SESSION_MEMORY = "Spacedive Windows 11 desktop session (6-task follow-up context enabled)."

SPEED_LEVEL_MULTIPLIERS: dict[int, float] = {
    1: 1.45,
    2: 1.18,
    3: 1.00,
    4: 0.64,
    5: 0.38,
}

_DANGEROUS_OPEN_EXTS = frozenset(
    {
        ".bat",
        ".cmd",
        ".ps1",
        ".psm1",
        ".psd1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".hta",
        ".reg",
        ".msi",
        ".msp",
        ".exe",
        ".scr",
        ".com",
        ".pif",
        ".cpl",
        ".msc",
        ".jar",
        ".dll",
        ".sys",
        ".lnk",
        ".url",
    }
)

_VOICE_APP_MENTION_RE = re.compile(
    r"\b(?:di|buka|ke|pada|in|on|open|inside)\s+(?:aplikasi\s+|jendela\s+)?"
    r"([A-Za-z0-9][A-Za-z0-9 .+-]{0,31}?)"
    r"(?=\s+(?:dan|lalu|terus|kemudian|buat|untuk|cari|ketik|klik|and|then|to|with|search|type|click)\b|[,.;:?!]|$)",
    re.I,
)
_DEICTIC_ASK_RE = re.compile(
    r"\b(this|that|here|these|those|selected|highlighted|ini|itu|di\s+sini|situ|terpilih|yang\s+dipilih)\b",
    re.I,
)

_INTERNAL_TASK_NOTE_RE = re.compile(
    r"(?:verified\s+complete\s+by\s+step_done|without\s+another\s+planner\s+turn|"
    r"task\s+ended\s+without\s+verification|task\s+exceeded\s+its\s+time\s+limit|"
    r"model\s+said\s+done\s+but\s+step_done|"
    r"completed\s+via\s+semantic\s+skill|skill\s+stopped\s+or\s+declined\s+by\s+safety\s+gate|"
    r"instant\s+open\s+fallback|instant\s+os\s+open\s+fallback|instant\s+os\s+failed|"
    r"\bno\s+turns\s+left\b|\bopen_not_found\b|\bstep_done\b|\bp\s*=\s*0?\.\d+|"
    r"^(?:instant(?:\s+os)?|os|skill|fast[- ]?path|error|denied)\s*:)",
    re.I,
)
_FALLBACK_BREADCRUMB_RE = re.compile(r"^instant(?:\s+os)?\s+open\s+fallback\s*->", re.I)
_FAILURE_TASK_NOTE_RE = re.compile(
    r"(?:task\s+ended\s+without\s+verification|instant\s+os\s+failed|\bno\s+turns\s+left\b|"
    r"skill\s+stopped|\(\s*error\s*:|\(\s*denied\b|\bopen_not_found\b|^error\s*:|^denied\s*:)",
    re.I,
)
_TIMEOUT_TASK_NOTE_RE = re.compile(r"task\s+exceeded\s+its\s+time\s+limit", re.I)
_INSTANT_OPEN_OK_RE = re.compile(r'^instant:\s*open\s+"([^"]+)"\s*\(ok\)', re.I)
_INSTANT_OS_OPEN_URL_RE = re.compile(r"^instant\s+os:\s*Opened\s+(https?://\S+)(?:\s+in\s+(.+))?$", re.I)
_INSTANT_OS_PREFIX_RE = re.compile(r"^instant\s+os:\s*", re.I)


def _sanitize_user_task_note(note: Any) -> str:
    """Convert raw internal engine telemetry notes into clean, natural user-facing text while preserving real model notes."""
    s = " ".join(str(note or "").split()).strip()
    if not s:
        return ""
    if _FALLBACK_BREADCRUMB_RE.match(s):
        return ""
    low = s.lower()
    if low in ("ok", "done", "completed", "answered"):
        return "Selesai."

    if _TIMEOUT_TASK_NOTE_RE.search(s):
        return "Maaf, waktu tugas habis."

    if _FAILURE_TASK_NOTE_RE.search(s):
        return "Maaf, tugasnya belum selesai sempurna."

    m_open = _INSTANT_OPEN_OK_RE.match(s)
    if m_open:
        app_name = m_open.group(1).strip()
        if app_name and not re.match(r"^https?://", app_name, re.I):
            return f"{app_name} sudah dibuka."
        return "Sudah dibuka."

    m_url = _INSTANT_OS_OPEN_URL_RE.match(s)
    if m_url:
        browser = (m_url.group(2) or "").strip()
        return f"Sudah dibuka di {browser}." if browser else "Sudah dibuka."

    if re.search(
        r"verified\s+complete\s+by\s+step_done|without\s+another\s+planner\s+turn|completed\s+via\s+semantic\s+skill",
        low,
    ):
        return "Selesai."

    if _INSTANT_OS_PREFIX_RE.match(s):
        rest = _INSTANT_OS_PREFIX_RE.sub("", s).strip()
        if (
            not rest
            or _INTERNAL_TASK_NOTE_RE.search(rest)
            or re.match(r"^[a-z0-9_]+\.[a-z0-9_]+$", rest, re.I)
            or re.match(r"^Preview:\s*open\s+https?://", rest, re.I)
        ):
            return "Selesai."
        return rest

    if _INTERNAL_TASK_NOTE_RE.search(s):
        return "Selesai."

    return s


def _sanitize_user_task_notes(raw_notes: Any) -> list[str]:
    """Sanitize a task.notes list, dropping fallback breadcrumbs and generic telemetry when substantive notes exist."""
    if not isinstance(raw_notes, (list, tuple)):
        return []
    cleaned: list[str] = []
    for raw in raw_notes:
        cn = _sanitize_user_task_note(raw)
        if not cn:
            continue
        if cleaned and cleaned[-1] == cn:
            continue
        cleaned.append(cn)
    if len(cleaned) > 1:
        substantive = [n for n in cleaned if n != "Selesai."]
        if substantive:
            return substantive
        return ["Selesai."]
    return cleaned


def _bridge_resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linear resample mono PCM16LE from `src_rate` to `dst_rate`."""
    if not pcm or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm
    if _ff_resample_pcm16 is not None:
        return _ff_resample_pcm16(pcm, src_rate, dst_rate)
    import array

    even_len = (len(pcm) // 2) * 2
    if even_len <= 0:
        return b""
    a = array.array("h")
    a.frombytes(pcm[:even_len])
    n = len(a)
    if n == 0:
        return b""
    m = max(1, int(n * dst_rate / src_rate))
    out = array.array("h", [0] * m)
    ratio = src_rate / dst_rate
    for i in range(m):
        x = i * ratio
        j = int(x)
        f = x - j
        s0 = a[j] if j < n else a[-1]
        s1 = a[j + 1] if j + 1 < n else s0
        v = int(s0 + (s1 - s0) * f)
        out[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)
    return out.tobytes()


class _UipiBlockedError(OSError):
    """Raised when Win32 SendInput is blocked by UIPI against an elevated foreground window."""


class _BridgeElementTable:
    """Stores numbered foreground UIA elements (both frame-scaled and raw physical bounds)."""

    def __init__(self, table_id: str) -> None:
        self.table = table_id
        self.by_n: dict[int, dict[str, Any]] = {}
        self.phys_by_n: dict[int, dict[str, Any]] = {}

    def get(self, n: int) -> dict[str, Any] | None:
        return self.by_n.get(int(n))


def _get_temporal_stream_mod() -> Any:
    """Lazy-import `temporal_stream` so startup/tests work regardless of import order."""
    with suppress(Exception):
        import importlib

        return importlib.import_module("temporal_stream")
    return None


def _ensure_canvas_focus_at_phys(p0_x: float, p0_y: float) -> dict[str, Any]:
    """Windows `WM_MOUSEACTIVATE` Auto-Canvas Focus Guard:
    Inspects `WindowFromPoint` -> `GA_ROOT` `target_hwnd` at `(p0_x, p0_y)` vs `GetForegroundWindow()`.
    If unfocused (and not Spacedive's own click-through overlay or desktop shell), activates `target_hwnd`
    cleanly via `SetForegroundWindow` (with `AttachThreadInput` fallback, NEVER clicking inside the canvas!).
    """
    GA_ROOT = 2
    SW_RESTORE = 9
    try:
        u32, k32 = _win32_apis()
        pt = wintypes.POINT(int(round(p0_x)), int(round(p0_y)))
        hit_hwnd = int(u32.WindowFromPoint(pt) or 0)
        if not hit_hwnd:
            return {"activated": False, "target_hwnd": 0, "fg_hwnd": 0}
        root_hwnd = int(u32.GetAncestor(hit_hwnd, GA_ROOT) or hit_hwnd)
        fg_hwnd = int(u32.GetForegroundWindow() or 0)
        if root_hwnd <= 0 or root_hwnd == fg_hwnd:
            return {
                "activated": False,
                "already_focused": root_hwnd > 0 and root_hwnd == fg_hwnd,
                "target_hwnd": root_hwnd,
                "fg_hwnd": fg_hwnd,
            }

        desktop_hwnd = int(u32.GetDesktopWindow() or 0)
        shell_hwnd = int(u32.GetShellWindow() or 0)
        pid, pname, fpath = _hwnd_proc_info(u32, k32, root_hwnd)
        cls_low = _hwnd_class(u32, root_hwnd).lower()
        if (
            root_hwnd in (desktop_hwnd, shell_hwnd)
            or pid == os.getpid()
            or _is_spacedive_own_process(pname, fpath)
            or cls_low in ("progman", "workerw", "shell_traywnd", "shell_secondarytraywnd")
        ):
            return {
                "activated": False,
                "skipped_overlay_or_shell": True,
                "target_hwnd": root_hwnd,
                "fg_hwnd": fg_hwnd,
            }

        if u32.IsIconic(root_hwnd):
            u32.ShowWindow(root_hwnd, SW_RESTORE)

        u32.SetForegroundWindow(root_hwnd)
        new_fg = int(u32.GetForegroundWindow() or 0)
        used_attach = False
        if new_fg != root_hwnd:
            cur_tid = int(k32.GetCurrentThreadId() or 0)
            fg_tid = int(u32.GetWindowThreadProcessId(fg_hwnd, None) or 0) if fg_hwnd else 0
            tgt_tid = int(u32.GetWindowThreadProcessId(root_hwnd, None) or 0)
            attached_fg = False
            attached_tgt = False
            try:
                if cur_tid and fg_tid and cur_tid != fg_tid:
                    attached_fg = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                if cur_tid and tgt_tid and cur_tid != tgt_tid and tgt_tid != fg_tid:
                    attached_tgt = bool(u32.AttachThreadInput(cur_tid, tgt_tid, True))
                used_attach = attached_fg or attached_tgt
                u32.BringWindowToTop(root_hwnd)
                u32.SetForegroundWindow(root_hwnd)
            finally:
                if attached_tgt:
                    with suppress(Exception):
                        u32.AttachThreadInput(cur_tid, tgt_tid, False)
                if attached_fg:
                    with suppress(Exception):
                        u32.AttachThreadInput(cur_tid, fg_tid, False)
            new_fg = int(u32.GetForegroundWindow() or 0)

        return {
            "activated": True,
            "focused_ok": new_fg == root_hwnd,
            "used_attach_thread": used_attach,
            "target_hwnd": root_hwnd,
            "prev_fg_hwnd": fg_hwnd,
        }
    except Exception as exc:
        return {"activated": False, "error": str(exc)[:120]}


def _densify_frame_strokes(
    frame_strokes: list[list[tuple[float, float]]],
    frame_w: int = 1920,
    frame_h: int = 1200,
) -> tuple[tuple[int, int, int, int] | None, list[list[tuple[float, float]]]]:
    """Compute tight clamped `roi_frame` and preserve nested `[[(x,y), ...], ...]` subpaths so pen-up jumps are never interpolated."""
    all_raw: list[tuple[float, float]] = [pt for st in frame_strokes for pt in st]
    if not all_raw:
        return None, []
    xs = [p[0] for p in all_raw]
    ys = [p[1] for p in all_raw]
    x0 = max(0, min(frame_w - 1, int(math.floor(min(xs)))))
    y0 = max(0, min(frame_h - 1, int(math.floor(min(ys)))))
    x1 = max(x0 + 1, min(frame_w, int(math.ceil(max(xs))) + 1))
    y1 = max(y0 + 1, min(frame_h, int(math.ceil(max(ys))) + 1))
    roi_frame = (x0, y0, max(16, min(frame_w - x0, x1 - x0)), max(16, min(frame_h - y0, y1 - y0)))
    nested = [[(float(px), float(py)) for px, py in st] for st in frame_strokes if st]
    return roi_frame, nested


def _union_rois_frame(
    rois: list[tuple[int, int, int, int]],
    frame_w: int,
    frame_h: int,
) -> tuple[int, int, int, int] | None:
    if not rois:
        return None
    x0 = max(0, min(r[0] for r in rois))
    y0 = max(0, min(r[1] for r in rois))
    x1 = min(frame_w, max(r[0] + r[2] for r in rois))
    y1 = min(frame_h, max(r[1] + r[3] for r in rois))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def _fallback_compute_temporal_diff(
    before_rgb: Image.Image,
    after_rgb: Image.Image,
    roi_frame: tuple[int, int, int, int] | None = None,
    stroke_points_frame: list[tuple[float, float]] | None = None,
) -> dict[str, Any]:
    """Fallback pure-Pillow temporal diff if `temporal_stream.py` is unavailable in isolated unit tests."""
    if after_rgb.size != before_rgb.size:
        after_rgb = after_rgb.resize(before_rgb.size, Image.Resampling.BILINEAR)
    fw, fh = before_rgb.size
    diff = ImageChops.difference(before_rgb.convert("RGB"), after_rgb.convert("RGB")).convert("L")
    lut = [255 if i >= 18 else 0 for i in range(256)]
    mask = diff.point(lut)
    hist = mask.histogram()
    total_px = max(1, fw * fh)
    changed_pct = round((hist[255] / float(total_px)) * 100.0, 4)
    bbox = mask.getbbox()
    diff_bbox = [bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1]] if bbox else None

    if roi_frame is not None:
        rx, ry, rw, rh = roi_frame
        cx0 = max(0, rx - 28)
        cy0 = max(0, ry - 28)
        cx1 = min(fw, rx + rw + 28)
        cy1 = min(fh, ry + rh + 28)
        if cx1 > cx0 and cy1 > cy0:
            roi_mask = mask.crop((cx0, cy0, cx1, cy1))
            roi_changed_pct = round((roi_mask.histogram()[255] / float((cx1 - cx0) * (cy1 - cy0))) * 100.0, 4)
        else:
            roi_changed_pct = changed_pct
    else:
        roi_changed_pct = changed_pct

    stroke_cov: float | None = None
    if stroke_points_frame:
        pts: list[tuple[float, float]] = []
        for item_p in stroke_points_frame:
            if isinstance(item_p, (list, tuple)) and item_p and isinstance(item_p[0], (list, tuple)):
                pts.extend((float(sp[0]), float(sp[1])) for sp in item_p if len(sp) >= 2)
            elif isinstance(item_p, (list, tuple)) and len(item_p) >= 2:
                pts.append((float(item_p[0]), float(item_p[1])))
        if len(pts) > 120:
            step = len(pts) / 120.0
            pts = [pts[min(len(pts) - 1, int(i * step))] for i in range(120)]
        px_acc = mask.load()
        hits = 0
        valid = 0
        for fx, fy in pts:
            ix, iy = int(round(fx)), int(round(fy))
            if not (0 <= ix < fw and 0 <= iy < fh):
                continue
            valid += 1
            found = False
            for dy in range(-3, 4):
                yy = iy + dy
                if 0 <= yy < fh:
                    for dx in range(-3, 4):
                        xx = ix + dx
                        if 0 <= xx < fw and px_acc[xx, yy] > 0:
                            found = True
                            break
                if found:
                    break
            if found:
                hits += 1
        stroke_cov = round((hits / float(max(1, valid))) * 100.0, 2)

    popup_cand = False
    if diff_bbox is not None and diff_bbox[2] >= 60 and diff_bbox[3] >= 28:
        bx, by, bw, bh = diff_bbox
        b_hist = mask.crop((bx, by, bx + bw, by + bh)).histogram()
        if (b_hist[255] / float(max(1, bw * bh))) >= 0.18:
            popup_cand = True

    if roi_changed_pct < 0.08 or (stroke_cov is not None and stroke_cov < 6.0):
        verdict = "no_visual_change_warning"
        guidance = "WARNING: ~0.0% pixel change in target area — verify active tool, color, or window focus via inspect_menu."
    elif stroke_cov is not None and stroke_cov < 35.0:
        verdict = "stroke_partial_warning"
        guidance = f"Partial stroke ({stroke_cov:.1f}% coverage) — inspect AFTER panel and undo with Ctrl+Z if incomplete."
    elif popup_cand and stroke_points_frame is None:
        verdict = "popup_or_menu_opened"
        guidance = f"Menu/popup opened at {diff_bbox}. Read options in AFTER panel or call canvas.inspect_menu(target='popup')."
    else:
        verdict = "verified_visual_change"
        guidance = f"Verified visual change ({roi_changed_pct:.2f}% ROI delta). Visually inspect AFTER panel (+ 100px grid)."

    return {
        "changed_pct": changed_pct,
        "roi_changed_pct": roi_changed_pct,
        "diff_bbox_frame": diff_bbox,
        "stroke_coverage_pct": stroke_cov,
        "popup_candidate": popup_cand,
        "popup_opened": popup_cand,
        "verdict": verdict,
        "guidance": guidance,
    }


def _fallback_build_strip_jpeg(
    before_rgb: Image.Image,
    after_rgb: Image.Image,
    roi_frame: tuple[int, int, int, int] | None = None,
    diff_info: dict[str, Any] | None = None,
    show_grid: bool = True,
    jpeg_quality: int = 84,
) -> tuple[str, dict[str, Any]]:
    fw, fh = before_rgb.size
    if after_rgb.size != (fw, fh):
        after_rgb = after_rgb.resize((fw, fh), Image.Resampling.BILINEAR)
    box_src = roi_frame
    if box_src is None and isinstance((diff_info or {}).get("diff_bbox_frame"), list):
        db = diff_info["diff_bbox_frame"]  # type: ignore[index]
        if len(db) == 4:
            box_src = (int(db[0]), int(db[1]), int(db[2]), int(db[3]))
    if box_src is not None:
        bx, by, bw, bh = box_src
        cx = bx + bw // 2
        cy = by + bh // 2
        half_w = max(260, bw // 2 + 90)
        half_h = max(190, bh // 2 + 90)
        x0 = max(0, min(fw - min(fw, half_w * 2), cx - half_w))
        y0 = max(0, min(fh - min(fh, half_h * 2), cy - half_h))
        x1 = min(fw, x0 + half_w * 2)
        y1 = min(fh, y0 + half_h * 2)
    else:
        x0, y0, x1, y1 = 0, 0, fw, fh

    b_crop = before_rgb.crop((x0, y0, x1, y1)).convert("RGB")
    a_crop = after_rgb.crop((x0, y0, x1, y1)).convert("RGB")
    if show_grid:
        dr = ImageDraw.Draw(a_crop)
        font = _get_ruler_font()
        start_gx = ((x0 // 100) + 1) * 100
        for gx in range(start_gx, x1, 100):
            lx = gx - x0
            dr.line([(lx, 0), (lx, a_crop.height - 1)], fill=(56, 189, 248), width=1)
            dr.text((lx + 2, 24), f"X={gx}", fill=(56, 189, 248), font=font)
        start_gy = ((y0 // 100) + 1) * 100
        for gy in range(start_gy, y1, 100):
            ly = gy - y0
            dr.line([(0, ly), (a_crop.width - 1, ly)], fill=(56, 189, 248), width=1)
            dr.text((4, ly + 2), f"Y={gy}", fill=(56, 189, 248), font=font)

    pw, ph = b_crop.size
    strip = Image.new("RGB", (pw * 2 + 4, ph), (15, 23, 42))
    strip.paste(b_crop, (0, 0))
    strip.paste(a_crop, (pw + 4, 0))
    buf = BytesIO()
    strip.save(buf, format="JPEG", quality=jpeg_quality)
    return base64.b64encode(buf.getvalue()).decode("ascii"), {
        "crop_frame": [x0, y0, x1 - x0, y1 - y0],
        "crop_origin_frame": [x0, y0],
        "panel_size": [pw, ph],
        "show_grid": show_grid,
    }


def _grab_native_crop_jpeg(
    gx: float,
    gy: float,
    w: int,
    h: int,
    disp_bounds: tuple[int, int, int, int],
    secure_rects: list[tuple[int, int, int, int]],
    jpeg_quality: int = 88,
) -> tuple[int, int, int, int, str] | None:
    """Fallback 1:1 physical pixel patch `(w x h)` centered at `(gx, gy)` with fail-closed `secure_rects` masking."""
    import mss

    dx, dy, dw, dh = disp_bounds
    cw = max(64, min(int(w), max(64, dw)))
    ch = max(64, min(int(h), max(64, dh)))
    ox = int(round(gx - cw * 0.5))
    oy = int(round(gy - ch * 0.5))
    ox = max(dx, min(dx + dw - cw, ox))
    oy = max(dy, min(dy + dh - ch, oy))

    with mss.mss() as sct:
        shot = sct.grab({"left": ox, "top": oy, "width": cw, "height": ch})
        im = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    if secure_rects:
        try:
            painter = ImageDraw.Draw(im)
            for sx, sy, sw, sh in secure_rects:
                ix1 = max(0, int(sx) - ox - 4)
                iy1 = max(0, int(sy) - oy - 4)
                ix2 = min(cw, int(sx) + int(sw) - ox + 4)
                iy2 = min(ch, int(sy) + int(sh) - oy + 4)
                if ix2 > ix1 and iy2 > iy1:
                    painter.rectangle([ix1, iy1, ix2, iy2], fill=(0, 0, 0))
        except Exception as exc:
            raise RuntimeError("mask_error") from exc

    buf = BytesIO()
    im.save(buf, format="JPEG", quality=max(60, min(95, int(jpeg_quality))))
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return ox, oy, cw, ch, b64


ROOT_DIR = SRC_DIR.parent
SERVE_SCRIPT = SRC_DIR / "spacedive_serve.py"
UIA_EXE = ROOT_DIR / "bin" / "SpacediveUia.exe"
ACTIVE_PORT_FILE = Path.home() / ".spacedive" / "spacedive-active-port.txt"


def compute_owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), role + nonce.encode("utf-8"), hashlib.sha256).hexdigest()


def log_err(msg: str) -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        sys.stderr.write(f"[{ts}] [spacedive-bridge] {msg}\n")
        sys.stderr.flush()
    except OSError:
        pass


def emit_ui(event: str, **data: Any) -> None:
    payload = {"ui": event, **data}
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
        sys.stdout.flush()
    except OSError:
        pass


def _safe_cursor_position() -> tuple[float, float] | None:
    """Read physical cursor via `GetCursorPos()`, returning `None` on UAC Secure Desktop (`Winlogon`)."""
    try:
        cx, cy = cursor_position()
        return float(cx), float(cy)
    except OSError:
        return None


def resolve_initial_mode(cli_mode: str | None = None, env: dict[str, str] | None = None) -> str:
    """Resolve initial session mode from `--mode` CLI flag or `SPACEDIVE_DEFAULT_MODE`."""
    if cli_mode is not None and cli_mode.strip():
        candidate = cli_mode.strip().lower()
        if candidate in VALID_MODES:
            return candidate
        log_err(f"Ignoring invalid --mode {cli_mode!r}; expected one of {VALID_MODES}")

    env_map = os.environ if env is None else env
    raw_env = env_map.get("SPACEDIVE_DEFAULT_MODE")
    if raw_env is not None and raw_env.strip():
        candidate = raw_env.strip().lower()
        if candidate in VALID_MODES:
            return candidate
        if candidate in ("1", "true", "yes", "default"):
            return "drive"
        log_err(f"Invalid SPACEDIVE_DEFAULT_MODE={raw_env!r}; defaulting to 'drive'")
        return "drive"

    return "background"


def extract_open_target(args: dict[str, Any]) -> str:
    """Extract target app/folder name from `open` command args (`text` in `commands.py`)."""
    return str(args.get("text") or args.get("target") or args.get("name") or "").strip()


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.20)
        return sock.connect_ex((host, port)) == 0


# --------------------- Fast ctypes TCP Port Lookup, Job Object & UIPI Integrity
class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_BRIDGE_JOB_HANDLE: int = 0


def _ensure_child_job_object() -> int:
    """Create a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` so children never orphan."""
    global _BRIDGE_JOB_HANDLE
    if _BRIDGE_JOB_HANDLE:
        return _BRIDGE_JOB_HANDLE
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL

        h_job = k32.CreateJobObjectW(None, None)
        if not h_job:
            return 0
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(
            h_job,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            return 0
        _BRIDGE_JOB_HANDLE = int(h_job)
        return _BRIDGE_JOB_HANDLE
    except Exception:
        return 0


def _assign_pid_to_bridge_job(pid: int | None) -> None:
    if not pid or pid <= 0:
        return
    h_job = _ensure_child_job_object()
    if not h_job:
        return
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        # PROCESS_SET_QUOTA (0x0100) | PROCESS_TERMINATE (0x0001)
        h_proc = k32.OpenProcess(0x0101, False, int(pid))
        if h_proc:
            try:
                k32.AssignProcessToJobObject(wintypes.HANDLE(h_job), h_proc)
            finally:
                k32.CloseHandle(h_proc)
    except Exception:
        pass


def _listening_pid_on_port(port: int) -> int | None:
    """Sub-millisecond `iphlpapi.GetExtendedTcpTable` TCPv4 listener PID lookup (zero subprocess spawns)."""
    try:
        iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
        iphlp.GetExtendedTcpTable.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.BOOL,
            wintypes.ULONG,
            ctypes.c_int,
            wintypes.ULONG,
        ]
        iphlp.GetExtendedTcpTable.restype = wintypes.DWORD

        AF_INET = 2
        TCP_TABLE_OWNER_PID_LISTENER = 3
        size = wintypes.DWORD(0)
        iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if size.value <= 0:
            return None
        buf = ctypes.create_string_buffer(size.value + 256)
        size.value = len(buf)
        rc = iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if rc != 0:
            return None

        num_entries = struct.unpack_from("<I", buf.raw, 0)[0]
        row_size = ctypes.sizeof(_MIB_TCPROW_OWNER_PID)
        loopback_le = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]
        for idx in range(num_entries):
            off = 4 + idx * row_size
            if off + row_size > size.value:
                break
            row = _MIB_TCPROW_OWNER_PID.from_buffer_copy(buf.raw, off)
            local_port = socket.ntohs(int(row.dwLocalPort) & 0xFFFF)
            if local_port == int(port) and int(row.dwLocalAddr) in (0, loopback_le):
                return int(row.dwOwningPid)
    except Exception:
        return None
    return None


def _process_image_path(pid: int) -> str:
    """Unspoofable kernel executable image path via `QueryFullProcessImageNameW` (<0.05ms)."""
    try:
        _, k32 = _win32_apis()
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value[: size.value]
            return ""
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ""


def _is_owned_spacedive_python(exe_path: str) -> bool:
    if not exe_path:
        return False
    norm = os.path.normcase(os.path.abspath(exe_path))
    if norm == os.path.normcase(os.path.abspath(sys.executable)):
        return True
    return norm.endswith("\\python.exe") and (
        "\\spacedive\\" in norm or "\\freefall\\brain\\python\\" in norm
    )


def _terminate_pid(pid: int) -> bool:
    PROCESS_TERMINATE = 0x0001
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    h = k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not h:
        return False
    try:
        return bool(k32.TerminateProcess(h, 0))
    finally:
        k32.CloseHandle(h)


def _prepare_brain_port(preferred_port: int) -> int:
    """Stop orphaned Spacedive brain on `preferred_port` via fast ctypes, or move to next free port."""
    for offset in range(11):
        cand = preferred_port + offset
        if not port_open("127.0.0.1", cand):
            return cand
        pid = _listening_pid_on_port(cand)
        if not pid or pid == os.getpid():
            continue
        exe_path = _process_image_path(pid)
        if _is_owned_spacedive_python(exe_path):
            log_err(f"Replacing existing Spacedive brain (pid={pid}) on 127.0.0.1:{cand} for v0.4.0 owner handshake")
            if _terminate_pid(pid):
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline and port_open("127.0.0.1", cand):
                    time.sleep(0.06)
                with suppress(OSError):
                    Path(socket_path(cand)).unlink(missing_ok=True)
                if not port_open("127.0.0.1", cand):
                    return cand
        elif offset == 0:
            log_err(f"Port 127.0.0.1:{cand} is held by another program (pid={pid}); trying next free port")
    return preferred_port


def start_bundled_brain(preferred_port: int) -> tuple[subprocess.Popen, int, str]:
    port = _prepare_brain_port(preferred_port)
    owner_token = secrets.token_hex(32)
    env = dict(os.environ)
    env["SPACEDIVE_EXIT_WITH_APP"] = "1"
    env["SPACEDIVE_OWNER_TOKEN"] = owner_token
    env["SPACEDIVE_PORT"] = str(port)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    cmd = [sys.executable, "-B", str(SERVE_SCRIPT), "--host", "127.0.0.1", "--port", str(port)]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=sys.stderr,
        env=env,
        creationflags=creationflags,
    )
    _assign_pid_to_bridge_job(proc.pid)
    ctrl_file = Path(socket_path(port))
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"spacedive_serve.py exited early with code {proc.returncode}")
        if port_open("127.0.0.1", port) and ctrl_file.is_file():
            with suppress(OSError):
                ACTIVE_PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
                ACTIVE_PORT_FILE.write_text(str(port), encoding="utf-8")
            return proc, port, owner_token
        time.sleep(0.08)
    proc.terminate()
    raise RuntimeError(f"spacedive_serve.py did not listen on 127.0.0.1:{port} within 25s")


async def control_call(port: int, op: str, **kwargs: Any) -> Any:
    path = Path(socket_path(port))
    if not path.is_file():
        raise RuntimeError("control endpoint file not ready")
    endpoint = json.loads(path.read_text(encoding="utf-8"))
    ctrl_port, token = int(endpoint["port"]), str(endpoint["token"])
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", ctrl_port), 4.0)
    try:
        req = {"op": op, "token": token, **kwargs}
        writer.write(json.dumps(req).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await asyncio.wait_for(reader.readline(), 5.0)
        resp = json.loads(raw.decode("utf-8"))
    finally:
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()
    if "error" in resp:
        raise RuntimeError(str(resp["error"]))
    return resp.get("value")


# ------------------------------------------------ Bezier & Flight Choreography
def flight_duration(x1: float, y1: float, x2: float, y2: float, speed_scale: float = 1.0) -> float:
    """Snappy Bezier glide duration scaled by user `speedLevel` (Level 5 = 0.38x)."""
    dist = math.hypot(x2 - x1, y2 - y1)
    base = min(max(dist / 3100.0, 0.12), 0.26)
    return max(0.04, base * max(0.25, min(2.0, float(speed_scale))))


def fast_smooth_ease(u: float) -> float:
    """Exact match to `Engine.fastSmoothEase(u)` in `app/physics.js`."""
    t = max(0.0, min(1.0, float(u)))
    if t >= 0.999:
        return 1.0
    raw = 1.0 - ((1.0 - t) ** 3.15) * (1.0 + 2.15 * t)
    return max(0.0, min(1.0, raw))


def bezier_control_point(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float]:
    """Quadratic Bezier hydro-lift control point matching `planFlight()` in `app/overlay.js`."""
    dx = x1 - x0
    dy = y1 - y0
    dist = max(1.0, math.hypot(dx, dy))
    mid_x = (x0 + x1) * 0.5
    mid_y = (y0 + y1) * 0.5
    nx = -dy / dist
    ny = dx / dist
    if ny > 0.0 or (ny == 0.0 and nx > 0.0):
        nx = -nx
        ny = -ny
    lift = min(dist * 0.16, 72.0)
    return mid_x + nx * lift, mid_y + ny * lift


def bezier_point(
    x0: float, y0: float, cx: float, cy: float, x1: float, y1: float, u: float
) -> tuple[float, float]:
    e = fast_smooth_ease(u)
    om = 1.0 - e
    px = om * om * x0 + 2.0 * om * e * cx + e * e * x1
    py = om * om * y0 + 2.0 * om * e * cy + e * e * y1
    return px, py


def bezier_arc_points(x0: float, y0: float, x1: float, y1: float, steps: int = 50) -> list[tuple[float, float]]:
    """Precompute `steps` eased points along the quadratic Bezier flight arc."""
    n = max(2, int(steps))
    cx, cy = bezier_control_point(x0, y0, x1, y1)
    return [bezier_point(x0, y0, cx, cy, x1, y1, i / n) for i in range(1, n + 1)]


# --------------------------------------------------------- Coordinate Scaling
def scale_draw_args(verb: str, args: dict[str, Any], mapping: Mapping) -> dict[str, Any]:
    out = dict(args)
    if "x" in out and "y" in out:
        gx, gy = mapping.to_global(float(out["x"]), float(out["y"]))
        out["x"], out["y"] = round(gx, 1), round(gy, 1)
    if "x1" in out and "y1" in out:
        gx1, gy1 = mapping.to_global(float(out["x1"]), float(out["y1"]))
        out["x1"], out["y1"] = round(gx1, 1), round(gy1, 1)
    if "x2" in out and "y2" in out:
        gx2, gy2 = mapping.to_global(float(out["x2"]), float(out["y2"]))
        out["x2"], out["y2"] = round(gx2, 1), round(gy2, 1)
    if "w" in out and "h" in out:
        dw, dh = mapping.scale_delta(float(out["w"]), float(out["h"]))
        out["w"], out["h"] = round(dw, 1), round(dh, 1)
    if "r" in out:
        drx, dry = mapping.scale_delta(float(out["r"]), float(out["r"]))
        out["r"] = round((abs(drx) + abs(dry)) * 0.5, 1)
    if "pts" in out and isinstance(out["pts"], list):
        out["pts"] = [list(mapping.to_global(float(px), float(py))) for px, py in out["pts"]]
    if "moves" in out and isinstance(out["moves"], list):
        out["moves"] = [
            [round(dx, 1), round(dy, 1)]
            for dx, dy in (mapping.scale_delta(float(mx), float(my)) for mx, my in out["moves"])
        ]
    return out


def scale_rect_to_frame(
    gx: float, gy: float, gw: float, gh: float, mapping: Mapping
) -> tuple[int, int, int, int] | None:
    """Convert a physical screen rectangle `(gx, gy, gw, gh)` to `frame` pixel `[x, y, w, h]`."""
    if mapping.width_pt <= 0 or mapping.height_pt <= 0 or gw <= 0 or gh <= 0:
        return None
    sx = mapping.shot_w / mapping.width_pt
    sy = mapping.shot_h / mapping.height_pt
    x1 = (gx - mapping.origin_x) * sx
    y1 = (gy - mapping.origin_y) * sy
    x2 = (gx + gw - mapping.origin_x) * sx
    y2 = (gy + gh - mapping.origin_y) * sy
    cx1 = max(0, min(mapping.shot_w, int(round(x1))))
    cy1 = max(0, min(mapping.shot_h, int(round(y1))))
    cx2 = max(0, min(mapping.shot_w, int(round(x2))))
    cy2 = max(0, min(mapping.shot_h, int(round(y2))))
    if cx2 <= cx1 or cy2 <= cy1:
        return None
    return cx1, cy1, cx2 - cx1, cy2 - cy1


def _draw_overlaps_secure_rect(phys_args: dict[str, Any], secure_rects: list[tuple[int, int, int, int]]) -> bool:
    if not secure_rects:
        return False
    boxes: list[tuple[float, float, float, float]] = []
    if all(k in phys_args for k in ("x", "y", "w", "h")):
        x, y, w, h = float(phys_args["x"]), float(phys_args["y"]), float(phys_args["w"]), float(phys_args["h"])
        boxes.append((x, y, x + w, y + h))
    elif all(k in phys_args for k in ("x", "y", "r")):
        x, y, r = float(phys_args["x"]), float(phys_args["y"]), float(phys_args["r"])
        boxes.append((x - r, y - r, x + r, y + r))
    elif all(k in phys_args for k in ("x1", "y1", "x2", "y2")):
        x1, y1, x2, y2 = (
            float(phys_args["x1"]),
            float(phys_args["y1"]),
            float(phys_args["x2"]),
            float(phys_args["y2"]),
        )
        boxes.append((min(x1, x2) - 4.0, min(y1, y2) - 4.0, max(x1, x2) + 4.0, max(y1, y2) + 4.0))
    elif "pts" in phys_args and isinstance(phys_args["pts"], list):
        for pt in phys_args["pts"]:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                px, py = float(pt[0]), float(pt[1])
                boxes.append((px - 4.0, py - 4.0, px + 4.0, py + 4.0))
            elif isinstance(pt, dict) and "x" in pt and "y" in pt:
                px, py = float(pt["x"]), float(pt["y"])
                boxes.append((px - 4.0, py - 4.0, px + 4.0, py + 4.0))
    elif "x" in phys_args and "y" in phys_args:
        x, y = float(phys_args["x"]), float(phys_args["y"])
        boxes.append((x - 8.0, y - 8.0, x + 8.0, y + 8.0))
    elif "x2" in phys_args and "y2" in phys_args:
        x, y = float(phys_args["x2"]), float(phys_args["y2"])
        boxes.append((x - 8.0, y - 8.0, x + 8.0, y + 8.0))

    for bx1, by1, bx2, by2 in boxes:
        for sx, sy, sw, sh in secure_rects:
            if bx1 < sx + sw + 4 and bx2 > sx - 4 and by1 < sy + sh + 4 and by2 > sy - 4:
                return True
    return False


_AX_QUERY_ROLE_MAP = {
    "button": "AXButton",
    "axbutton": "AXButton",
    "edit": "AXTextField",
    "field": "AXTextField",
    "document": "AXTextArea",
    "textfield": "AXTextField",
    "axtextfield": "AXTextField",
    "axtextarea": "AXTextArea",
    "combobox": "AXComboBox",
    "axcombobox": "AXComboBox",
    "checkbox": "AXCheckBox",
    "axcheckbox": "AXCheckBox",
    "radiobutton": "AXRadioButton",
    "axradiobutton": "AXRadioButton",
    "hyperlink": "AXLink",
    "link": "AXLink",
    "axlink": "AXLink",
    "menuitem": "AXMenuItem",
    "axmenuitem": "AXMenuItem",
    "tabitem": "AXTab",
    "tab": "AXTab",
    "axtab": "AXTab",
    "listitem": "AXRow",
    "axrow": "AXRow",
    "axcell": "AXCell",
    "slider": "AXSlider",
    "axslider": "AXSlider",
    "spinner": "AXIncrementor",
    "text": "AXStaticText",
    "static": "AXStaticText",
    "axstatictext": "AXStaticText",
}


def normalize_ax_query_role(role: str) -> str:
    clean = str(role or "").strip()
    if not clean:
        return "AXGroup"
    mapped = _AX_QUERY_ROLE_MAP.get(clean.lower())
    if mapped:
        return mapped
    return clean if clean.startswith("AX") else f"AX{clean}"


# ----------------------------------------- Win32 Non-Cursor Fallbacks & Open
class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


_U32 = None
_K32 = None
_ADV32 = None


def _win32_apis() -> tuple[Any, Any]:
    global _U32, _K32
    if _U32 is not None and _K32 is not None:
        return _U32, _K32
    ensure_dpi_aware()
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    u32.WindowFromPoint.argtypes = [wintypes.POINT]
    u32.WindowFromPoint.restype = wintypes.HWND
    u32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    u32.ChildWindowFromPointEx.restype = wintypes.HWND
    u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    u32.ScreenToClient.restype = wintypes.BOOL
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.PostMessageW.restype = wintypes.BOOL
    u32.GetForegroundWindow.argtypes = []
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    u32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
    u32.GetGUIThreadInfo.restype = wintypes.BOOL
    u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u32.GetWindowTextLengthW.restype = ctypes.c_int
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.RealGetWindowClassW.argtypes = [wintypes.HWND, wintypes.LPWSTR, wintypes.UINT]
    u32.RealGetWindowClassW.restype = wintypes.UINT
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.IsWindow.argtypes = [wintypes.HWND]
    u32.IsWindow.restype = wintypes.BOOL
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.IsIconic.argtypes = [wintypes.HWND]
    u32.IsIconic.restype = wintypes.BOOL
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.ShowWindow.restype = wintypes.BOOL
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.SetForegroundWindow.restype = wintypes.BOOL
    u32.IsWindowEnabled.argtypes = [wintypes.HWND]
    u32.IsWindowEnabled.restype = wintypes.BOOL
    u32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    u32.OpenInputDesktop.restype = wintypes.HANDLE
    u32.CloseDesktop.argtypes = [wintypes.HANDLE]
    u32.CloseDesktop.restype = wintypes.BOOL
    u32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
    u32.EnumWindows.restype = wintypes.BOOL
    u32.EnumChildWindows.argtypes = [
        wintypes.HWND,
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM,
    ]
    u32.EnumChildWindows.restype = wintypes.BOOL
    u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetAncestor.restype = wintypes.HWND
    u32.GetDesktopWindow.argtypes = []
    u32.GetDesktopWindow.restype = wintypes.HWND
    u32.GetShellWindow.argtypes = []
    u32.GetShellWindow.restype = wintypes.HWND
    u32.BringWindowToTop.argtypes = [wintypes.HWND]
    u32.BringWindowToTop.restype = wintypes.BOOL
    u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    u32.AttachThreadInput.restype = wintypes.BOOL

    k32.GetCurrentThreadId.argtypes = []
    k32.GetCurrentThreadId.restype = wintypes.DWORD
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    _U32, _K32 = u32, k32
    return u32, k32


def _advapi32() -> Any:
    global _ADV32
    if _ADV32 is not None:
        return _ADV32
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.OpenProcessToken.restype = wintypes.BOOL
    adv.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    adv.GetTokenInformation.restype = wintypes.BOOL
    adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    _ADV32 = adv
    return adv


def _is_foreground_high_il_or_secure_desktop() -> bool:
    """Fast `<0.05ms` native check for UAC Secure Desktop or High-IL (>= 0x3000) Admin foreground process."""
    try:
        u32, k32 = _win32_apis()
        # 1. Check UAC Secure Desktop / Winlogon (`OpenInputDesktop` fails when switched away from Default desktop)
        h_desk = u32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not h_desk:
            return True
        u32.CloseDesktop(h_desk)

        fg = u32.GetForegroundWindow()
        if not fg:
            return False
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenIntegrityLevel = 25
        SECURITY_MANDATORY_HIGH_RID = 0x3000

        h_proc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h_proc:
            # Protected/System process that refuses even LIMITED_INFORMATION from Medium IL
            return True
        try:
            adv = _advapi32()
            h_tok = wintypes.HANDLE()
            if not adv.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
                return False
            try:
                needed = wintypes.DWORD(0)
                adv.GetTokenInformation(h_tok, TokenIntegrityLevel, None, 0, ctypes.byref(needed))
                if needed.value <= 0:
                    return False
                buf = ctypes.create_string_buffer(needed.value)
                if not adv.GetTokenInformation(h_tok, TokenIntegrityLevel, buf, needed.value, ctypes.byref(needed)):
                    return False
                p_sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p)).contents
                if not p_sid:
                    return False
                p_cnt = adv.GetSidSubAuthorityCount(p_sid)
                if not p_cnt or p_cnt.contents.value == 0:
                    return False
                rid_ptr = adv.GetSidSubAuthority(p_sid, p_cnt.contents.value - 1)
                return bool(rid_ptr and int(rid_ptr.contents.value) >= SECURITY_MANDATORY_HIGH_RID)
            finally:
                k32.CloseHandle(h_tok)
        finally:
            k32.CloseHandle(h_proc)
    except Exception:
        return False


def _hwnd_title(u32: Any, hwnd: int) -> str:
    length = int(u32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    cap = min(length + 2, 512)
    buf = ctypes.create_unicode_buffer(cap)
    n = int(u32.GetWindowTextW(hwnd, buf, cap))
    return buf.value[:n].strip() if n > 0 else ""


def _hwnd_class(u32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = int(u32.RealGetWindowClassW(hwnd, buf, 256))
    return buf.value[:n].strip() if n > 0 else ""


def _hwnd_proc_info(u32: Any, k32: Any, hwnd: int) -> tuple[int, str, str]:
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return 0, "", ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return int(pid.value), "", ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            full_path = buf.value[: size.value]
            return int(pid.value), Path(full_path).stem, full_path
        return int(pid.value), "", ""
    finally:
        k32.CloseHandle(h)


def _is_spacedive_own_process(proc_name: str, full_path: str) -> bool:
    plow = proc_name.lower()
    if plow in ("spacedive", "spacedivevoicesync", "spacediveuia"):
        return True
    if full_path:
        try:
            norm_full = os.path.normcase(os.path.abspath(full_path))
            norm_root = os.path.normcase(os.path.abspath(str(ROOT_DIR))) + os.sep
            if norm_full.startswith(norm_root):
                return True
        except OSError:
            pass
    return False


_WIN_COUNT_CACHE: tuple[float, int] = (0.0, 1)


def _count_visible_top_windows() -> int:
    """Fast cached visible user window count for `media.frame.meta` (`windows` integer field)."""
    global _WIN_COUNT_CACHE
    now = time.monotonic()
    if (now - _WIN_COUNT_CACHE[0]) < 0.50:
        return _WIN_COUNT_CACHE[1]
    u32, _ = _win32_apis()
    count = 0

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd: int, _lp: int) -> bool:
        nonlocal count
        if u32.IsWindowVisible(hwnd) and not u32.IsIconic(hwnd):
            rc = wintypes.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
                if (rc.right - rc.left) >= 80 and (rc.bottom - rc.top) >= 60:
                    count += 1
        return True

    with suppress(Exception):
        u32.EnumWindows(_cb, 0)
    res = max(1, count)
    _WIN_COUNT_CACHE = (now, res)
    return res


def _compute_changed_rect_thumb(
    prev_thumb: Image.Image | None,
    jpeg_bytes: bytes,
    frame_w: int,
    frame_h: int,
) -> tuple[Image.Image | None, list[int]]:
    """Compute `[x, y, w, h]` bounding rect of changed pixels on a `96x60` luma thumbnail in `<0.6ms`."""
    try:
        with Image.open(BytesIO(jpeg_bytes)) as im:
            thumb = im.convert("L").resize((96, 60), Image.Resampling.NEAREST)
        if prev_thumb is None:
            return thumb, [0, 0, frame_w, frame_h]
        diff = ImageChops.difference(prev_thumb, thumb)
        bbox = diff.point(lambda p: 255 if p > 12 else 0).getbbox()
        if bbox is None:
            return thumb, []
        tx1, ty1, tx2, ty2 = bbox
        sx = frame_w / 96.0
        sy = frame_h / 60.0
        rx = max(0, int(tx1 * sx))
        ry = max(0, int(ty1 * sy))
        rw = min(frame_w - rx, max(1, int(math.ceil((tx2 - tx1) * sx))))
        rh = min(frame_h - ry, max(1, int(math.ceil((ty2 - ty1) * sy))))
        return thumb, [rx, ry, rw, rh]
    except Exception:
        return prev_thumb, [0, 0, frame_w, frame_h]


def _pack_lparam_xy(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _deepest_hwnd_at(u32: Any, gx: int, gy: int) -> int:
    hwnd = u32.WindowFromPoint(wintypes.POINT(gx, gy))
    if not hwnd:
        return 0
    flags = 0x0001 | 0x0002 | 0x0004
    seen: set[int] = set()
    cur = hwnd
    while cur and int(cur) not in seen:
        seen.add(int(cur))
        pt = wintypes.POINT(gx, gy)
        if not u32.ScreenToClient(cur, ctypes.byref(pt)):
            break
        child = u32.ChildWindowFromPointEx(cur, pt, flags)
        if not child or child == cur:
            break
        cur = child
    return int(cur)


def _fallback_bg_click(gx: int, gy: int, button: str = "left", count: int = 1) -> str | None:
    u32, _ = _win32_apis()
    hwnd = _deepest_hwnd_at(u32, gx, gy)
    if not hwnd:
        return "no_target_app"
    pt = wintypes.POINT(gx, gy)
    u32.ScreenToClient(hwnd, ctypes.byref(pt))
    lp = _pack_lparam_xy(pt.x, pt.y)

    WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0201, 0x0202, 0x0203
    WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
    WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
    MK_LBUTTON, MK_RBUTTON, MK_MBUTTON = 0x0001, 0x0002, 0x0010

    btn = button.lower()
    if btn == "right":
        down_msg, up_msg, mk = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
    elif btn == "middle":
        down_msg, up_msg, mk = WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON
    else:
        down_msg, up_msg, mk = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON

    for idx in range(max(1, count)):
        msg = WM_LBUTTONDBLCLK if (btn == "left" and idx == 1 and count >= 2) else down_msg
        u32.PostMessageW(hwnd, msg, mk, lp)
        u32.PostMessageW(hwnd, up_msg, 0, lp)
    return None


def _fallback_bg_type(text: str, target_xy: tuple[int, int] | None = None, target_hwnd: int = 0) -> str | None:
    u32, _ = _win32_apis()
    hwnd = 0
    if target_xy is not None:
        hwnd = _deepest_hwnd_at(u32, target_xy[0], target_xy[1])
    if not hwnd and target_hwnd and u32.IsWindow(target_hwnd):
        hwnd = int(target_hwnd)
    if not hwnd:
        fg = u32.GetForegroundWindow()
        if fg:
            tid = u32.GetWindowThreadProcessId(fg, None)
            gti = _GUITHREADINFO()
            gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
            if tid and u32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
                hwnd = int(gti.hwndFocus)
            else:
                hwnd = int(fg)
    if not hwnd:
        return "no_target_app"

    WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
    VK_RETURN = 0x0D
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            u32.PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0x001C0001)
            u32.PostMessageW(hwnd, WM_KEYUP, VK_RETURN, 0xC01C0001)
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                cu = units[i] | (units[i + 1] << 8)
                u32.PostMessageW(hwnd, WM_CHAR, cu, 1)
    return None


def _fallback_bg_scroll(gx: int, gy: int, dx_px: int, dy_px: int) -> str | None:
    u32, _ = _win32_apis()
    hwnd = _deepest_hwnd_at(u32, gx, gy)
    if not hwnd:
        return "no_target_app"
    WM_MOUSEWHEEL = 0x020A
    WM_MOUSEHWHEEL = 0x020E
    WHEEL_DELTA = 120
    lp = _pack_lparam_xy(gx, gy)
    if dy_px:
        lines_y = -round(dy_px / 40.0) or (-1 if dy_px > 0 else 1)
        wp = ((lines_y * WHEEL_DELTA) & 0xFFFF) << 16
        u32.PostMessageW(hwnd, WM_MOUSEWHEEL, wp, lp)
    if dx_px:
        lines_x = round(dx_px / 40.0) or (1 if dx_px > 0 else -1)
        wp = ((lines_x * WHEEL_DELTA) & 0xFFFF) << 16
        u32.PostMessageW(hwnd, WM_MOUSEHWHEEL, wp, lp)
    return None


def _fallback_bg_drag(x1: int, y1: int, x2: int, y2: int) -> str | None:
    u32, _ = _win32_apis()
    hwnd = _deepest_hwnd_at(u32, x1, y1)
    if not hwnd:
        return "no_target_app"
    WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
    MK_LBUTTON = 0x0001
    p1 = wintypes.POINT(x1, y1)
    p2 = wintypes.POINT(x2, y2)
    u32.ScreenToClient(hwnd, ctypes.byref(p1))
    u32.ScreenToClient(hwnd, ctypes.byref(p2))
    u32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, _pack_lparam_xy(p1.x, p1.y))
    steps = 6
    for i in range(1, steps + 1):
        ix = round(p1.x + (p2.x - p1.x) * i / steps)
        iy = round(p1.y + (p2.y - p1.y) * i / steps)
        u32.PostMessageW(hwnd, WM_MOUSEMOVE, MK_LBUTTON, _pack_lparam_xy(ix, iy))
    u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, _pack_lparam_xy(p2.x, p2.y))
    return None


def _win32_role_from_class(cls_low: str) -> str:
    if not cls_low:
        return ""
    if "richedit" in cls_low or "textbox" in cls_low or "edit" in cls_low or "scintilla" in cls_low:
        return "field"
    if "combobox" in cls_low:
        return "combobox"
    if "button" in cls_low:
        return "button"
    if "syslink" in cls_low:
        return "link"
    if "systabcontrol" in cls_low:
        return "tab"
    if "listbox" in cls_low or "syslistview" in cls_low:
        return "listitem"
    return ""


def _fallback_focus_at_point(gx: int, gy: int, after_cmd: str) -> dict[str, Any] | None:
    u32, k32 = _win32_apis()
    hwnd = _deepest_hwnd_at(u32, gx, gy)
    if not hwnd:
        return None
    _, pname, full_path = _hwnd_proc_info(u32, k32, hwnd)
    if _is_spacedive_own_process(pname, full_path):
        return None
    role = _win32_role_from_class(_hwnd_class(u32, hwnd).lower())
    if not role:
        return None
    out: dict[str, Any] = {"role": role}
    title = spacedive_win_patch.sanitize_untrusted_uia_text(_hwnd_title(u32, hwnd), max_len=160)
    if title:
        out["title"] = title
    else:
        out["title"] = ""
    fg = u32.GetForegroundWindow()
    ctx = spacedive_win_patch.sanitize_untrusted_uia_text(_hwnd_title(u32, fg), max_len=160) if fg else ""
    if ctx:
        out["context"] = ctx
    if after_cmd:
        out["after_cmd"] = after_cmd
    return out


def _quick_frontmost_app_name() -> str:
    """Non-blocking `<0.1ms` foreground app name lookup for `observed.opened_app` & fallback state."""
    u32, k32 = _win32_apis()
    fg = u32.GetForegroundWindow()
    if not fg:
        return ""
    _, proc_name, full_path = _hwnd_proc_info(u32, k32, fg)
    if _is_spacedive_own_process(proc_name, full_path):
        return ""
    title = _hwnd_title(u32, fg)
    return (proc_name or title or "").strip()[:120]


def _fallback_state(after_cmd: str) -> dict[str, Any]:
    u32, k32 = _win32_apis()
    fg = u32.GetForegroundWindow()
    if not fg:
        return {}
    title = _hwnd_title(u32, fg)
    _, proc_name, full_path = _hwnd_proc_info(u32, k32, fg)
    if _is_spacedive_own_process(proc_name, full_path):
        return {}
    frontmost = proc_name or title
    out: dict[str, Any] = {}
    if frontmost:
        out["frontmost_app"] = frontmost[:120]
    tid = u32.GetWindowThreadProcessId(fg, None)
    gti = _GUITHREADINFO()
    gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
    focus_hwnd = int(gti.hwndFocus) if (tid and u32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus) else int(fg)
    role = _win32_role_from_class(_hwnd_class(u32, focus_hwnd).lower())
    if not role:
        found_child = 0
        visited_children = 0

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _find_edit_cb(ch: int, _lp: int) -> bool:
            nonlocal found_child, role, visited_children
            visited_children += 1
            if visited_children > 48:
                return False
            if not u32.IsWindowVisible(ch) or not u32.IsWindowEnabled(ch):
                return True
            r = _win32_role_from_class(_hwnd_class(u32, ch).lower())
            if r in ("field", "combobox"):
                found_child = int(ch)
                role = r
                return False
            return True

        with suppress(Exception):
            u32.EnumChildWindows(fg, _find_edit_cb, 0)
        if found_child:
            focus_hwnd = found_child

    if role:
        ax_focus: dict[str, Any] = {
            "role": role,
            "title": spacedive_win_patch.sanitize_untrusted_uia_text(_hwnd_title(u32, focus_hwnd), max_len=160),
        }
        clean_ctx = spacedive_win_patch.sanitize_untrusted_uia_text(title, max_len=160)
        if clean_ctx:
            ax_focus["context"] = clean_ctx
        if after_cmd:
            ax_focus["after_cmd"] = after_cmd
        out["ax_focus"] = ax_focus
    return out


_APP_PROC_HINTS: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad",),
    "calculator": ("calculatorapp", "calc"),
    "calc": ("calculatorapp", "calc"),
    "kalkulator": ("calculatorapp", "calc"),
    "chrome": ("chrome",),
    "google chrome": ("chrome",),
    "edge": ("msedge",),
    "microsoft edge": ("msedge",),
    "explorer": ("explorer",),
    "file explorer": ("explorer",),
    "code": ("code",),
    "vscode": ("code",),
    "visual studio code": ("code",),
    "terminal": ("windowsterminal", "wt"),
    "windows terminal": ("windowsterminal", "wt"),
    "paint": ("mspaint",),
    "spotify": ("spotify",),
    "telegram": ("telegram",),
    "discord": ("discord",),
    "whatsapp": ("whatsapp",),
}

_DWMAPI: Any = None
_UIA_CALC_TLS = threading.local()
_CALC_DISPLAY_PREFIX_RE = re.compile(
    r"^(?:display\s+is|tampilan\s+adalah|hasil\s+adalah|anzeige\s+ist|l'affichage\s+est|la\s+pantalla\s+muestra)\s+",
    re.I,
)
_BIDI_STRIP_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


class _ComGuid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _ComVariant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("llVal", ctypes.c_void_p),
        ("pad", ctypes.c_void_p),
    ]


def _is_hwnd_dwm_cloaked(hwnd: int) -> bool:
    """Return True when a Win11 UWP `ApplicationFrameWindow` is DWM-cloaked (suspended/closed in background)."""
    global _DWMAPI
    if not hwnd or sys.platform != "win32":
        return False
    try:
        if _DWMAPI is None:
            dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwm.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwm.DwmGetWindowAttribute.restype = ctypes.c_long
            _DWMAPI = dwm
        cloaked = wintypes.DWORD(0)
        hr = _DWMAPI.DwmGetWindowAttribute(
            wintypes.HWND(int(hwnd)),
            14,  # DWMWA_CLOAKED
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and int(cloaked.value) != 0
    except Exception:
        return False


def clean_calculator_display_text(raw_name: str) -> tuple[str, int | float | None]:
    """Strip localized prefixes ('Display is 8,680' / 'Tampilan adalah 8.680') & bidi marks -> ('8,680', 8680)."""
    cleaned = _BIDI_STRIP_RE.sub("", str(raw_name or "")).strip()
    cleaned = _CALC_DISPLAY_PREFIX_RE.sub("", cleaned).strip()
    num_val: int | float | None = None
    if cleaned:
        norm_num = cleaned.replace(",", "").replace(" ", "")
        if re.fullmatch(r"[-+]?\d+", norm_num):
            with suppress(ValueError):
                num_val = int(norm_num)
        elif re.fullmatch(r"[-+]?\d*\.\d+(?:[eE][-+]?\d+)?", norm_num):
            with suppress(ValueError):
                f_v = float(norm_num)
                num_val = int(f_v) if f_v.is_integer() else f_v
    return cleaned, num_val


def read_calculator_results_uia(calc_hwnd: int) -> tuple[str, str, float]:
    """Read `AutomationId == 'CalculatorResults'` directly via Native COM `CUIAutomation8` in `<2.5ms` warm.
    Returns `(clean_result, raw_uia_name, elapsed_ms)`."""
    t0 = time.perf_counter()
    if not calc_hwnd or sys.platform != "win32":
        return "", "", 0.0
    try:
        ole32 = getattr(_UIA_CALC_TLS, "ole32", None)
        oleaut32 = getattr(_UIA_CALC_TLS, "oleaut32", None)
        uia_ptr = getattr(_UIA_CALC_TLS, "uia_ptr", None)
        cond_ptr = getattr(_UIA_CALC_TLS, "cond_ptr", None)
        if uia_ptr is None or cond_ptr is None:
            ole32 = ctypes.WinDLL("ole32")
            oleaut32 = ctypes.WinDLL("oleaut32")
            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            ole32.CoInitializeEx.restype = ctypes.c_long
            ole32.CoCreateInstance.argtypes = [
                ctypes.POINTER(_ComGuid),
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(_ComGuid),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            ole32.CoCreateInstance.restype = ctypes.c_long
            oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
            oleaut32.SysAllocString.restype = ctypes.c_void_p
            oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
            oleaut32.SysStringLen.argtypes = [ctypes.c_void_p]
            oleaut32.SysStringLen.restype = ctypes.c_uint

            ole32.CoInitializeEx(None, 0)
            iid_uia = _ComGuid(
                0x30CBE57D,
                0xD9D0,
                0x452A,
                (ctypes.c_ubyte * 8)(0xAB, 0x13, 0x7A, 0xC5, 0xAC, 0x48, 0x25, 0xEE),
            )
            uia_box = ctypes.c_void_p()
            for clsid_cand in (
                # CLSID_CUIAutomation8 (Win8/10/11)
                _ComGuid(0xE22AD333, 0xB25F, 0x460C, (ctypes.c_ubyte * 8)(0x83, 0xD0, 0x05, 0x81, 0x10, 0x73, 0x95, 0xC9)),
                # CLSID_CUIAutomation fallback
                _ComGuid(0xFF48DBA4, 0x60EF, 0x4201, (ctypes.c_ubyte * 8)(0xAA, 0x87, 0x54, 0x10, 0x3E, 0xEF, 0x59, 0x4E)),
            ):
                if ole32.CoCreateInstance(ctypes.byref(clsid_cand), None, 1, ctypes.byref(iid_uia), ctypes.byref(uia_box)) == 0 and uia_box.value:
                    break
            if not uia_box.value:
                return "", "", (time.perf_counter() - t0) * 1000.0

            vtbl = ctypes.cast(ctypes.cast(uia_box, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            create_prop_cond = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(_ComVariant),
                ctypes.POINTER(ctypes.c_void_p),
            )(vtbl[23])
            b_aid = oleaut32.SysAllocString("CalculatorResults")
            var = _ComVariant(8, 0, 0, 0, b_aid, None)  # VT_BSTR = 8
            cond_box = ctypes.c_void_p()
            hr_c = create_prop_cond(uia_box, 30011, ctypes.byref(var), ctypes.byref(cond_box))  # UIA_AutomationIdPropertyId = 30011
            if b_aid:
                oleaut32.SysFreeString(b_aid)
            if hr_c != 0 or not cond_box.value:
                return "", "", (time.perf_counter() - t0) * 1000.0

            _UIA_CALC_TLS.ole32 = ole32
            _UIA_CALC_TLS.oleaut32 = oleaut32
            _UIA_CALC_TLS.uia_ptr = uia_box
            _UIA_CALC_TLS.cond_ptr = cond_box
            uia_ptr = uia_box
            cond_ptr = cond_box

        vtbl_u = ctypes.cast(ctypes.cast(uia_ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        el_from_handle = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(vtbl_u[6])

        # Check root ApplicationFrameWindow first, plus child Windows.UI.Core.CoreWindow if hosted
        u32, _ = _win32_apis()
        cand_hwnds = [int(calc_hwnd)]
        core_child = int(u32.FindWindowExW(wintypes.HWND(int(calc_hwnd)), None, "Windows.UI.Core.CoreWindow", None) or 0)
        if core_child and core_child not in cand_hwnds:
            cand_hwnds.insert(0, core_child)

        for h_cand in cand_hwnds:
            root_el = ctypes.c_void_p()
            if el_from_handle(uia_ptr, ctypes.c_void_p(h_cand), ctypes.byref(root_el)) != 0 or not root_el.value:
                continue
            root_vtbl = ctypes.cast(ctypes.cast(root_el, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            release_root = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(root_vtbl[2])
            find_first = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(root_vtbl[5])
            found_el = ctypes.c_void_p()
            try:
                hr_f = find_first(root_el, 4, cond_ptr, ctypes.byref(found_el))  # TreeScope_Descendants = 4
                if hr_f == 0 and found_el.value:
                    f_vtbl = ctypes.cast(ctypes.cast(found_el, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
                    release_found = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(f_vtbl[2])
                    get_name = ctypes.WINFUNCTYPE(
                        ctypes.c_long,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(f_vtbl[23])
                    bstr = ctypes.c_void_p()
                    try:
                        if get_name(found_el, ctypes.byref(bstr)) == 0 and bstr.value:
                            raw_txt = ctypes.wstring_at(bstr, oleaut32.SysStringLen(bstr))
                            clean_txt, _ = clean_calculator_display_text(raw_txt)
                            return clean_txt, raw_txt, (time.perf_counter() - t0) * 1000.0
                    finally:
                        if bstr.value:
                            oleaut32.SysFreeString(bstr)
                        release_found(found_el)
            finally:
                release_root(root_el)
    except Exception:
        pass
    return "", "", (time.perf_counter() - t0) * 1000.0


def _find_visible_calculator_hwnd() -> tuple[int, str]:
    """Find an uncloaked, visible Windows 11 Calculator top-level HWND (`Calculator` / `Kalkulator` / `CalculatorApp`)."""
    u32, k32 = _win32_apis()
    u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    u32.FindWindowExW.restype = wintypes.HWND
    found_hwnd = 0
    found_title = ""
    own_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd: int, _lp: int) -> bool:
        nonlocal found_hwnd, found_title
        if not u32.IsWindowVisible(hwnd) or _is_hwnd_dwm_cloaked(hwnd):
            return True
        title = _hwnd_title(u32, hwnd)
        if not title:
            return True
        pid, pname, fpath = _hwnd_proc_info(u32, k32, hwnd)
        if pid == own_pid or _is_spacedive_own_process(pname, fpath):
            return True
        plow = pname.lower()
        tlow = title.strip().lower()
        cls_low = _hwnd_class(u32, hwnd).lower()
        is_calc = plow in ("calculatorapp", "calc", "win32calc")
        if not is_calc and cls_low == "applicationframewindow":
            if tlow in ("calculator", "kalkulator") or tlow.startswith(("calculator ", "kalkulator ")):
                is_calc = True
            else:
                core_h = int(u32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None) or 0)
                if core_h:
                    _, core_pname, _ = _hwnd_proc_info(u32, k32, core_h)
                    if core_pname.lower() in ("calculatorapp", "calc"):
                        is_calc = True
        if is_calc:
            found_hwnd = int(hwnd)
            found_title = title
            return False
        return True

    u32.EnumWindows(_cb, 0)
    return found_hwnd, found_title


def _activate_hwnd_reliable(hwnd: int) -> bool:
    """Restore (if iconic) and reliably bring `hwnd` (including UWP `CoreWindow` child) to foreground."""
    if not hwnd or sys.platform != "win32":
        return False
    SW_RESTORE = 9
    try:
        u32, k32 = _win32_apis()
        u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.FindWindowExW.restype = wintypes.HWND
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
        fg = int(u32.GetForegroundWindow() or 0)
        if fg != hwnd:
            u32.SetForegroundWindow(hwnd)
            if int(u32.GetForegroundWindow() or 0) != hwnd:
                cur_tid = int(k32.GetCurrentThreadId() or 0)
                fg_tid = int(u32.GetWindowThreadProcessId(fg, None) or 0) if fg else 0
                tgt_tid = int(u32.GetWindowThreadProcessId(hwnd, None) or 0)
                att_fg = False
                att_tgt = False
                try:
                    if cur_tid and fg_tid and cur_tid != fg_tid:
                        att_fg = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                    if cur_tid and tgt_tid and cur_tid != tgt_tid and tgt_tid != fg_tid:
                        att_tgt = bool(u32.AttachThreadInput(cur_tid, tgt_tid, True))
                    u32.BringWindowToTop(hwnd)
                    u32.SetForegroundWindow(hwnd)
                finally:
                    if att_tgt:
                        with suppress(Exception):
                            u32.AttachThreadInput(cur_tid, tgt_tid, False)
                    if att_fg:
                        with suppress(Exception):
                            u32.AttachThreadInput(cur_tid, fg_tid, False)
        return int(u32.GetForegroundWindow() or 0) == int(hwnd)
    except Exception:
        return False


def _find_existing_window(query: str, *, activate: bool) -> tuple[int, str]:
    """Find a visible top-level window matching `query`; only bring to foreground when `activate=True`."""
    u32, k32 = _win32_apis()
    q = query.strip().lower().removesuffix(".exe")
    if not q:
        return 0, ""
    proc_hints = _APP_PROC_HINTS.get(q, (q,))

    matched_hwnd = 0
    matched_title = ""
    own_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal matched_hwnd, matched_title
        if not u32.IsWindowVisible(hwnd) or _is_hwnd_dwm_cloaked(hwnd):
            return True
        title = _hwnd_title(u32, hwnd)
        if not title:
            return True
        pid, pname, full_path = _hwnd_proc_info(u32, k32, hwnd)
        plow = pname.lower()
        if pid == own_pid or _is_spacedive_own_process(pname, full_path):
            return True
        tlow = title.lower()
        if any(h == plow or h in tlow for h in proc_hints):
            matched_hwnd = int(hwnd)
            matched_title = title
            return False
        return True

    u32.EnumWindows(_enum_cb, 0)
    if not matched_hwnd:
        return 0, ""
    if activate:
        SW_RESTORE = 9
        if u32.IsIconic(matched_hwnd):
            u32.ShowWindow(matched_hwnd, SW_RESTORE)
        u32.SetForegroundWindow(matched_hwnd)
    return matched_hwnd, matched_title


def _switch_existing_window(query: str) -> bool:
    hwnd, _ = _find_existing_window(query, activate=True)
    return hwnd != 0


def _lookup_app_paths(exe_name: str) -> str | None:
    if "\\" in exe_name or "/" in exe_name or ":" in exe_name:
        return None
    candidates = [exe_name] if exe_name.lower().endswith(".exe") else [f"{exe_name}.exe", exe_name]
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for cand in candidates:
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{cand}"
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if isinstance(val, str) and val.strip():
                        clean_val = val.strip('"')
                        if not clean_val.startswith("\\\\") and Path(clean_val).is_file():
                            return clean_val
            except OSError:
                continue
    return None


def _lookup_start_menu_shortcut(query: str) -> str | None:
    q = query.strip().lower()
    if not q or "\\" in q or "/" in q or ":" in q:
        return None
    roots = [
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    partial: str | None = None
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.lower()
                if stem == q:
                    return str(lnk)
                if partial is None and len(q) >= 3 and q in stem:
                    partial = str(lnk)
        except OSError:
            continue
    return partial


def mask_jpeg_secure_rects(
    jpeg_bytes: bytes,
    secure_rects: list[tuple[int, int, int, int]],
    mapping: Mapping,
    jpeg_quality: int = 80,
) -> bytes:
    """Black out visible `IsPassword` rectangles in `jpeg_bytes` (FAIL-CLOSED: raises `RuntimeError` on error)."""
    if not secure_rects:
        return jpeg_bytes
    boxes: list[tuple[int, int, int, int]] = []
    for gx, gy, gw, gh in secure_rects:
        sr = scale_rect_to_frame(float(gx), float(gy), float(gw), float(gh), mapping)
        if sr is not None:
            x, y, w, h = sr
            boxes.append(
                (
                    max(0, x - 4),
                    max(0, y - 4),
                    min(mapping.shot_w, x + w + 4),
                    min(mapping.shot_h, y + h + 4),
                )
            )
    if not boxes:
        return jpeg_bytes
    try:
        with Image.open(BytesIO(jpeg_bytes)) as im:
            rgb = im.convert("RGB")
            painter = ImageDraw.Draw(rgb)
            for x1, y1, x2, y2 in boxes:
                painter.rectangle([x1, y1, x2, y2], fill=(0, 0, 0))
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=max(50, min(95, int(jpeg_quality))))
            return buf.getvalue()
    except Exception as exc:
        raise RuntimeError("mask_error") from exc


def open_windows_app(name: str, *, activate_existing: bool = True) -> str | None:
    """Hardened Windows app/folder/URI launcher:
    - Hard-refuses UNC paths (`\\\\`, `//`) to block outbound SMB/NTLM leaks & remote execution.
    - Hard-refuses raw file paths or filenames with executable/script extensions (`.bat`, `.cmd`, `.ps1`, `.exe`, ...).
    - Allows existing local directories (`explorer.exe`), allowlisted app aliases, Registry `App Paths`,
      Start Menu `.lnk` shortcuts, and validated `http`/`https`/`mailto`/`ms-settings:` URIs.
    """
    target = (name or "").strip()
    if not target:
        return "open_not_found"

    # 1. Hard-refuse UNC paths (both raw and environment-expanded)
    if target.startswith("\\\\") or target.startswith("//"):
        return "open_scheme_refused"
    expanded_str = os.path.expandvars(os.path.expanduser(target)).strip()
    if expanded_str.startswith("\\\\") or expanded_str.startswith("//"):
        return "open_scheme_refused"

    low = target.lower()
    ext_low = Path(expanded_str).suffix.lower()
    looks_like_path = ("\\" in target) or ("/" in target) or (len(expanded_str) >= 2 and expanded_str[1] == ":")

    # 2. Validate explicit URI schemes (allowlisted Windows 11 deep-links, http/https, mailto, ms-settings)
    if low in ("settings", "windows settings", "ms-settings:"):
        try:
            os.startfile("ms-settings:")  # type: ignore[attr-defined]
            return None
        except OSError:
            return "open_not_found"

    colon_idx = target.find(":")
    has_explicit_scheme = (
        colon_idx >= 2
        and target[0].isalpha()
        and all(ch.isalnum() or ch in "+-." for ch in target[:colon_idx])
    )
    if has_explicit_scheme:
        if low.startswith("bingmaps:"):
            q_part = target.partition("?")[2]
            rewritten = "https://www.bing.com/maps" + (f"?{q_part}" if q_part else "")
            if _ff_link_error(rewritten) is None:
                try:
                    os.startfile(rewritten)  # type: ignore[attr-defined]
                    return None
                except OSError:
                    return "open_invalid_url"
        scheme_err = _ff_link_error(target)
        if scheme_err is not None:
            return "open_scheme_refused" if "refused" in scheme_err else "open_invalid_url"
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return None
        except OSError:
            return "open_invalid_url"

    # 3. Refuse arbitrary file paths and raw script/executable extensions
    if ext_low in _DANGEROUS_OPEN_EXTS:
        return "open_scheme_refused"

    if looks_like_path:
        cand_dir = Path(expanded_str)
        if cand_dir.exists():
            if cand_dir.is_dir():
                try:
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                    subprocess.Popen(["explorer.exe", str(cand_dir)], creationflags=creationflags, close_fds=True)
                    return None
                except OSError:
                    return "open_not_found"
            # Existing local file (not a directory): refuse arbitrary file execution via `open`
            return "open_scheme_refused"
        if _ff_instant_link is not None:
            maybe_url = _ff_instant_link(target)
            if maybe_url is not None and (_ff_link_error is None or _ff_link_error(maybe_url) is None):
                try:
                    os.startfile(maybe_url)  # type: ignore[attr-defined]
                    return None
                except OSError:
                    return "open_invalid_url"
        return "open_scheme_refused"

    # 4. Spoken domains (e.g. "github.com")
    if _ff_instant_link is not None and "." in target and " " not in target:
        maybe_url = _ff_instant_link(target)
        if maybe_url is not None:
            url_err = _ff_link_error(maybe_url) if _ff_link_error is not None else None
            if url_err is not None:
                return url_err
            try:
                os.startfile(maybe_url)  # type: ignore[attr-defined]
                return None
            except OSError:
                return "open_invalid_url"

    # 5. Safe user folder aliases
    folder_aliases = {
        "downloads": Path.home() / "Downloads",
        "documents": Path.home() / "Documents",
        "desktop": Path.home() / "Desktop",
        "pictures": Path.home() / "Pictures",
    }
    if low in folder_aliases:
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.Popen(["explorer.exe", str(folder_aliases[low])], creationflags=creationflags, close_fds=True)
            return None
        except OSError:
            return "open_not_found"

    # 6. Existing window match
    found_hwnd, _ = _find_existing_window(target, activate=activate_existing)
    if found_hwnd:
        return None

    # 7. Allowlisted app aliases (note: `taskmgr` intentionally excluded from auto-elevating alias)
    aliases = {
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "calc": "calc.exe",
        "explorer": "explorer.exe",
        "file explorer": "explorer.exe",
        "files": "explorer.exe",
        "terminal": "wt.exe",
        "windows terminal": "wt.exe",
        "wt": "wt.exe",
        "paint": "mspaint.exe",
        "mspaint": "mspaint.exe",
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "edge": "msedge.exe",
        "microsoft edge": "msedge.exe",
        "spotify": "spotify.exe",
        "code": "code",
        "vscode": "code",
        "visual studio code": "code",
    }
    alias_exe = aliases.get(low)
    resolved = (
        (_lookup_app_paths(alias_exe) if alias_exe else None)
        or (shutil.which(alias_exe) if alias_exe else None)
        or _lookup_app_paths(target)
        or _lookup_start_menu_shortcut(target)
        or alias_exe
    )
    if not resolved:
        return "open_not_found"

    try:
        os.startfile(resolved)  # type: ignore[attr-defined]
        return None
    except OSError:
        return "open_not_found"


_TV_INTERVAL_RE = re.compile(r"^[1-9]\d{0,2}[mhdwMHDW]?$")
_ORDER_INPUT_KEYWORDS_RE = re.compile(
    r"\b(?:order|qty|quantity|amount|units|lots?|price|limit|stop|take\s*profit|stop\s*loss|chat|comment|message|search|cari|jumlah|harga)\b",
    re.I,
)
_TEXT_FOCUS_ROLES: frozenset[str] = frozenset(
    {
        "field",
        "edit",
        "textfield",
        "axtextfield",
        "axtextarea",
        "axsearchfield",
        "combobox",
        "axcombobox",
        "document",
    }
)
_RULER_FONT_CACHE: Any = None


def _get_ruler_font() -> Any:
    global _RULER_FONT_CACHE
    if _RULER_FONT_CACHE is not None:
        return _RULER_FONT_CACHE
    for cand in (
        r"C:\Windows\Fonts\consolab.ttf",
        r"C:\Windows\Fonts\consola.ttf",
        r"C:\Windows\Fonts\seguisb.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ):
        if os.path.isfile(cand):
            with suppress(Exception):
                _RULER_FONT_CACHE = ImageFont.truetype(cand, 12)
                return _RULER_FONT_CACHE
    _RULER_FONT_CACHE = ImageFont.load_default()
    return _RULER_FONT_CACHE


def _stamp_chart_crop_ruler(
    raw_b64: str,
    *,
    oy: int,
    ch: int,
    mapping: Mapping,
) -> tuple[str, list[int]]:
    """Stamp subtle crisp horizontal `Y=...` frame-coordinate ticks along the left edge of a 1:1 HiDPI chart strip."""
    raw_bytes = base64.b64decode(raw_b64)
    with Image.open(BytesIO(raw_bytes)) as src_im:
        im = src_im.convert("RGB")
    cw, actual_h = im.size
    ch = actual_h
    painter = ImageDraw.Draw(im)
    font = _get_ruler_font()

    shot_h = max(1, int(mapping.shot_h))
    height_pt = max(1.0, float(mapping.height_pt))
    origin_y = float(mapping.origin_y)

    # Compute visible frame Y range covered by [oy, oy + ch]
    y_top_frame = max(0, int(math.floor(((oy - origin_y) / height_pt) * shot_h)))
    y_bot_frame = min(shot_h, int(math.ceil(((oy + ch - origin_y) / height_pt) * shot_h)))

    # Subtle dark left spine (2px) so ticks pop against both light and dark TradingView themes
    painter.rectangle([0, 0, 2, ch - 1], fill=(10, 15, 26))

    start_y = (y_top_frame // 25) * 25
    for fy in range(max(0, start_y), y_bot_frame + 1, 25):
        gy = origin_y + (float(fy) / float(shot_h)) * height_pt
        ly = int(round(gy - oy))
        if ly < 2 or ly >= ch - 2:
            continue
        is_major = (fy % 50) == 0
        if is_major:
            tick_len = min(20, max(10, cw // 10))
            painter.line([(0, ly - 1), (tick_len, ly - 1)], fill=(10, 15, 26), width=1)
            painter.line([(0, ly + 1), (tick_len, ly + 1)], fill=(10, 15, 26), width=1)
            painter.line([(0, ly), (tick_len, ly)], fill=(56, 189, 248), width=1)
            lbl = f"Y={fy}"
            tx = tick_len + 3
            ty = max(1, min(ch - 15, ly - 7))
            pill_w = min(cw - 2, tx + 6 * len(lbl) + 6)
            if pill_w > tx + 12:
                painter.rectangle([tx - 2, ty - 1, pill_w, ty + 13], fill=(10, 15, 26))
                painter.text((tx, ty), lbl, fill=(248, 250, 252), font=font)
        else:
            minor_len = min(10, max(6, cw // 18))
            painter.line([(0, ly - 1), (minor_len, ly - 1)], fill=(10, 15, 26), width=1)
            painter.line([(0, ly), (minor_len, ly)], fill=(148, 163, 184), width=1)

    buf = BytesIO()
    im.save(buf, format="JPEG", quality=92, subsampling=0)
    return base64.b64encode(buf.getvalue()).decode("ascii"), [y_top_frame, y_bot_frame]


def _extract_capcut_text_preview(raw_content: Any) -> str:
    if not isinstance(raw_content, str) or not raw_content.strip():
        return ""
    s = raw_content.strip()
    if s.startswith("{"):
        with suppress(Exception):
            obj = json.loads(s)
            if isinstance(obj, dict) and isinstance(obj.get("text"), str):
                return spacedive_win_patch.sanitize_untrusted_uia_text(obj["text"], max_len=100)
    return spacedive_win_patch.sanitize_untrusted_uia_text(s, max_len=100)


_CAPCUT_DRAFTS_CACHE: dict[tuple[int, int, str, int], dict[str, Any]] = {}


def _fast_clean_draft_str(val: Any, max_len: int = 80) -> str:
    if not isinstance(val, str) or not val:
        return ""
    s = " ".join(val.replace("<<<", " ").replace(">>>", " ").split())
    return "".join(ch for ch in s if ch.isprintable())[:max_len]


def _inspect_capcut_drafts(target: str = "", limit: int = 15) -> dict[str, Any]:
    """Read-only `<8ms` inspector for CapCut Desktop v9.5.0 `root_meta_info.json` + `draft_content.json`."""
    t0 = time.perf_counter()
    local_app = os.environ.get("LOCALAPPDATA", "")
    draft_root = Path(local_app) / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft"
    root_meta_file = draft_root / "root_meta_info.json"
    try:
        root_stat = root_meta_file.stat()
    except OSError:
        return {
            "ok": True,
            "domain": "canvas",
            "action": "capcut_drafts",
            "installed": False,
            "draft_root": str(draft_root),
            "drafts": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    try:
        meta_obj = json.loads(root_meta_file.read_bytes())
    except Exception as exc:
        return {
            "ok": False,
            "domain": "canvas",
            "action": "capcut_drafts",
            "error": f"capcut_meta_read_error: {exc}",
        }

    all_store = [
        item
        for item in (meta_obj.get("all_draft_store") or [])
        if isinstance(item, dict) and not item.get("tm_draft_removed")
    ]
    all_store.sort(key=lambda x: int(x.get("tm_draft_modified") or 0), reverse=True)
    cap = max(1, min(50, int(limit or 15)))
    q = (target or "").strip().lower()

    chosen_meta: dict[str, Any] | None = None
    if q:
        chosen_meta = next(
            (
                e
                for e in all_store
                if str(e.get("draft_name") or "").strip().lower() == q
                or str(e.get("draft_id") or "").strip().lower() == q
            ),
            None,
        )
        if chosen_meta is None:
            chosen_meta = next(
                (
                    e
                    for e in all_store
                    if q in str(e.get("draft_name") or "").strip().lower()
                    or q in str(e.get("draft_fold_path") or "").strip().lower()
                ),
                None,
            )
    elif all_store:
        chosen_meta = all_store[0]

    content_file: Path | None = None
    content_mtime_ns = 0
    fold_str = ""
    if chosen_meta is not None:
        fold_str = str(chosen_meta.get("draft_fold_path") or "")
        raw_jf = str(chosen_meta.get("draft_json_file") or "").strip()
        for cand_str in (
            raw_jf,
            os.path.join(fold_str, "draft_content.json") if fold_str else "",
            os.path.join(fold_str, "draft_info.json") if fold_str else "",
        ):
            if not cand_str:
                continue
            try:
                st_c = os.stat(cand_str)
                content_file = Path(cand_str)
                content_mtime_ns = int(st_c.st_mtime_ns)
                break
            except OSError:
                continue

    cache_key = (int(root_stat.st_mtime_ns), content_mtime_ns, q, cap)
    cached = _CAPCUT_DRAFTS_CACHE.get(cache_key)
    if cached is not None:
        out_cached = dict(cached)
        out_cached["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return out_cached

    draft_list: list[dict[str, Any]] = []
    for entry in all_store[:cap]:
        dur_us = int(entry.get("tm_duration") or 0)
        draft_list.append(
            {
                "draft_id": str(entry.get("draft_id") or ""),
                "name": _fast_clean_draft_str(entry.get("draft_name") or "Untitled", max_len=80),
                "duration_s": round(dur_us / 1_000_000.0, 3),
                "modified_us": int(entry.get("tm_draft_modified") or 0),
                "folder": str(entry.get("draft_fold_path") or ""),
            }
        )

    active_detail: dict[str, Any] | None = None
    if chosen_meta is not None:
        active_detail = {
            "draft_id": str(chosen_meta.get("draft_id") or ""),
            "name": _fast_clean_draft_str(chosen_meta.get("draft_name") or "Untitled", max_len=80),
            "folder": fold_str,
            "content_file": str(content_file) if content_file else "",
        }
        if content_file is not None:
            with suppress(Exception):
                c_obj = json.loads(content_file.read_bytes())
                canvas_cfg = c_obj.get("canvas_config") if isinstance(c_obj.get("canvas_config"), dict) else {}
                dur_us_c = int(c_obj.get("duration") or chosen_meta.get("tm_duration") or 0)
                tracks_raw = [tr for tr in (c_obj.get("tracks") or []) if isinstance(tr, dict)]
                track_counts: dict[str, int] = {}
                tracks_summary: list[dict[str, Any]] = []
                total_segments = 0
                for t_idx, tr in enumerate(tracks_raw[:24]):
                    t_type = str(tr.get("type") or "unknown")
                    segs = tr.get("segments") if isinstance(tr.get("segments"), list) else []
                    track_counts[t_type] = track_counts.get(t_type, 0) + 1
                    total_segments += len(segs)
                    end_us = 0
                    if segs:
                        last_sg = segs[-1]
                        if isinstance(last_sg, dict) and isinstance(last_sg.get("target_timerange"), dict):
                            ttr = last_sg["target_timerange"]
                            end_us = int(ttr.get("start", 0)) + int(ttr.get("duration", 0))
                    tracks_summary.append(
                        {
                            "index": t_idx,
                            "type": t_type,
                            "segments": len(segs),
                            "span_s": round(end_us / 1_000_000.0, 3),
                        }
                    )
                mats = c_obj.get("materials") if isinstance(c_obj.get("materials"), dict) else {}
                texts_list = mats.get("texts") if isinstance(mats.get("texts"), list) else []
                texts_preview = [
                    tp
                    for tp in (_extract_capcut_text_preview(tx.get("content")) for tx in texts_list[:16] if isinstance(tx, dict))
                    if tp
                ][:12]
                active_detail.update(
                    {
                        "resolution": [int(canvas_cfg.get("width") or 0), int(canvas_cfg.get("height") or 0)],
                        "ratio": str(canvas_cfg.get("ratio") or ""),
                        "fps": float(c_obj.get("fps") or 30.0),
                        "duration_us": dur_us_c,
                        "duration_s": round(dur_us_c / 1_000_000.0, 3),
                        "track_counts": track_counts,
                        "total_tracks": len(tracks_raw),
                        "total_segments": total_segments,
                        "tracks": tracks_summary,
                        "materials_counts": {
                            "videos": len(mats.get("videos") or []) if isinstance(mats.get("videos"), list) else 0,
                            "audios": len(mats.get("audios") or []) if isinstance(mats.get("audios"), list) else 0,
                            "texts": len(texts_list),
                            "effects": len(mats.get("video_effects") or []) if isinstance(mats.get("video_effects"), list) else 0,
                        },
                        "texts_preview": texts_preview,
                    }
                )

    result_payload = {
        "ok": True,
        "domain": "canvas",
        "action": "capcut_drafts",
        "installed": True,
        "draft_root": str(draft_root),
        "total_drafts": len(all_store),
        "drafts": draft_list,
        "active_draft": active_detail,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
    if len(_CAPCUT_DRAFTS_CACHE) >= 8:
        _CAPCUT_DRAFTS_CACHE.clear()
    _CAPCUT_DRAFTS_CACHE[cache_key] = result_payload
    return result_payload


def _fallback_bg_stroke(hwnd_hint: int, pts: list[tuple[float, float]]) -> str | None:
    """Non-cursor background `WM_LBUTTONDOWN` -> `WM_MOUSEMOVE` -> `WM_LBUTTONUP` stroke with guaranteed release."""
    if not pts:
        return None
    u32, _ = _win32_apis()
    sx0, sy0 = int(round(pts[0][0])), int(round(pts[0][1]))
    hwnd = _deepest_hwnd_at(u32, sx0, sy0)
    if not hwnd and hwnd_hint > 0 and u32.IsWindow(hwnd_hint):
        hwnd = int(hwnd_hint)
    if not hwnd:
        return "no_target_app"
    WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
    MK_LBUTTON = 0x0001
    p0 = wintypes.POINT(sx0, sy0)
    u32.ScreenToClient(hwnd, ctypes.byref(p0))
    last_lp = _pack_lparam_xy(p0.x, p0.y)
    u32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, last_lp)
    try:
        stride = max(1, len(pts) // 96)
        for idx in range(1, len(pts), stride):
            pt = wintypes.POINT(int(round(pts[idx][0])), int(round(pts[idx][1])))
            u32.ScreenToClient(hwnd, ctypes.byref(pt))
            last_lp = _pack_lparam_xy(pt.x, pt.y)
            u32.PostMessageW(hwnd, WM_MOUSEMOVE, MK_LBUTTON, last_lp)
        pe = wintypes.POINT(int(round(pts[-1][0])), int(round(pts[-1][1])))
        u32.ScreenToClient(hwnd, ctypes.byref(pe))
        last_lp = _pack_lparam_xy(pe.x, pe.y)
        u32.PostMessageW(hwnd, WM_MOUSEMOVE, MK_LBUTTON, last_lp)
    finally:
        u32.PostMessageW(hwnd, WM_LBUTTONUP, 0, last_lp)
    return None


def _set_clipboard_png_fallback(png_b64: str) -> str | None:
    """STA PowerShell fallback for setting a PNG on Windows clipboard if SpacediveUia.exe is absent."""
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms, System.Drawing; "
        "$b64 = [Console]::In.ReadToEnd().Trim(); "
        "$bytes = [Convert]::FromBase64String($b64); "
        "$ms = New-Object System.IO.MemoryStream(,$bytes); "
        "$img = [System.Drawing.Image]::FromStream($ms); "
        "[System.Windows.Forms.Clipboard]::SetImage($img); "
        "$img.Dispose(); $ms.Dispose()"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_script],
            input=png_b64,
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=creationflags,
        )
        return None if res.returncode == 0 else "clipboard_failed"
    except Exception as exc:
        log_err(f"Clipboard fallback error: {exc}")
        return "clipboard_failed"


# ------------------------------------ Demand-Driven 0% Idle CPU & Per-HWND Capturer
class DemandDrivenCapturer(Capturer):
    """Demand-driven `Capturer` achieving `0.0%` CPU / `0 FPS` while idle, instant `<1ms` wakeup on demand,
    fail-closed `IsPassword` blackout, and Per-HWND occlusion-free `capture_window_jpeg` in Background `Private Mode`.
    """

    def __init__(
        self,
        bridge: "SpacediveSessionBridge",
        backend: Any,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing,
        *,
        fps: float = 6.0,
        max_edge: int = 1920,
        jpeg_quality: int = 82,
        gate: ChangeGate | None = None,
    ) -> None:
        super().__init__(
            backend,
            display,
            clock,
            ring,
            fps=fps,
            max_edge=max_edge,
            jpeg_quality=jpeg_quality,
            gate=gate,
        )
        self._bridge = bridge
        self._wake_event = threading.Event()
        self._active_until = time.monotonic() + 3.5
        self._grab_arity = 2
        with suppress(Exception):
            sig = inspect.signature(backend.grab)
            params = [
                p
                for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
            if not has_varargs and len(params) < 2:
                self._grab_arity = 1

    def wake(self, duration_s: float = 12.0) -> None:
        self._active_until = max(self._active_until, time.monotonic() + max(0.5, float(duration_s)))
        set_paused = getattr(self.backend, "set_paused", None)
        if callable(set_paused):
            with suppress(Exception):
                set_paused(False)
        self._wake_event.set()

    def _should_stay_awake(self) -> bool:
        b = self._bridge
        return (
            time.monotonic() < self._active_until
            or b.task_active
            or b.live_active
            or bool(b.active_cmd_ids)
        )

    def _grab_display_image(self) -> Image.Image:
        if self._grab_arity >= 2:
            img = self.backend.grab(self.display, self.max_edge)
        else:
            img = self.backend.grab(self.display)
        if max(img.width, img.height) > self.max_edge:
            img = downscale(img, self.max_edge)
        return img

    def capture_once(self) -> Frame | None:
        b = self._bridge
        t = self.clock.now()
        t0 = time.monotonic()

        # Per-HWND Occlusion-Free Background `Private Mode` capture
        if b.mode == "background" and b.bg_target_hwnd > 0 and _capture_window_jpeg is not None:
            u32, _ = _win32_apis()
            if not u32.IsWindow(b.bg_target_hwnd):
                b.clear_bg_target_hwnd()
            else:
                win_cap = _capture_window_jpeg(
                    int(b.bg_target_hwnd),
                    max_edge=self.max_edge,
                    jpeg_quality=self.jpeg_quality,
                    secure_rects=list(b.secure_rects),
                )
                if win_cap is not None:
                    jpeg_bytes, out_w, out_h, (wx, wy, ww, wh) = win_cap
                    t1 = time.monotonic()
                    self.stats["grabs"] += 1
                    self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
                    prev = self.ring.newest()
                    if prev is not None and prev.jpeg == jpeg_bytes and (t - prev.t) < 2.0:
                        prev.meta["verified_t"] = t
                        return None
                    self.stats["kept"] += 1
                    win_disp = DisplayGeometry(
                        int(self.display.display_id),
                        float(wx),
                        float(wy),
                        float(max(1, ww)),
                        float(max(1, wh)),
                        float(self.display.scale),
                    )
                    frame = Frame(
                        jpeg=jpeg_bytes,
                        width=int(out_w),
                        height=int(out_h),
                        t=t,
                        display=win_disp,
                        changed=(prev is None or prev.jpeg != jpeg_bytes),
                        meta={
                            "grab_ms": self.stats["grab_ms"],
                            "encode_ms": 0.0,
                            "backend": "wgc_window",
                            "region": [int(wx), int(wy), int(ww), int(wh)],
                        },
                    )
                    b._capture_hold_reason = None
                    self.ring.push(frame)
                    if self.on_frame:
                        self.on_frame(frame)
                    return frame

        # Refresh display dynamically if `cfg.display == 0` (cursor-following multi-monitor)
        if getattr(b.cfg, "display", 0) == 0:
            with suppress(Exception):
                cur_disp = pick_display(0)
                if (cur_disp.display_id, cur_disp.x, cur_disp.y, cur_disp.width_pt) != (
                    self.display.display_id,
                    self.display.x,
                    self.display.y,
                    self.display.width_pt,
                ):
                    self.display = cur_disp

        img = self._grab_display_image()
        t1 = time.monotonic()
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        if not keep:
            newest = self.ring.newest()
            if newest is not None:
                newest.meta["verified_t"] = t
            b._capture_hold_reason = None
            return None

        # When fallback MSSBackend is in use (no SpacediveSmartBackend), black out `secure_rects` BEFORE encoding!
        if _SpacediveSmartBackend is None and b.secure_rects:
            dummy_map = Mapping(
                img.width,
                img.height,
                self.display.x,
                self.display.y,
                self.display.width_pt,
                self.display.height_pt,
                self.display.display_id,
            )
            boxes: list[tuple[int, int, int, int]] = []
            for gx, gy, gw, gh in list(b.secure_rects):
                sr = scale_rect_to_frame(float(gx), float(gy), float(gw), float(gh), dummy_map)
                if sr is not None:
                    boxes.append((max(0, sr[0] - 4), max(0, sr[1] - 4), min(img.width, sr[0] + sr[2] + 4), min(img.height, sr[1] + sr[3] + 4)))
            if boxes:
                try:
                    img = img.copy()
                    painter = ImageDraw.Draw(img)
                    for x1, y1, x2, y2 in boxes:
                        painter.rectangle([x1, y1, x2, y2], fill=(0, 0, 0))
                except Exception as exc:
                    raise RuntimeError("mask_error") from exc

        jpeg = encode_jpeg(img, self.jpeg_quality)
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=self.display,
            changed=changed,
            diff=round(score, 2),
            meta={
                "grab_ms": self.stats["grab_ms"],
                "encode_ms": self.stats["encode_ms"],
                "backend": getattr(self.backend, "name", "spacedive-smart"),
            },
        )
        b._capture_hold_reason = None
        self.ring.push(frame)
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        set_paused = getattr(self.backend, "set_paused", None)
        while not self._stop.is_set():
            if not self._should_stay_awake() and self.ring.newest() is not None:
                if callable(set_paused):
                    with suppress(Exception):
                        set_paused(True)
                self._wake_event.clear()
                if not self._should_stay_awake():
                    self._wake_event.wait(timeout=0.50)
                continue

            if callable(set_paused):
                with suppress(Exception):
                    set_paused(False)
            start = time.monotonic()
            try:
                self.capture_once()
            except RuntimeError as exc:
                self.stats["errors"] += 1
                self.last_error = str(exc)
                if "mask_error" in str(exc):
                    self._bridge._capture_hold_reason = "mask_error"
            except Exception as exc:
                self.stats["errors"] += 1
                self.last_error = str(exc)
                self._bridge._capture_hold_reason = "capture_unavailable"
            elapsed = time.monotonic() - start
            self._stop.wait(max(0.0, period - elapsed))


# --------------------------------------------------- SpacediveUia.exe JSON IPC
class SpacediveUiaClient:
    """Lock-safe persistent async JSON-lines IPC client for `bin\\SpacediveUia.exe`.

    Never releases `_req_lock` while an unanswered request remains in-flight on stdin,
    and automatically restarts `SpacediveUia.exe` after 2 consecutive timeouts.
    """

    def __init__(self, exe_path: Path = UIA_EXE) -> None:
        self.exe_path = exe_path
        self.proc: asyncio.subprocess.Process | None = None
        self._start_lock = asyncio.Lock()
        self._req_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._seq = 0
        self._mtime_ns: int | None = None
        self._consecutive_timeouts = 0

    async def ensure_started(self) -> bool:
        if not self.exe_path.is_file():
            return False
        async with self._start_lock:
            try:
                cur_mtime = self.exe_path.stat().st_mtime_ns
            except OSError:
                return False
            if self.proc is not None and self.proc.returncode is None:
                if self._mtime_ns == cur_mtime:
                    return True
                await self._stop_unlocked()

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    str(self.exe_path),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    creationflags=creationflags,
                    limit=4 << 20,
                )
                _assign_pid_to_bridge_job(self.proc.pid)
                self._mtime_ns = cur_mtime
                self._consecutive_timeouts = 0
                self._reader_task = asyncio.create_task(self._read_stdout(self.proc))
                self._stderr_task = asyncio.create_task(self._drain_stderr(self.proc))
                return True
            except Exception as exc:
                log_err(f"Failed to start SpacediveUia.exe: {exc}")
                self.proc = None
                return False

    async def _read_stdout(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                req_id = str(msg.get("id", ""))
                fut = self._pending.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except Exception as exc:
            log_err(f"SpacediveUia stdout reader ended: {exc}")
        finally:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.cancel()
            self._pending.clear()

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    log_err(f"[SpacediveUia] {text}")
        except Exception:
            pass

    async def _force_restart_unlocked(self, reason: str) -> None:
        log_err(f"Restarting SpacediveUia.exe ({reason}) to prevent stdin pipe desync")
        async with self._start_lock:
            await self._stop_unlocked()
        self._consecutive_timeouts = 0

    async def request(
        self,
        op: str,
        timeout: float = 2.8,
        *,
        lock_timeout: float | None = None,
        **params: Any,
    ) -> dict[str, Any] | None:
        if not await self.ensure_started():
            return None
        if lock_timeout is not None:
            try:
                async with asyncio.timeout(lock_timeout):
                    await self._req_lock.acquire()
            except TimeoutError:
                return None
        else:
            await self._req_lock.acquire()

        try:
            proc = self.proc
            if proc is None or proc.stdin is None or proc.returncode is not None:
                if not await self.ensure_started():
                    return None
                proc = self.proc
                if proc is None or proc.stdin is None or proc.returncode is not None:
                    return None

            self._seq += 1
            req_id = f"uia_{self._seq}"
            payload = {"id": req_id, "op": op, **params}
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._pending[req_id] = fut
            wrote_stdin = False
            try:
                data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
                proc.stdin.write(data)
                wrote_stdin = True
                await proc.stdin.drain()
                async with asyncio.timeout(timeout):
                    reply = await asyncio.shield(fut)
                self._consecutive_timeouts = 0
                return reply
            except TimeoutError:
                self._consecutive_timeouts += 1
                log_err(
                    f"SpacediveUia op={op!r} timed out after {timeout:.2f}s "
                    f"(consecutive={self._consecutive_timeouts})"
                )
                if wrote_stdin and not fut.done():
                    if self._consecutive_timeouts >= 2:
                        await self._force_restart_unlocked(f"{self._consecutive_timeouts} consecutive timeouts")
                    else:
                        # Hold `_req_lock` briefly to let single-threaded C# finish draining its current line;
                        # if still wedged, restart SpacediveUia.exe BEFORE releasing `_req_lock`!
                        try:
                            async with asyncio.timeout(0.45):
                                await asyncio.shield(fut)
                            self._consecutive_timeouts = 0
                        except (TimeoutError, asyncio.CancelledError, Exception):
                            await self._force_restart_unlocked(f"wedged stdin on op={op!r}")
                return None
            except asyncio.CancelledError:
                if wrote_stdin and not fut.done():
                    try:
                        async with asyncio.timeout(0.35):
                            await asyncio.shield(fut)
                    except (TimeoutError, asyncio.CancelledError, Exception):
                        await self._force_restart_unlocked(f"cancelled mid-flight op={op!r}")
                raise
            except Exception as exc:
                log_err(f"SpacediveUia op={op!r} failed: {type(exc).__name__}: {exc}")
                if wrote_stdin and not fut.done():
                    await self._force_restart_unlocked(f"pipe error on op={op!r}")
                return None
            finally:
                self._pending.pop(req_id, None)
        finally:
            self._req_lock.release()

    async def _stop_unlocked(self) -> None:
        proc, self.proc = self.proc, None
        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
        self._reader_task = None
        self._stderr_task = None
        if proc is not None:
            with suppress(Exception):
                if proc.stdin is not None:
                    proc.stdin.close()
                if proc.returncode is None:
                    proc.kill()
                    with suppress(TimeoutError):
                        async with asyncio.timeout(0.8):
                            await proc.wait()

    async def close(self) -> None:
        async with self._start_lock:
            await self._stop_unlocked()


# --------------------------------------------------------- Session Bridge
class SpacediveSessionBridge:
    def __init__(self, port: int = DEFAULT_PORT, mode: str = "background") -> None:
        self.port = port
        self.ws_url = f"ws://127.0.0.1:{self.port}/v1/session"
        self.cfg = load_config()
        self.clock = SessionClock()
        self.ring = FrameRing(self.cfg.ring_size)
        self.killswitch = KillSwitch()
        self.live_backend = make_input_backend(True)
        self.dry_backend = make_input_backend(False)
        self.live_executor = Executor(self.live_backend, self.clock, self.killswitch, live=True)
        self.dry_executor = Executor(self.dry_backend, self.clock, self.killswitch, live=False)
        self.uia = SpacediveUiaClient()
        self.ws: Any = None
        self.mode = mode if mode in VALID_MODES else "background"
        self.user_consented_drive: bool = self.mode == "drive"
        self.running = True
        self.last_tip: tuple[float, float] = _safe_cursor_position() or (400.0, 300.0)
        self.last_cmd_id: str = ""
        self.last_bg_target: tuple[int, int] | None = None
        self.bg_target_hwnd: int = 0
        self.bg_target_title: str = ""
        self.active_cmd_ids: list[str] = []
        self._cmd_lock = asyncio.Lock()
        self.secure_rects: list[tuple[int, int, int, int]] = []
        self._secure_rects_updated_t: float = -1.0
        self.last_ax_elements: list[dict[str, Any]] = []
        self._ax_table_seq: int = 0
        self.element_tables: dict[str, _BridgeElementTable] = {}
        self.latest_table_id: str = ""
        self.mouse_takeover_yield: bool = True
        self.speed_level: int = 3
        self.speed_scale: float = 1.0
        self._actively_driving_cursor: bool = False
        self._last_synthetic_xy: tuple[float, float] | None = None
        self._last_uipi_error: bool = False
        self._uipi_paused_active: bool = False
        self._capture_hold_reason: str | None = None
        self._human_move_window_t: float = 0.0
        self._human_move_accum_px: float = 0.0
        self._last_human_sample_xy: tuple[float, float] | None = None
        self._takeover_in_flight: bool = False
        self.task_active: bool = False
        self.live_active: bool = False
        self.session_memory_text: str = DEFAULT_SESSION_MEMORY
        self.owner_token: str | None = None
        self.saved_routines: list[dict[str, Any]] = []
        self.preferred_port: int = port
        self.smart_backend: Any = None
        self.capturer: DemandDrivenCapturer | None = None
        self.monitor: UserInputMonitor | None = None
        self.brain_proc: subprocess.Popen | None = None
        self._stdin_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._frame_send_lock = asyncio.Lock()
        self._last_sent_seq: int = 0
        self._prev_sent_thumb: Image.Image | None = None
        self._speech_onset_pointer: tuple[float, float, float] | None = None
        self._last_voice_prewarm_t: float = 0.0
        self._voice_partial_task: asyncio.Task[None] | None = None
        self._audio_seq: int = 0
        self._live_audio_rate: int = 24000
        self._speculative_ax_cache: tuple[float, int, dict[str, Any]] | None = None
        self._speculative_window_cache: tuple[float, str, dict[str, Any]] | None = None
        self._active_temporal_echo: dict[str, Any] | None = None
        self._last_canvas_roi_frame: tuple[int, int, int, int] | None = None
        self.last_menu_items_by_n: dict[int, dict[str, Any]] = {}
        self._pending_confirm_id: str = ""

    def wake_capture(self, duration_s: float = 12.0) -> None:
        if self.capturer is not None:
            self.capturer.wake(duration_s)

    def set_bg_target_hwnd(self, hwnd: int, title: str = "") -> None:
        clean_hwnd = int(hwnd or 0)
        clean_title = str(title or "").strip()[:160]
        if clean_hwnd <= 0:
            self.clear_bg_target_hwnd()
            return
        changed = (self.bg_target_hwnd != clean_hwnd) or (self.bg_target_title != clean_title)
        self.bg_target_hwnd = clean_hwnd
        self.bg_target_title = clean_title
        if changed:
            emit_ui("pip_target", hwnd=self.bg_target_hwnd, title=self.bg_target_title, active=True)
        self.wake_capture(15.0)

    def clear_bg_target_hwnd(self) -> None:
        was_active = self.bg_target_hwnd != 0
        self.bg_target_hwnd = 0
        self.bg_target_title = ""
        if was_active:
            emit_ui("pip_target", hwnd=0, title="", active=False)

    def _flight_dur(self, x1: float, y1: float, x2: float, y2: float) -> float:
        return flight_duration(x1, y1, x2, y2, speed_scale=self.speed_scale)

    def start_capture_and_hooks(self, loop: asyncio.AbstractEventLoop) -> None:
        display = pick_display(self.cfg.display)
        if _SpacediveSmartBackend is not None:
            self.smart_backend = _SpacediveSmartBackend(lambda: list(self.secure_rects))
            cap_backend = self.smart_backend
        else:
            self.smart_backend = None
            cap_backend = make_backend("auto", self.cfg.exclude_bundle_ids)

        self.capturer = DemandDrivenCapturer(
            self,
            cap_backend,
            display,
            self.clock,
            self.ring,
            fps=self.cfg.fps,
            max_edge=self.cfg.max_edge,
            jpeg_quality=self.cfg.jpeg_quality,
            gate=ChangeGate(self.cfg.change_threshold, self.cfg.heartbeat_s),
        )
        self.capturer.start()

        def on_kill() -> None:
            loop.call_soon_threadsafe(asyncio.create_task, self.handle_escape_killswitch())

        def on_user_input(kind: str, _keycode: int | None, at: float) -> None:
            self._on_physical_user_input(loop, kind, at)

        self.monitor = UserInputMonitor(self.killswitch, on_user_input=on_user_input, on_kill=on_kill).start()

    def _on_physical_user_input(self, loop: asyncio.AbstractEventLoop, kind: str, at: float) -> None:
        """Detect physical mouse nudge (`>=110px` in `300ms`) or physical mouse click during `drive`."""
        if (
            self._takeover_in_flight
            or not self.mouse_takeover_yield
            or self.mode != "drive"
            or not (self._actively_driving_cursor or bool(self.active_cmd_ids))
        ):
            self._human_move_accum_px = 0.0
            self._last_human_sample_xy = None
            return

        if kind == "mouse_down":
            self._takeover_in_flight = True
            self.killswitch.trigger("mouse takeover")
            loop.call_soon_threadsafe(asyncio.create_task, self.handle_mouse_takeover())
            return

        if kind in ("mouse_move", "mouse_drag"):
            cur = _safe_cursor_position()
            if cur is None:
                return
            cx, cy = cur
            if (at - self._human_move_window_t) > MOUSE_TAKEOVER_WINDOW_S or self._last_human_sample_xy is None:
                self._human_move_window_t = at
                self._human_move_accum_px = 0.0
                anchor = self._last_synthetic_xy if self._last_synthetic_xy is not None else (cx, cy)
                self._last_human_sample_xy = (cx, cy)
                step_d = math.hypot(cx - anchor[0], cy - anchor[1])
                if step_d <= 900.0:
                    self._human_move_accum_px += step_d
            else:
                prev_x, prev_y = self._last_human_sample_xy
                self._last_human_sample_xy = (cx, cy)
                self._human_move_accum_px += math.hypot(cx - prev_x, cy - prev_y)

            if self._human_move_accum_px >= MOUSE_TAKEOVER_DISTANCE_PX:
                self._takeover_in_flight = True
                self._human_move_accum_px = 0.0
                self._last_human_sample_xy = None
                self.killswitch.trigger("mouse takeover")
                loop.call_soon_threadsafe(asyncio.create_task, self.handle_mouse_takeover())

    async def handle_mouse_takeover(self) -> None:
        """Yield cursor immediately to the user when physical mouse movement overrides `drive`."""
        try:
            released = list(self.live_executor.held.keys)
            if self.live_executor.held.button:
                released.append(f"mouse_{self.live_executor.held.button}")
            nack_cmd_ids = list(self.active_cmd_ids)
            with suppress(OSError):
                self.live_executor.release_all()
            emit_ui("escape", message="Paused (Mouse Takeover)")
            if self.ws is not None:
                with suppress(Exception):
                    await self.send_ws(
                        "computer.input.nack",
                        scope="user-input",
                        cmd_ids=nack_cmd_ids,
                        released=released,
                    )
            await asyncio.sleep(0.035)
            self.killswitch = KillSwitch()
            self.live_executor.killswitch = self.killswitch
            self.dry_executor.killswitch = self.killswitch
            if self.monitor is not None:
                self.monitor.killswitch = self.killswitch
        finally:
            self._takeover_in_flight = False

    async def handle_escape_killswitch(self) -> None:
        released = list(self.live_executor.held.keys)
        if self.live_executor.held.button:
            released.append(f"mouse_{self.live_executor.held.button}")
        nack_cmd_ids = list(self.active_cmd_ids)
        with suppress(OSError):
            self.live_executor.release_all()
        emit_ui("escape", message="Paused (Esc x2)")
        if self.ws is not None:
            with suppress(Exception):
                await self.send_ws(
                    "computer.input.nack",
                    scope="escape",
                    cmd_ids=nack_cmd_ids,
                    released=released,
                )
        await asyncio.sleep(0.03)
        self.killswitch = KillSwitch()
        self.live_executor.killswitch = self.killswitch
        self.dry_executor.killswitch = self.killswitch
        if self.monitor is not None:
            self.monitor.killswitch = self.killswitch

    async def _interruptible_sleep(self, duration_s: float) -> bool:
        """Sleep up to `duration_s`, returning `False` within <14ms if `Esc x2` tripped."""
        deadline = time.perf_counter() + max(0.0, duration_s)
        while True:
            if self.killswitch.stopped:
                return False
            rem = deadline - time.perf_counter()
            if rem <= 0:
                return True
            await asyncio.sleep(min(rem, 0.014))

    def _check_uipi_cursor_takeover(self) -> tuple[float, float] | None:
        """UIPI-immune `GetCursorPos()` check before every Bezier step:
        - Returns `None` if UAC Secure Desktop blocked `GetCursorPos` or human nudged mouse `>= 110px`.
        """
        cur = _safe_cursor_position()
        if cur is None:
            self._last_uipi_error = True
            self.killswitch.trigger("secure desktop")
            emit_ui("uipi_paused", message="Paused: Admin Window Active", active=True)
            return None
        if self.mouse_takeover_yield and self._last_synthetic_xy is not None and not self._takeover_in_flight:
            drift = math.hypot(cur[0] - self._last_synthetic_xy[0], cur[1] - self._last_synthetic_xy[1])
            if drift >= MOUSE_TAKEOVER_DISTANCE_PX:
                self._takeover_in_flight = True
                self.killswitch.trigger("mouse takeover")
                asyncio.create_task(self.handle_mouse_takeover())
                return None
        return cur

    async def _glide_physical_cursor(self, sx: float, sy: float, dur: float) -> bool:
        """Smoothly glide the real Windows OS cursor (`OUR_TAG`) with UIPI-immune `GetCursorPos` takeover & `OSError` guard."""
        self._actively_driving_cursor = True
        self._last_uipi_error = False
        try:
            start_cur = _safe_cursor_position()
            if start_cur is None:
                self._last_uipi_error = True
                emit_ui("uipi_paused", message="Paused: Admin Window Active", active=True)
                return False
            x0, y0 = start_cur
            self._last_synthetic_xy = (x0, y0)
            dist = math.hypot(sx - x0, sy - y0)
            if dist < 1.5:
                if self.killswitch.stopped:
                    return False
                try:
                    self.live_backend._dispatch(self.live_backend._move_inputs(sx, sy))
                except OSError as exc:
                    raise _UipiBlockedError(str(exc)) from exc
                self.live_executor.pointer = (sx, sy)
                self._last_synthetic_xy = (sx, sy)
                return True

            steps = max(12, min(30, int(round(dur * 120))))
            cx, cy = bezier_control_point(x0, y0, sx, sy)
            t0 = time.perf_counter()
            for step in range(1, steps + 1):
                if self.killswitch.stopped:
                    return False
                if self._check_uipi_cursor_takeover() is None:
                    return False
                target_t = t0 + (dur * step / steps)
                rem = target_t - time.perf_counter()
                if rem > 0:
                    await asyncio.sleep(min(rem, 0.014))
                    if self.killswitch.stopped:
                        return False
                    if self._check_uipi_cursor_takeover() is None:
                        return False
                u = 1.0 if step == steps else min(1.0, (time.perf_counter() - t0) / max(dur, 1e-3))
                px, py = bezier_point(x0, y0, cx, cy, sx, sy, u)
                try:
                    self.live_backend._dispatch(self.live_backend._move_inputs(px, py))
                except OSError as exc:
                    raise _UipiBlockedError(str(exc)) from exc
                self.live_executor.pointer = (px, py)
                self._last_synthetic_xy = (px, py)
            return not self.killswitch.stopped
        finally:
            self._actively_driving_cursor = False

    async def send_ws(self, msg_type: str, /, **data: Any) -> None:
        if self.ws is None:
            return
        msg = {
            "type": msg_type,
            "id": f"c_{int(self.clock.now() * 1000)}",
            "ts": self.clock.now(),
            "data": data,
        }
        await self.ws.send(json.dumps(msg, allow_nan=False))

    async def _send_frame_if_new(self, frame: Frame | None) -> bool:
        if frame is None or self.ws is None:
            return False
        async with self._frame_send_lock:
            if frame.seq <= self._last_sent_seq or self.ws is None:
                return False
            jpeg_payload = frame.jpeg
            # `SpacediveSmartBackend` and `capture_window_jpeg` mask pre-encode using the rects known at grab time.
            # Close the TOCTOU window: ALWAYS re-mask outgoing frames if `secure_rects` changed after frame capture
            # (or if captured by a non-smart backend).
            backend_name = str((frame.meta or {}).get("backend") or "")
            frame_t = float(getattr(frame, "t", 0.0) or 0.0)
            rects_changed_after_grab = self._secure_rects_updated_t >= 0.0 and (
                frame_t <= 0.0 or self._secure_rects_updated_t >= (frame_t - 0.05)
            )
            if self.secure_rects and (
                backend_name not in ("wgc_window", "wgc_smart", "spacedive-smart") or rects_changed_after_grab
            ):
                try:
                    jpeg_payload = mask_jpeg_secure_rects(
                        jpeg_payload,
                        list(self.secure_rects),
                        Mapping.for_frame(frame),
                        jpeg_quality=int(getattr(self.cfg, "jpeg_quality", 82)),
                    )
                except Exception:
                    self._capture_hold_reason = "mask_error"
                    return False

            self._last_sent_seq = frame.seq
            ts = self.clock.now()
            captured_ts = min(ts, float(getattr(frame, "t", ts)))
            disp_id = frame.display.display_id if frame.display else 1
            scale = frame.display.scale if frame.display else 1.0
            self._prev_sent_thumb, changed_rect = _compute_changed_rect_thumb(
                self._prev_sent_thumb,
                jpeg_payload if frame.changed else frame.jpeg,
                int(frame.width),
                int(frame.height),
            )
            if not frame.changed:
                changed_rect = []
            win_count = _count_visible_top_windows()
            meta_extra: dict[str, Any] = {}
            region = (frame.meta or {}).get("region")
            if isinstance(region, list) and len(region) == 4:
                meta_extra["region"] = [int(v) for v in region]

            await self.ws.send(HEADER.pack(1, ts, frame.seq) + jpeg_payload)
            await self.send_ws(
                "media.frame.meta",
                seq=frame.seq,
                width=int(frame.width),
                height=int(frame.height),
                display=int(disp_id),
                scale=float(scale),
                captured=float(captured_ts),
                changed_rect=changed_rect,
                windows=int(win_count),
                **meta_extra,
            )
            return True

    async def frame_pump(self) -> None:
        self._last_sent_seq = 0
        self._prev_sent_thumb = None
        while self.running and self.ws is not None:
            frame = self.ring.newest()
            if frame is not None and frame.seq > self._last_sent_seq:
                await self._send_frame_if_new(frame)
                await asyncio.sleep(0.08)
            else:
                # Longer sleep while idle so `spacedive_bridge.py` burns ~0.0% CPU at rest
                is_active = self.task_active or self.live_active or bool(self.active_cmd_ids)
                await asyncio.sleep(0.10 if is_active else 0.45)

    async def _query_element_focus_at(self, ix: int, iy: int, after_cmd: str) -> dict[str, Any] | None:
        """Resolve `ax_focus` for the UIA/Win32 control at `(ix, iy)` (essential for background clicks)."""
        specific_roles = {
            "field",
            "document",
            "combobox",
            "button",
            "checkbox",
            "radiobutton",
            "link",
            "menuitem",
            "tab",
            "listitem",
        }
        resp = await self.uia.request("element_at", timeout=1.2, lock_timeout=0.35, x=ix, y=iy, depth=3)
        if isinstance(resp, dict) and resp.get("ok") is True:
            chain = [c for c in (resp.get("chain") or []) if isinstance(c, dict)]
            if chain:
                chosen = next(
                    (c for c in chain if str(c.get("role") or "").strip().lower() in specific_roles),
                    None,
                )
                win_ctx = next(
                    (
                        spacedive_win_patch.sanitize_untrusted_uia_text(c.get("title"), max_len=160)
                        for c in reversed(chain)
                        if str(c.get("title") or "").strip()
                    ),
                    "",
                )
                if chosen is not None:
                    role = str(chosen.get("role") or "").strip().lower()[:64]
                    title = spacedive_win_patch.sanitize_untrusted_uia_text(chosen.get("title"), max_len=160)
                    focus: dict[str, Any] = {"role": role, "title": title}
                    if win_ctx and win_ctx != title:
                        focus["context"] = win_ctx
                    if after_cmd:
                        focus["after_cmd"] = after_cmd
                    return focus
        return await asyncio.to_thread(_fallback_focus_at_point, ix, iy, after_cmd)

    def _update_secure_rects_from_uia(self, raw_rects: Any, *, from_full_scan: bool = False) -> None:
        if not isinstance(raw_rects, list):
            return
        parsed_rects: list[tuple[int, int, int, int]] = []
        for r in raw_rects:
            if isinstance(r, (list, tuple)) and len(r) >= 4:
                try:
                    rx, ry, rw, rh = int(r[0]), int(r[1]), int(r[2]), int(r[3])
                    if rw > 0 and rh > 0:
                        parsed_rects.append((rx, ry, rw, rh))
                except (TypeError, ValueError):
                    continue
        if from_full_scan or not self.secure_rects or len(parsed_rects) >= len(self.secure_rects) or len(parsed_rects) == 0:
            if parsed_rects != self.secure_rects:
                self.secure_rects = parsed_rects
                if parsed_rects:
                    self._secure_rects_updated_t = self.clock.now()

    def _apply_high_il_guard(self, is_high_il: bool) -> str | None:
        if is_high_il:
            if not self._uipi_paused_active:
                self._uipi_paused_active = True
                emit_ui("uipi_paused", message="Paused: Admin Window Active", active=True)
            return "elevated_foreground_uipi"
        if self._uipi_paused_active:
            self._uipi_paused_active = False
            emit_ui("uipi_paused", message="", active=False)
        return self._capture_hold_reason

    async def _query_live_state(self, target_xy: tuple[int, int] | None = None) -> dict[str, Any]:
        after_cmd = self.last_cmd_id
        params: dict[str, Any] = {"after_cmd": after_cmd} if after_cmd else {}
        out: dict[str, Any] = {}
        high_il = _is_foreground_high_il_or_secure_desktop()

        resp = await self.uia.request("state", timeout=0.95, lock_timeout=0.30, **params)
        if isinstance(resp, dict) and resp.get("ok") is True:
            if resp.get("high_il") is True:
                high_il = True
            if "secure_rects" in resp:
                self._update_secure_rects_from_uia(resp.get("secure_rects"), from_full_scan=True)
            front = resp.get("frontmost_app")
            if isinstance(front, str) and front.strip():
                out["frontmost_app"] = spacedive_win_patch.sanitize_untrusted_uia_text(front, max_len=120)
            focus = resp.get("ax_focus")
            if isinstance(focus, dict) and isinstance(focus.get("role"), str) and focus["role"].strip():
                clean_focus: dict[str, Any] = {
                    "role": spacedive_win_patch.sanitize_untrusted_uia_text(focus["role"], max_len=64),
                    "title": spacedive_win_patch.sanitize_untrusted_uia_text(focus.get("title") or "", max_len=160),
                }
                ctx_val = spacedive_win_patch.sanitize_untrusted_uia_text(focus.get("context") or "", max_len=160)
                if ctx_val:
                    clean_focus["context"] = ctx_val
                if after_cmd:
                    clean_focus["after_cmd"] = after_cmd
                elif isinstance(focus.get("after_cmd"), str) and focus["after_cmd"]:
                    clean_focus["after_cmd"] = focus["after_cmd"]
                out["ax_focus"] = clean_focus
        else:
            out = await asyncio.to_thread(_fallback_state, after_cmd)

        if self.mode == "background" and self.bg_target_title and not out.get("frontmost_app"):
            out["frontmost_app"] = self.bg_target_title[:120]

        if self.mode == "background" and target_xy is not None:
            pt_focus = await self._query_element_focus_at(target_xy[0], target_xy[1], after_cmd)
            if pt_focus is not None:
                out["ax_focus"] = pt_focus
        elif "ax_focus" not in out and target_xy is not None:
            pt_focus = await self._query_element_focus_at(target_xy[0], target_xy[1], after_cmd)
            if pt_focus is not None:
                out["ax_focus"] = pt_focus

        if "ax_focus" not in out:
            fb = await asyncio.to_thread(_fallback_state, after_cmd)
            if "ax_focus" in fb:
                out["ax_focus"] = fb["ax_focus"]
            if "frontmost_app" not in out and "frontmost_app" in fb:
                out["frontmost_app"] = fb["frontmost_app"]

        hold_reason = self._apply_high_il_guard(high_il)
        if hold_reason:
            out["frames_held"] = hold_reason
        return out

    async def _push_client_state_now(self, target_xy: tuple[int, int] | None = None) -> None:
        if self.ws is None:
            return
        held = list(self.live_executor.held.keys)
        if self.live_executor.held.button:
            held.append(f"mouse_{self.live_executor.held.button}")
        cur = _safe_cursor_position() or self.last_tip
        extra = await self._query_live_state(target_xy=target_xy)
        with suppress(Exception):
            await self.send_ws(
                "client.state",
                held=held,
                pointer={"x": round(float(cur[0]), 1), "y": round(float(cur[1]), 1)},
                drive_consent=bool(self.user_consented_drive),
                **extra,
            )

    async def state_pump(self) -> None:
        while self.running and self.ws is not None:
            is_active = self.task_active or self.live_active or bool(self.active_cmd_ids) or self._uipi_paused_active
            if is_active or self._last_sent_seq <= 1:
                await self._push_client_state_now()
                await asyncio.sleep(1.6)
            else:
                # Lightweight UIPI check + calm idle heartbeat so idle CPU stays near 0.0%
                high_il = _is_foreground_high_il_or_secure_desktop()
                if high_il != self._uipi_paused_active:
                    await self._push_client_state_now()
                await asyncio.sleep(3.5)

    async def _query_uia_ax_with_speculative_cache(self, target_hwnd: int) -> dict[str, Any] | None:
        cached = self._speculative_ax_cache
        if cached is not None:
            c_t, c_hwnd, c_resp = cached
            if (time.monotonic() - c_t) <= 4.5 and int(c_hwnd) == int(target_hwnd) and isinstance(c_resp, dict):
                self._speculative_ax_cache = None
                return c_resp
        req_kwargs: dict[str, Any] = {"hwnd": int(target_hwnd)} if target_hwnd > 0 else {}
        return await self.uia.request("ax_query", timeout=1.5, lock_timeout=0.55, **req_kwargs)

    async def handle_ax_query(self, query_id: str) -> None:
        if not query_id or self.ws is None:
            return
        self.wake_capture(12.0)
        target_hwnd = int(self.bg_target_hwnd) if (self.mode == "background" and self.bg_target_hwnd > 0) else 0
        if target_hwnd > 0:
            u32, _ = _win32_apis()
            if not u32.IsWindow(target_hwnd):
                self.clear_bg_target_hwnd()
                target_hwnd = 0

        resp = await self._query_uia_ax_with_speculative_cache(target_hwnd)
        if isinstance(resp, dict) and resp.get("ok") is True and "secure_rects" in resp:
            self._update_secure_rects_from_uia(resp.get("secure_rects"), from_full_scan=True)

        # Ensure a fresh masked frame is pushed if waking from idle (`wake_cap_*` or frame > 0.35s old)
        frame = self.ring.newest()
        if (
            self.capturer is not None
            and (
                frame is None
                or query_id.startswith("wake_cap_")
                or (self.clock.now() - frame.t) > 0.35
                or (target_hwnd > 0 and (frame.meta or {}).get("backend") != "wgc_window")
            )
        ):
            with suppress(Exception):
                fresh = await asyncio.to_thread(self.capturer.capture_once)
                if fresh is not None:
                    frame = fresh
                else:
                    frame = self.ring.newest()
                await self._send_frame_if_new(frame)

        if frame is None:
            await self.send_ws("ax.result", query_id=query_id, frame=[0, 0], windows=[], elements=[])
            return

        mapping = Mapping.for_frame(frame)
        scaled_windows: list[list[int]] = []
        scaled_elements: list[dict[str, Any]] = []

        if isinstance(resp, dict) and resp.get("ok") is True:
            for w_rect in resp.get("windows") or []:
                if isinstance(w_rect, (list, tuple)) and len(w_rect) >= 4:
                    sr = scale_rect_to_frame(
                        float(w_rect[0]), float(w_rect[1]), float(w_rect[2]), float(w_rect[3]), mapping
                    )
                    if sr is not None:
                        scaled_windows.append([sr[0], sr[1], sr[2], sr[3]])
            for el in resp.get("elements") or []:
                if not isinstance(el, dict) or el.get("is_password") is True:
                    continue
                try:
                    sr = scale_rect_to_frame(
                        float(el.get("x", 0)),
                        float(el.get("y", 0)),
                        float(el.get("w", 0)),
                        float(el.get("h", 0)),
                        mapping,
                    )
                except (TypeError, ValueError):
                    sr = None
                if sr is None:
                    continue
                entry: dict[str, Any] = {
                    "role": normalize_ax_query_role(str(el.get("role", ""))),
                    "title": spacedive_win_patch.sanitize_untrusted_uia_text(el.get("title") or "", max_len=160),
                    "x": sr[0],
                    "y": sr[1],
                    "w": sr[2],
                    "h": sr[3],
                    "enabled": bool(el.get("enabled", True)),
                }
                for opt_key, max_len in (("value", 160), ("help", 160), ("id", 120), ("dialog", 200), ("ancestor", 120)):
                    opt_val = spacedive_win_patch.sanitize_untrusted_uia_text(el.get(opt_key), max_len=max_len)
                    if opt_val:
                        entry[opt_key] = opt_val
                layer_val = el.get("layer")
                if isinstance(layer_val, str) and layer_val in ("menu", "popover", "sheet", "dialog"):
                    entry["layer"] = layer_val
                scaled_elements.append(entry)
        else:
            u32, _ = _win32_apis()
            fg = target_hwnd or u32.GetForegroundWindow()
            if fg:
                rc = wintypes.RECT()
                if u32.GetWindowRect(fg, ctypes.byref(rc)):
                    sr = scale_rect_to_frame(
                        float(rc.left),
                        float(rc.top),
                        float(max(0, rc.right - rc.left)),
                        float(max(0, rc.bottom - rc.top)),
                        mapping,
                    )
                    if sr is not None:
                        scaled_windows.append([sr[0], sr[1], sr[2], sr[3]])

        self._ax_table_seq += 1
        table_id = f"wt_{self._ax_table_seq}"
        tbl = _BridgeElementTable(table_id)
        raw_uia_list = (resp.get("elements") or []) if (isinstance(resp, dict) and resp.get("ok") is True) else []
        raw_kept: list[dict[str, Any]] = []
        if isinstance(resp, dict) and resp.get("ok") is True:
            for raw_el in raw_uia_list:
                if not isinstance(raw_el, dict) or raw_el.get("is_password") is True:
                    continue
                try:
                    sr_chk = scale_rect_to_frame(
                        float(raw_el.get("x", 0)),
                        float(raw_el.get("y", 0)),
                        float(raw_el.get("w", 0)),
                        float(raw_el.get("h", 0)),
                        mapping,
                    )
                except (TypeError, ValueError):
                    sr_chk = None
                if sr_chk is not None:
                    raw_kept.append(raw_el)
        for idx, entry_el in enumerate(scaled_elements[:150], 1):
            tbl.by_n[idx] = entry_el
            if idx - 1 < len(raw_kept):
                r_el = raw_kept[idx - 1]
                tbl.phys_by_n[idx] = {
                    "x": float(r_el.get("x", 0)),
                    "y": float(r_el.get("y", 0)),
                    "w": float(r_el.get("w", 0)),
                    "h": float(r_el.get("h", 0)),
                    "role": str(entry_el.get("role") or ""),
                    "title": str(entry_el.get("title") or ""),
                    "auto_id": str(r_el.get("id") or ""),
                }
        if tbl.by_n:
            self.element_tables[table_id] = tbl
            self.latest_table_id = table_id
            while len(self.element_tables) > 10:
                oldest_k = next(iter(self.element_tables))
                self.element_tables.pop(oldest_k, None)

        self.last_ax_elements = scaled_elements
        try:
            await self.send_ws(
                "ax.result",
                query_id=query_id,
                table_id=table_id if tbl.by_n else "",
                frame=[frame.width, frame.height],
                windows=scaled_windows,
                elements=scaled_elements,
            )
        except Exception as exc:
            log_err(f"Failed sending ax.result: {exc}")

    async def handle_native_crop(self, d: dict[str, Any]) -> None:
        crop_id = str(d.get("crop_id", ""))
        if not crop_id or self.ws is None:
            return
        self.wake_capture(12.0)
        try:
            gx = float(d.get("gx", 0.0))
            gy = float(d.get("gy", 0.0))
            w = int(d.get("w", 640))
            h = int(d.get("h", 400))

            grabbed: tuple[int, int, int, int, str] | None = None
            if self.smart_backend is not None and hasattr(self.smart_backend, "grab_native_patch"):
                grabbed = await asyncio.to_thread(
                    self.smart_backend.grab_native_patch,
                    gx,
                    gy,
                    w,
                    h,
                    88,
                )

            if grabbed is None:
                # Pin to the active frame's display geometry (never re-call pick_display(0) on a different monitor!)
                frame = self.ring.newest()
                disp = (frame.display if (frame is not None and frame.display is not None) else None) or (
                    self.capturer.display if self.capturer is not None else pick_display(self.cfg.display)
                )
                disp_bounds = (int(disp.x), int(disp.y), int(disp.width_pt), int(disp.height_pt))
                grabbed = await asyncio.to_thread(
                    _grab_native_crop_jpeg,
                    gx,
                    gy,
                    w,
                    h,
                    disp_bounds,
                    list(self.secure_rects),
                    88,
                )

            if grabbed is None:
                await self.send_ws("native.crop.result", crop_id=crop_id, ok=False)
                return
            ox, oy, cw, ch, b64 = grabbed
            await self.send_ws(
                "native.crop.result",
                crop_id=crop_id,
                ok=True,
                origin_x=ox,
                origin_y=oy,
                w=cw,
                h=ch,
                jpeg_b64=b64,
            )
        except Exception as exc:
            log_err(f"handle_native_crop failed: {exc}")
            with suppress(Exception):
                await self.send_ws("native.crop.result", crop_id=crop_id, ok=False)

    async def _resolve_window_for_background(self, app_name: str) -> tuple[int, str]:
        """Resolve an existing window HWND without bringing it to foreground (`find_window` + Win32 fallback)."""
        q_low = app_name.strip().lower()
        spec = self._speculative_window_cache
        if spec is not None and (time.monotonic() - spec[0]) <= 4.5 and spec[1] == q_low:
            s_resp = spec[2]
            if isinstance(s_resp, dict) and s_resp.get("ok") is True and int(s_resp.get("hwnd") or 0) > 0:
                hwnd = int(s_resp["hwnd"])
                u32, _ = _win32_apis()
                if u32.IsWindow(hwnd):
                    return hwnd, str(s_resp.get("title") or app_name)

        resp = await self.uia.request("find_window", timeout=1.2, lock_timeout=0.4, text=app_name)
        if isinstance(resp, dict) and resp.get("ok") is True and int(resp.get("hwnd") or 0) > 0:
            return int(resp["hwnd"]), str(resp.get("title") or app_name)
        return await asyncio.to_thread(_find_existing_window, app_name, activate=False)

    async def _exec_open(self, parsed: Command) -> tuple[str | None, str]:
        """Execute `open` and return `(error_or_None, observed_opened_app_name)`."""
        app_name = extract_open_target(parsed.args)
        if not app_name:
            return "open_not_found", ""
        self.last_bg_target = None

        # Pre-check security refusal in Python before delegating to SpacediveUia
        low = app_name.strip().lower()
        if app_name.startswith(("\\\\", "//")) or Path(app_name).suffix.lower() in _DANGEROUS_OPEN_EXTS:
            return "open_scheme_refused", ""

        # Occlusion-Free Background `Private Mode`: bind `bg_target_hwnd` via `find_window` without stealing focus!
        if self.mode == "background" and "://" not in app_name and not low.startswith("mailto:"):
            bg_hwnd, bg_title = await self._resolve_window_for_background(app_name)
            if bg_hwnd > 0:
                self.set_bg_target_hwnd(bg_hwnd, bg_title or app_name)
                return None, (bg_title or app_name)[:120]

        resp = await self.uia.request("open", timeout=4.5, text=app_name)
        err: str | None = None
        if isinstance(resp, dict):
            if resp.get("ok") is True:
                err = None
            elif str(resp.get("error") or "").startswith("open_scheme_refused"):
                return "open_scheme_refused", ""
            else:
                fallback_err = await asyncio.to_thread(
                    open_windows_app, app_name, activate_existing=(self.mode != "background")
                )
                err = fallback_err if fallback_err is None else str(resp.get("error") or fallback_err)
        else:
            err = await asyncio.to_thread(
                open_windows_app, app_name, activate_existing=(self.mode != "background")
            )

        if err is not None:
            return err, ""

        if self.mode == "background" and "://" not in app_name and not low.startswith("mailto:"):
            await asyncio.sleep(0.14)
            bg_hwnd, bg_title = await self._resolve_window_for_background(app_name)
            if bg_hwnd > 0:
                self.set_bg_target_hwnd(bg_hwnd, bg_title or app_name)
                return None, (bg_title or app_name)[:120]

        observed_app = await asyncio.to_thread(_quick_frontmost_app_name)
        return None, (observed_app or app_name)[:120]

    async def _exec_copy(self, item: dict[str, Any], parsed: Command, frame: Frame) -> str | None:
        image_obj = item.get("image")
        png_b64 = str(image_obj.get("png") or "") if isinstance(image_obj, dict) else ""
        if not png_b64:
            # Ensure frame is masked before cropping to clipboard
            masked_jpeg = mask_jpeg_secure_rects(
                frame.jpeg,
                list(self.secure_rects),
                Mapping.for_frame(frame),
                jpeg_quality=85,
            )
            masked_frame = Frame(
                jpeg=masked_jpeg,
                width=frame.width,
                height=frame.height,
                t=frame.t,
                display=frame.display,
                meta=frame.meta,
            )
            cropped = crop_png(masked_frame, parsed.args)
            png_b64 = str((cropped or {}).get("png") or "")
        if not png_b64:
            return "bad_command: nothing to copy in that region"
        resp = await self.uia.request("clipboard_png", timeout=4.0, png_b64=png_b64)
        if isinstance(resp, dict) and resp.get("ok") is True:
            return None
        return await asyncio.to_thread(_set_clipboard_png_fallback, png_b64)

    async def _exec_background_command(
        self,
        item: dict[str, Any],
        parsed: Command,
        frame: Frame,
        mapping: Mapping,
        target_global: tuple[float, float] | None,
        step_label: str,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Execute `parsed` in `background` mode without EVER moving the physical OS mouse cursor."""
        verb = parsed.verb
        if verb == "open":
            err, opened_app = await self._exec_open(parsed)
            obs = {"opened_app": opened_app} if (err is None and opened_app) else None
            return err, obs
        if verb == "copy":
            return await self._exec_copy(item, parsed, frame), None
        if verb == "wait":
            ms = max(0, int(parsed.args.get("ms", 0)))
            ok = await self._interruptible_sleep(ms / 1000.0)
            return (None if ok else "stopped by kill switch"), None
        if verb == "move":
            if target_global is not None:
                self.last_bg_target = (int(round(target_global[0])), int(round(target_global[1])))
            return None, None
        if verb in ("click", "double"):
            gx, gy = (
                target_global
                if target_global is not None
                else mapping.to_global(float(parsed.args["x"]), float(parsed.args["y"]))
            )
            ix, iy = int(round(gx)), int(round(gy))
            self.last_bg_target = (ix, iy)
            button = str(parsed.args.get("button", "left"))
            count = 2 if verb == "double" else int(parsed.args.get("count", 1))
            extra_bg: dict[str, Any] = {"hwnd": self.bg_target_hwnd} if self.bg_target_hwnd > 0 else {}
            resp = await self.uia.request("bg_click", timeout=2.4, x=ix, y=iy, button=button, count=count, **extra_bg)
            if isinstance(resp, dict):
                return (None if resp.get("ok") is True else str(resp.get("error") or "bg_click_failed")), None
            return await asyncio.to_thread(_fallback_bg_click, ix, iy, button, count), None
        if verb == "type":
            txt = str(parsed.args.get("text", ""))
            params: dict[str, Any] = {"text": txt}
            if self.last_bg_target is not None:
                params["x"], params["y"] = self.last_bg_target
            if self.bg_target_hwnd > 0:
                params["hwnd"] = self.bg_target_hwnd
            resp = await self.uia.request("bg_type", timeout=3.2, **params)
            if isinstance(resp, dict):
                return (None if resp.get("ok") is True else str(resp.get("error") or "bg_type_failed")), None
            return await asyncio.to_thread(_fallback_bg_type, txt, self.last_bg_target, self.bg_target_hwnd), None
        if verb == "scroll":
            gx, gy = (
                target_global
                if target_global is not None
                else mapping.to_global(float(parsed.args["x"]), float(parsed.args["y"]))
            )
            ix, iy = int(round(gx)), int(round(gy))
            self.last_bg_target = (ix, iy)
            dx = int(parsed.args.get("dx", 0))
            dy = int(parsed.args.get("dy", 0))
            extra_sc: dict[str, Any] = {"hwnd": self.bg_target_hwnd} if self.bg_target_hwnd > 0 else {}
            resp = await self.uia.request("bg_scroll", timeout=2.2, x=ix, y=iy, dx=dx, dy=dy, **extra_sc)
            if isinstance(resp, dict):
                if resp.get("ok") is True:
                    return None, None
            return await asyncio.to_thread(_fallback_bg_scroll, ix, iy, dx, dy), None
        if verb == "drag":
            gx1, gy1 = mapping.to_global(float(parsed.args["x1"]), float(parsed.args["y1"]))
            gx2, gy2 = mapping.to_global(float(parsed.args["x2"]), float(parsed.args["y2"]))
            emit_ui("fly", x=gx2, y=gy2, ripple=True, hold_s=0.35, summary=step_label)
            self.last_tip = (gx2, gy2)
            self.last_bg_target = (int(round(gx2)), int(round(gy2)))
            return (
                await asyncio.to_thread(
                    _fallback_bg_drag, int(round(gx1)), int(round(gy1)), int(round(gx2)), int(round(gy2))
                ),
                None,
            )
        if verb in ("hold", "release") and parsed.args.get("key") == "mouse":
            if self.last_bg_target is None:
                cx, cy = _safe_cursor_position() or self.last_tip
                self.last_bg_target = (int(round(cx)), int(round(cy)))
            if verb == "hold":
                return (
                    await asyncio.to_thread(
                        _fallback_bg_click,
                        self.last_bg_target[0],
                        self.last_bg_target[1],
                        str(parsed.args.get("button", "left")),
                        1,
                    ),
                    None,
                )
            return None, None
        if verb in ("press", "hold", "release"):
            try:
                exec_res = await self.live_executor.execute(parsed, frame)
                return exec_res.error, None
            except OSError:
                return "uipi_elevated_window", None
        return None, None

    async def handle_commands(self, cmds: list[dict[str, Any]]) -> None:
        self.wake_capture(14.0)
        async with self._cmd_lock:
            self.active_cmd_ids = [str(c.get("cmd_id", "")) for c in cmds if isinstance(c, dict) and c.get("cmd_id")]
            try:
                await self._execute_commands_batch(cmds)
            except Exception as exc:
                err_code = "uipi_elevated_window" if isinstance(exc, OSError) else f"client_error: {type(exc).__name__}"
                log_err(f"handle_commands batch failed ({err_code}): {exc}")
                fallback_results = [
                    {
                        "cmd_id": str(c.get("cmd_id", "")),
                        "ok": False,
                        "error": err_code,
                        "at": self.clock.now(),
                    }
                    for c in cmds
                    if isinstance(c, dict) and c.get("cmd_id")
                ]
                if fallback_results:
                    with suppress(Exception):
                        await self.send_ws("computer.command.results", results=fallback_results)
            finally:
                self.active_cmd_ids = []

    def _normalize_draw_box_topleft(
        self,
        base_v: str,
        raw_args: dict[str, Any],
        batch_centers: list[tuple[float, float]],
    ) -> dict[str, Any]:
        if base_v not in ("box", "highlight", "rect"):
            return raw_args
        if not all(k in raw_args for k in ("x", "y", "w", "h")):
            return raw_args
        try:
            x = float(raw_args["x"])
            y = float(raw_args["y"])
            w = float(raw_args["w"])
            h = float(raw_args["h"])
        except (TypeError, ValueError):
            return raw_args
        if w < 20 or h < 14:
            return raw_args

        for cx, cy in batch_centers:
            if abs(x - cx) <= 8.0 and abs(y - cy) <= 8.0:
                fixed = dict(raw_args)
                fixed["x"] = max(0.0, x - w * 0.5)
                fixed["y"] = max(0.0, y - h * 0.5)
                return fixed

        for el in self.last_ax_elements:
            try:
                ex, ey, ew, eh = float(el["x"]), float(el["y"]), float(el["w"]), float(el["h"])
            except (KeyError, TypeError, ValueError):
                continue
            if ew <= 4 or eh <= 4:
                continue
            ecx, ecy = ex + ew * 0.5, ey + eh * 0.5
            dist_center = math.hypot(x - ecx, y - ecy)
            dist_topleft = math.hypot(x - ex, y - ey)
            if dist_center <= 12.0 and dist_topleft > 16.0 and (0.4 <= w / ew <= 2.4) and (0.4 <= h / eh <= 2.4):
                fixed = dict(raw_args)
                fixed["x"] = max(0.0, x - w * 0.5)
                fixed["y"] = max(0.0, y - h * 0.5)
                return fixed
        return raw_args

    def _table_for_item(self, item: dict[str, Any]) -> _BridgeElementTable | None:
        el_meta = item.get("element")
        if isinstance(el_meta, dict):
            tid = str(el_meta.get("table") or "")
            if tid and tid in self.element_tables:
                return self.element_tables[tid]
        if self.latest_table_id and self.latest_table_id in self.element_tables:
            return self.element_tables[self.latest_table_id]
        return None

    async def _resolve_live_element_phys(
        self,
        item: dict[str, Any],
        parsed: Command,
        mapping: Mapping,
        action: str = "locate",
        text: str = "",
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Re-read `#N` element's live physical coordinates (and optionally execute in `background` mode)."""
        el_meta = item.get("element")
        tid = str((el_meta or {}).get("table") or parsed.args.get("table") or self.latest_table_id)
        n = int((el_meta or {}).get("n") or parsed.args.get("el") or 0)
        tbl = self.element_tables.get(tid) if tid else None
        if tbl is None or n <= 0 or tbl.get(n) is None:
            return None, "stale_element_table"

        phys = tbl.phys_by_n.get(n)
        if phys is None:
            scaled_el = tbl.get(n) or {}
            gx0, gy0 = mapping.to_global(float(scaled_el.get("x", 0)), float(scaled_el.get("y", 0)))
            gw0, gh0 = mapping.scale_delta(float(scaled_el.get("w", 20)), float(scaled_el.get("h", 20)))
            phys = {
                "x": gx0,
                "y": gy0,
                "w": max(4.0, abs(gw0)),
                "h": max(4.0, abs(gh0)),
                "role": str(scaled_el.get("role") or ""),
                "title": str(scaled_el.get("title") or ""),
                "auto_id": str(scaled_el.get("id") or ""),
            }

        ax_only = bool(item.get("ax_only"))
        extra_ax: dict[str, Any] = {"hwnd": self.bg_target_hwnd} if (self.mode == "background" and self.bg_target_hwnd > 0) else {}
        resp = await self.uia.request(
            "ax_act",
            timeout=1.8,
            lock_timeout=0.55,
            x=phys["x"],
            y=phys["y"],
            w=phys["w"],
            h=phys["h"],
            role=phys["role"],
            title=phys["title"],
            auto_id=phys["auto_id"],
            action=action,
            mode=self.mode,
            text=text,
            ax_only=ax_only,
            **extra_ax,
        )
        if isinstance(resp, dict):
            if resp.get("ok") is not True:
                return None, str(resp.get("error") or "ax_act_failed")
            return resp, None
        if ax_only:
            return None, "ax_focus_failed"
        return {
            "ok": True,
            "found": False,
            "performed": False,
            "method": "cached_phys",
            "x": int(round(phys["x"])),
            "y": int(round(phys["y"])),
            "w": int(round(phys["w"])),
            "h": int(round(phys["h"])),
            "cx": round(phys["x"] + phys["w"] * 0.5, 1),
            "cy": round(phys["y"] + phys["h"] * 0.5, 1),
        }, None

    async def _execute_commands_batch(self, cmds: list[dict[str, Any]]) -> None:
        results: list[dict[str, Any]] = []
        async_state_target: tuple[int, int] | None = None
        should_push_state = False

        frame: Frame | None = self.ring.newest()
        batch_centers: list[tuple[float, float]] = []
        if frame is not None:
            for pre_item in cmds:
                pre_tbl = self._table_for_item(pre_item)
                pre_parsed = parse_line(
                    str(pre_item.get("line", "")),
                    width=frame.width,
                    height=frame.height,
                    elements=pre_tbl,
                )
                if isinstance(pre_parsed, Command) and pre_parsed.verb in ("click", "double", "move"):
                    if "x" in pre_parsed.args and "y" in pre_parsed.args:
                        with suppress(TypeError, ValueError):
                            batch_centers.append((float(pre_parsed.args["x"]), float(pre_parsed.args["y"])))

        # Capture `before_snap` right BEFORE injecting the first GUI command when temporal echo is armed
        techo = self._active_temporal_echo
        if techo is not None and techo.get("before_snap") is None and frame is not None:
            eff_first_mode = str((cmds[0].get("mode") if cmds else None) or self.mode)
            if eff_first_mode in ("drive", "background"):
                first_tbl = self._table_for_item(cmds[0]) if cmds else None
                first_cmd = (
                    parse_line(str(cmds[0].get("line", "")), width=frame.width, height=frame.height, elements=first_tbl)
                    if cmds
                    else None
                )
                if eff_first_mode == "drive" and isinstance(first_cmd, Command) and first_cmd.verb in ("draw_path", "two_point"):
                    m_pre = Mapping.for_frame(frame)
                    if first_cmd.verb == "draw_path" and "x" in first_cmd.args and "y" in first_cmd.args:
                        fgx, fgy = m_pre.to_global(float(first_cmd.args["x"]), float(first_cmd.args["y"]))
                        focus_pre = await asyncio.to_thread(_ensure_canvas_focus_at_phys, fgx, fgy)
                        if focus_pre.get("activated"):
                            await self._interruptible_sleep(0.055)
                    elif first_cmd.verb == "two_point" and "x1" in first_cmd.args and "y1" in first_cmd.args:
                        fgx, fgy = m_pre.to_global(float(first_cmd.args["x1"]), float(first_cmd.args["y1"]))
                        focus_pre = await asyncio.to_thread(_ensure_canvas_focus_at_phys, fgx, fgy)
                        if focus_pre.get("activated"):
                            await self._interruptible_sleep(0.055)
                techo["before_snap"] = await self._capture_before_snapshot()

        for item in cmds:
            cmd_id = str(item.get("cmd_id", ""))
            raw_line = str(item.get("line", ""))
            mode = str(item.get("mode") or self.mode)
            if mode in VALID_MODES and mode != self.mode:
                self.mode = mode
                if mode == "drive":
                    self.user_consented_drive = True
                if mode != "background":
                    self.clear_bg_target_hwnd()
            emit_ui("mode", mode=self.mode)

            if frame is None:
                results.append({"cmd_id": cmd_id, "ok": False, "error": "no_frame", "at": self.clock.now()})
                continue

            mapping = Mapping.for_frame(frame)
            item_tbl = self._table_for_item(item)
            parsed = parse_line(raw_line, width=frame.width, height=frame.height, elements=item_tbl)
            if not isinstance(parsed, Command):
                results.append({"cmd_id": cmd_id, "ok": False, "error": "bad_command", "at": self.clock.now()})
                continue

            step_label = describe_command(parsed)
            emit_ui("step", cmd_id=cmd_id, line=raw_line, summary=step_label, mode=self.mode)

            # 0. Live `#N` Element-Referenced Drawings (`box #N`, `highlight #N`, `circle #N`, `arrow #N`, ...)
            base_v = draw.base_verb(parsed.verb)
            if parsed.verb in draw.ELEMENT_DRAW_VERBS:
                live_info, el_err = await self._resolve_live_element_phys(item, parsed, mapping, action="locate")
                if el_err is not None or live_info is None:
                    results.append({"cmd_id": cmd_id, "ok": False, "error": el_err or "ax_act_failed", "at": self.clock.now()})
                    continue
                gx, gy = float(live_info["x"]), float(live_info["y"])
                gw, gh = float(live_info["w"]), float(live_info["h"])
                gcx, gcy = float(live_info["cx"]), float(live_info["cy"])
                phys_args = {k: v for k, v in parsed.args.items() if k not in ("el", "element", "table")}
                frame_origin_x = float(mapping.origin_x)
                frame_origin_y = float(mapping.origin_y)
                if base_v in ("box", "highlight", "ellipse"):
                    phys_args.update(x=round(gx, 1), y=round(gy, 1), w=round(gw, 1), h=round(gh, 1))
                elif base_v == "circle":
                    phys_args.update(x=round(gcx, 1), y=round(gcy, 1), r=round(max(gw, gh) * 0.58, 1))
                elif base_v == "arrow":
                    phys_args.update(
                        x1=round(max(frame_origin_x + 12.0, gx - 56.0), 1),
                        y1=round(max(frame_origin_y + 12.0, gcy - 42.0), 1),
                        x2=round(gcx, 1),
                        y2=round(gcy, 1),
                    )
                else:
                    phys_args.update(x=round(gcx, 1), y=round(gcy, 1))

                if _draw_overlaps_secure_rect(phys_args, self.secure_rects):
                    results.append({"cmd_id": cmd_id, "ok": False, "error": "draw_secure_field", "at": self.clock.now()})
                    continue

                dur = self._flight_dur(self.last_tip[0], self.last_tip[1], gcx, gcy)
                emit_ui("fly", x=gcx, y=gcy, ripple=False, hold_s=4.0, summary=step_label)
                self.last_tip = (gcx, gcy)
                await self._interruptible_sleep(min(dur * 0.45, 0.20))
                emit_ui("draw", verb=base_v, args=phys_args)
                if cmd_id:
                    self.last_cmd_id = cmd_id
                results.append({"cmd_id": cmd_id, "ok": True, "at": self.clock.now()})
                continue

            # 0b. Live `#N` Element-Referenced Actions (`press #N`, `type #N "..."`, `focus #N`, `point #N`)
            if parsed.verb in ELEMENT_REF_VERBS:
                act_kind = {
                    "el_press": "press",
                    "el_focus": "focus",
                    "el_type": "set_value",
                    "el_point": "locate",
                }.get(parsed.verb, "locate")
                txt_val = str(parsed.args.get("text") or "")
                live_info, el_err = await self._resolve_live_element_phys(
                    item, parsed, mapping, action=act_kind, text=txt_val
                )
                if el_err is not None or live_info is None:
                    results.append({"cmd_id": cmd_id, "ok": False, "error": el_err or "ax_act_failed", "at": self.clock.now()})
                    continue
                gcx, gcy = float(live_info["cx"]), float(live_info["cy"])
                err_el: str | None = None
                posted_at = self.clock.now()
                try:
                    if parsed.verb == "el_point" or self.mode in ("guide", "dry-run"):
                        dur = self._flight_dur(self.last_tip[0], self.last_tip[1], gcx, gcy)
                        emit_ui("fly", x=gcx, y=gcy, ripple=(self.mode != "guide"), hold_s=1.2, summary=step_label)
                        self.last_tip = (gcx, gcy)
                        await self._interruptible_sleep(min(dur * 0.45, 0.20))
                        posted_at = self.clock.now()
                    elif self.mode == "background":
                        # Action was already performed inside `_resolve_live_element_phys`! Stamp `posted_at` BEFORE visual fly sleep!
                        posted_at = self.clock.now()
                        self.last_bg_target = (int(round(gcx)), int(round(gcy)))
                        dur = self._flight_dur(self.last_tip[0], self.last_tip[1], gcx, gcy)
                        emit_ui("fly", x=gcx, y=gcy, ripple=True, hold_s=0.35, summary=step_label)
                        self.last_tip = (gcx, gcy)
                        if not await self._interruptible_sleep(min(dur * 0.45, 0.16)):
                            err_el = "stopped by kill switch"
                    elif self.mode == "drive":
                        if live_info.get("performed") is True:
                            posted_at = self.clock.now()
                            emit_ui("fly", x=gcx, y=gcy, ripple=True, hold_s=0.55, summary=step_label)
                            self.last_tip = (gcx, gcy)
                        else:
                            shot_xy = mapping.to_shot(gcx, gcy)
                            fx, fy = shot_xy if shot_xy is not None else (int(frame.width // 2), int(frame.height // 2))
                            already_focused = live_info.get("method") == "uia_focused_for_drive"
                            if not already_focused:
                                x0, y0 = _safe_cursor_position() or self.last_tip
                                dur = self._flight_dur(x0, y0, gcx, gcy)
                                emit_ui("fly", x=gcx, y=gcy, ripple=True, hold_s=0.85, summary=step_label)
                                self.last_tip = (gcx, gcy)
                                glided = await self._glide_physical_cursor(gcx, gcy, dur)
                                if not glided:
                                    err_el = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                                else:
                                    click_cmd = Command("click", {"x": fx, "y": fy, "button": "left", "count": 1}, f"click {fx} {fy}", 0)
                                    c_res = await self.live_executor.execute(click_cmd, frame)
                                    err_el = c_res.error
                                    posted_at = self.clock.now()
                            if err_el is None and parsed.verb == "el_type" and txt_val:
                                await asyncio.sleep(0.025)
                                type_cmd = Command("type", {"text": txt_val}, f"type {json.dumps(txt_val)}", 0)
                                t_res = await self.live_executor.execute(type_cmd, frame)
                                err_el = t_res.error
                                posted_at = self.clock.now()
                except OSError:
                    err_el = "uipi_elevated_window"
                    posted_at = self.clock.now()

                if cmd_id:
                    self.last_cmd_id = cmd_id
                if err_el is None and self.mode in ("drive", "background"):
                    should_push_state = True
                    async_state_target = (int(round(gcx)), int(round(gcy)))
                    if self._active_temporal_echo is not None and parsed.verb != "el_point":
                        self._active_temporal_echo["injected"] = True
                        shot_el = mapping.to_shot(gcx, gcy)
                        if shot_el is not None:
                            self._note_temporal_click_roi(shot_el[0], shot_el[1], frame.width, frame.height)
                results.append(
                    {
                        "cmd_id": cmd_id,
                        "ok": err_el is None,
                        **({"error": err_el} if err_el else {}),
                        "at": posted_at,
                    }
                )
                continue

            # 1. Fast draw pacing (`box`, `highlight`, `circle`, `arrow`, `step`, `label`, `card`, `answer`, `clear`, `erase`, ...)
            base_v = draw.base_verb(parsed.verb)
            if parsed.verb in draw.ALL_DRAW_VERBS:
                norm_args = self._normalize_draw_box_topleft(base_v, parsed.args, batch_centers)
                scaled_args = scale_draw_args(base_v, norm_args, mapping)
                if base_v not in ("clear", "erase") and _draw_overlaps_secure_rect(scaled_args, self.secure_rects):
                    results.append({"cmd_id": cmd_id, "ok": False, "error": "draw_secure_field", "at": self.clock.now()})
                    continue
                if "x" in scaled_args and "y" in scaled_args and base_v not in ("clear", "erase", "answer"):
                    tx, ty = float(scaled_args["x"]), float(scaled_args["y"])
                    dur = self._flight_dur(self.last_tip[0], self.last_tip[1], tx, ty)
                    emit_ui("fly", x=tx, y=ty, ripple=False, hold_s=4.0, summary=step_label)
                    self.last_tip = (tx, ty)
                    await self._interruptible_sleep(min(dur * 0.45, 0.20))
                emit_ui("draw", verb=base_v, args=scaled_args)
                if cmd_id:
                    self.last_cmd_id = cmd_id
                results.append({"cmd_id": cmd_id, "ok": True, "at": self.clock.now()})
                continue

            # 1b. Live 120Hz `draw_path` & TradingView 2-Click `two_point` DSL verbs
            if parsed.verb == "draw_path":
                dp_res = await self._exec_canvas_draw_path(
                    str(parsed.args.get("path") or ""),
                    frame=frame,
                    mode=self.mode,
                    already_locked=True,
                )
                posted_at = self.clock.now()
                dp_err = None if dp_res.get("ok") is True else str(dp_res.get("error") or "draw_path_failed")
                if cmd_id:
                    self.last_cmd_id = cmd_id
                if dp_err is None and self.mode in ("drive", "background"):
                    should_push_state = True
                results.append(
                    {
                        "cmd_id": cmd_id,
                        "ok": dp_err is None,
                        **({"error": dp_err} if dp_err else {}),
                        "at": posted_at,
                    }
                )
                continue

            if parsed.verb == "two_point":
                tp_val = f"{parsed.args['x1']},{parsed.args['y1']},{parsed.args['x2']},{parsed.args['y2']}"
                tp_tool = str(parsed.args.get("tool") or "")
                tp_res = await self._exec_canvas_two_point(
                    tp_val,
                    target=tp_tool,
                    frame=frame,
                    mode=self.mode,
                    already_locked=True,
                )
                posted_at = self.clock.now()
                tp_err = None if tp_res.get("ok") is True else str(tp_res.get("error") or "two_point_failed")
                if cmd_id:
                    self.last_cmd_id = cmd_id
                if tp_err is None and self.mode in ("drive", "background"):
                    should_push_state = True
                results.append(
                    {
                        "cmd_id": cmd_id,
                        "ok": tp_err is None,
                        **({"error": tp_err} if tp_err else {}),
                        "at": posted_at,
                    }
                )
                continue

            # 2. Resolve target coordinates in global physical screen space
            tgt = item.get("target")
            if not (isinstance(tgt, dict) and "x" in tgt and "y" in tgt) and isinstance(parsed.args, dict):
                if "x" in parsed.args and "y" in parsed.args:
                    tgt = {"x": parsed.args["x"], "y": parsed.args["y"]}
                elif "x1" in parsed.args and "y1" in parsed.args:
                    tgt = {"x": parsed.args["x1"], "y": parsed.args["y1"]}

            target_global: tuple[float, float] | None = None
            if isinstance(tgt, dict) and "x" in tgt and "y" in tgt and tgt["x"] is not None and tgt["y"] is not None:
                target_global = mapping.to_global(float(tgt["x"]), float(tgt["y"]))

            # 3. Execute according to session mode (`drive`, `background`, `guide`, `dry-run`)
            err: str | None = None
            observed: dict[str, Any] | None = None
            posted_at: float | None = None
            try:
                if self.mode == "drive":
                    if parsed.verb in DRIVE_GLIDE_VERBS and target_global is not None:
                        sx, sy = target_global
                        x0, y0 = _safe_cursor_position() or self.last_tip
                        dur = self._flight_dur(x0, y0, sx, sy)
                        emit_ui("fly", x=sx, y=sy, ripple=True, hold_s=0.85, summary=step_label)
                        self.last_tip = (sx, sy)
                        glided = await self._glide_physical_cursor(sx, sy, dur)
                        if not glided:
                            err = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                            posted_at = self.clock.now()
                        else:
                            if parsed.verb == "drag":
                                gx2, gy2 = mapping.to_global(float(parsed.args["x2"]), float(parsed.args["y2"]))
                                emit_ui("fly", x=gx2, y=gy2, ripple=True, hold_s=0.35, summary=step_label)
                                self.last_tip = (gx2, gy2)
                            exec_res = await self.live_executor.execute(parsed, frame)
                            # CRITICAL: Stamp `posted_at` IMMEDIATELY after OS input injection (BEFORE any sleep/state query!)
                            posted_at = self.clock.now()
                            err = exec_res.error
                    else:
                        if target_global is not None:
                            sx, sy = target_global
                            dur = self._flight_dur(self.last_tip[0], self.last_tip[1], sx, sy)
                            emit_ui("fly", x=sx, y=sy, ripple=True, hold_s=0.35, summary=step_label)
                            self.last_tip = (sx, sy)
                            await self._interruptible_sleep(min(dur * 0.45, 0.20))
                        if parsed.verb == "open":
                            err, opened_app = await self._exec_open(parsed)
                            posted_at = self.clock.now()
                            if err is None:
                                if not opened_app:
                                    await asyncio.sleep(0.06)
                                    opened_app = await asyncio.to_thread(_quick_frontmost_app_name)
                                if opened_app:
                                    observed = {"opened_app": opened_app}
                        elif parsed.verb == "copy":
                            err = await self._exec_copy(item, parsed, frame)
                            posted_at = self.clock.now()
                        else:
                            exec_res = await self.live_executor.execute(parsed, frame)
                            posted_at = self.clock.now()
                            err = exec_res.error
                elif self.mode == "background":
                    if target_global is not None:
                        sx, sy = target_global
                        dur = self._flight_dur(self.last_tip[0], self.last_tip[1], sx, sy)
                        emit_ui("fly", x=sx, y=sy, ripple=True, hold_s=0.35, summary=step_label)
                        self.last_tip = (sx, sy)
                        wait_s = min(dur * 0.45, 0.16)
                        if not await self._interruptible_sleep(wait_s):
                            err = "stopped by kill switch"
                            posted_at = self.clock.now()
                    if err is None:
                        err, observed = await self._exec_background_command(
                            item, parsed, frame, mapping, target_global, step_label
                        )
                        posted_at = self.clock.now()
                else:
                    if target_global is not None:
                        sx, sy = target_global
                        dur = self._flight_dur(self.last_tip[0], self.last_tip[1], sx, sy)
                        emit_ui(
                            "fly",
                            x=sx,
                            y=sy,
                            ripple=(self.mode != "guide"),
                            hold_s=1.2 if self.mode == "dry-run" else 0.35,
                            summary=step_label,
                        )
                        self.last_tip = (sx, sy)
                        await self._interruptible_sleep(min(dur * 0.55, 0.24))
                    exec_res = await self.dry_executor.execute(parsed, frame)
                    posted_at = self.clock.now()
                    err = exec_res.error
            except OSError:
                err = "uipi_elevated_window"
                posted_at = self.clock.now()

            if posted_at is None:
                posted_at = self.clock.now()

            if cmd_id:
                self.last_cmd_id = cmd_id

            if (
                err is None
                and self.mode in ("drive", "background")
                and parsed.verb in ("open", "click", "double", "drag", "press", "type", "scroll", "hold", "release", "wait", "move")
            ):
                if parsed.verb not in ("type", "scroll", "hold", "release"):
                    should_push_state = True
                if self.mode == "background" and self.last_bg_target is not None:
                    async_state_target = self.last_bg_target
                elif parsed.verb in ("click", "double") and target_global is not None:
                    async_state_target = (int(round(target_global[0])), int(round(target_global[1])))
                if self._active_temporal_echo is not None and parsed.verb != "wait":
                    self._active_temporal_echo["injected"] = True
                    if parsed.verb == "drag" and all(k in parsed.args for k in ("x1", "y1", "x2", "y2")):
                        dx1, dy1 = float(parsed.args["x1"]), float(parsed.args["y1"])
                        dx2, dy2 = float(parsed.args["x2"]), float(parsed.args["y2"])
                        d_roi, d_pts = _densify_frame_strokes([[(dx1, dy1), (dx2, dy2)]], frame.width, frame.height)
                        if d_roi is not None:
                            self._active_temporal_echo["rois"].append(d_roi)
                        if d_pts:
                            self._active_temporal_echo["stroke_pts"].extend(d_pts)
                    elif isinstance(tgt, dict) and tgt.get("x") is not None and tgt.get("y") is not None:
                        self._note_temporal_click_roi(int(round(float(tgt["x"]))), int(round(float(tgt["y"]))), frame.width, frame.height)

            res_entry: dict[str, Any] = {
                "cmd_id": cmd_id,
                "ok": err is None,
                "at": posted_at,
            }
            if err:
                res_entry["error"] = err
            if observed:
                res_entry["observed"] = observed
            results.append(res_entry)

        # Send `computer.command.results` IMMEDIATELY (zero post-action stall!)
        await self.send_ws("computer.command.results", results=results)
        # Fire post-command `client.state` refresh asynchronously without blocking `_settle()`
        if should_push_state:
            asyncio.create_task(self._push_client_state_now(target_xy=async_state_target))

    # ------------- v0.6 Closed-Loop Temporal Stream, OS Symbiosis & 120Hz Canvas Engine
    def _active_display(self, frame: Frame | None = None) -> DisplayGeometry:
        f = frame or self.ring.newest()
        if f is not None and f.display is not None:
            return f.display
        if self.capturer is not None:
            return self.capturer.display
        return pick_display(self.cfg.display)

    def _note_temporal_click_roi(self, fx: int, fy: int, frame_w: int, frame_h: int) -> None:
        te = self._active_temporal_echo
        if te is None:
            return
        rx0 = max(0, fx - 180)
        ry0 = max(0, fy - 140)
        rx1 = min(frame_w, fx + 180)
        ry1 = min(frame_h, fy + 260)
        if rx1 > rx0 and ry1 > ry0:
            te["rois"].append((rx0, ry0, rx1 - rx0, ry1 - ry0))
            te["is_click_only"] = True

    async def _capture_before_snapshot(self) -> dict[str, Any] | None:
        """Capture immediate masked `before_snap` (`rgb` + `luma` + `bounds`) via `SpacediveSmartBackend`."""
        self.wake_capture(14.0)
        disp = self._active_display()
        max_edge = int(getattr(self.cfg, "max_edge", 1920))
        if self.smart_backend is not None and hasattr(self.smart_backend, "snapshot_frame"):
            with suppress(Exception):
                snap = await asyncio.to_thread(
                    self.smart_backend.snapshot_frame,
                    disp,
                    max_edge,
                    True,
                )
                if isinstance(snap, dict) and isinstance(snap.get("rgb"), Image.Image):
                    return snap

        # Fallback via DemandDrivenCapturer / newest masked frame
        frame = await self._ensure_recent_frame(max_age_s=0.05)
        if frame is None:
            return None
        try:
            masked_jpeg = mask_jpeg_secure_rects(
                frame.jpeg,
                list(self.secure_rects),
                Mapping.for_frame(frame),
                jpeg_quality=int(getattr(self.cfg, "jpeg_quality", 82)),
            )
            with Image.open(BytesIO(masked_jpeg)) as im:
                rgb = im.convert("RGB")
            luma = rgb.convert("L").resize((96, 60), Image.Resampling.NEAREST)
            return {
                "ts": time.monotonic(),
                "bounds": (int(disp.x), int(disp.y), int(disp.width_pt), int(disp.height_pt)),
                "luma": luma,
                "rgb": rgb,
            }
        except Exception:
            return None

    async def _push_rgb_to_ring(self, rgb_img: Image.Image, disp: DisplayGeometry) -> Frame | None:
        """Push a freshly settled masked RGB snapshot into `self.ring` and stream to `Session`."""
        try:
            q = int(getattr(self.cfg, "jpeg_quality", 82))
            jpeg_bytes = await asyncio.to_thread(encode_jpeg, rgb_img, q)
            prev = self.ring.newest()
            changed = prev is None or prev.jpeg != jpeg_bytes
            f = Frame(
                jpeg=jpeg_bytes,
                width=rgb_img.width,
                height=rgb_img.height,
                t=self.clock.now(),
                display=disp,
                changed=changed,
                meta={"backend": getattr(self.smart_backend, "name", "spacedive-smart")},
            )
            self.ring.push(f)
            await self._send_frame_if_new(f)
            return f
        except Exception:
            return None

    async def _capture_settled_after_and_build_echo(
        self,
        before_snap: dict[str, Any] | None,
        *,
        roi_frame: tuple[int, int, int, int] | None = None,
        stroke_points_frame: list[tuple[float, float]] | None = None,
        show_grid: bool = True,
        min_wait_ms: int = 75,
        max_wait_ms: int = 240,
        click_fallback_full: bool = False,
    ) -> tuple[dict[str, Any], str, dict[str, Any]] | None:
        """Wait for post-action animations/strokes to settle, compute temporal diff, and render `[BEFORE | AFTER]` JPEG."""
        if not isinstance(before_snap, dict) or not isinstance(before_snap.get("rgb"), Image.Image):
            return None
        before_rgb: Image.Image = before_snap["rgb"]
        before_luma = before_snap.get("luma")
        disp = self._active_display()
        max_edge = int(getattr(self.cfg, "max_edge", 1920))

        after_rgb: Image.Image | None = None
        settled_meta: dict[str, Any] = {}
        if self.smart_backend is not None and hasattr(self.smart_backend, "wait_and_snapshot_settled"):
            with suppress(Exception):
                after_snap = await asyncio.to_thread(
                    self.smart_backend.wait_and_snapshot_settled,
                    disp,
                    before_luma,
                    max_edge,
                    min_wait_ms,
                    max_wait_ms,
                )
                if isinstance(after_snap, dict) and isinstance(after_snap.get("rgb"), Image.Image):
                    after_rgb = after_snap["rgb"]
                    settled_meta = {
                        "settled": bool(after_snap.get("settled", True)),
                        "settle_ms": round(float(after_snap.get("elapsed_ms", min_wait_ms)), 1),
                    }

        if after_rgb is None:
            await asyncio.sleep(max(0.05, float(min_wait_ms) / 1000.0))
            fb_after = await self._capture_before_snapshot()
            if not isinstance(fb_after, dict) or not isinstance(fb_after.get("rgb"), Image.Image):
                return None
            after_rgb = fb_after["rgb"]
            settled_meta = {"settled": True, "settle_ms": float(min_wait_ms)}

        await self._push_rgb_to_ring(after_rgb, disp)

        ts_mod = _get_temporal_stream_mod()
        compute_fn = getattr(ts_mod, "compute_temporal_diff", None) or _fallback_compute_temporal_diff
        strip_fn = getattr(ts_mod, "build_temporal_strip_jpeg", None) or _fallback_build_strip_jpeg

        def _compute_and_render() -> tuple[dict[str, Any], str, dict[str, Any]]:
            fw, fh = before_rgb.size
            eff_roi = roi_frame
            pts = stroke_points_frame if stroke_points_frame else None

            diff_info = dict(compute_fn(before_rgb, after_rgb, roi_frame=eff_roi, stroke_points_frame=pts))

            # Keyboard shortcut (e.g. `press control+z`) without command coords: zoom & evaluate local changed bbox
            if pts is None and eff_roi is None:
                db = diff_info.get("diff_bbox_frame")
                if isinstance(db, list) and len(db) == 4 and (int(db[2]) * int(db[3])) >= 64:
                    bx, by, bw, bh = int(db[0]), int(db[1]), int(db[2]), int(db[3])
                    cx, cy = bx + bw // 2, by + bh // 2
                    hw = max(120, bw // 2 + 24)
                    hh = max(90, bh // 2 + 24)
                    rx0 = max(0, min(fw - min(fw, hw * 2), cx - hw))
                    ry0 = max(0, min(fh - min(fh, hh * 2), cy - hh))
                    eff_roi = (rx0, ry0, min(fw - rx0, hw * 2), min(fh - ry0, hh * 2))
                    diff_info = dict(compute_fn(before_rgb, after_rgb, roi_frame=eff_roi, stroke_points_frame=None))
                elif self._last_canvas_roi_frame is not None:
                    eff_roi = self._last_canvas_roi_frame

            # Click opened a modal/panel outside the immediate button neighborhood: widen to diff_bbox_frame
            elif (
                pts is None
                and click_fallback_full
                and diff_info.get("verdict") == "no_visual_change_warning"
                and float(diff_info.get("changed_pct") or 0.0) >= 0.08
                and isinstance(diff_info.get("diff_bbox_frame"), list)
            ):
                eff_roi = None
                diff_info = dict(compute_fn(before_rgb, after_rgb, roi_frame=None, stroke_points_frame=None))

            diff_info.setdefault("popup_opened", bool(diff_info.get("popup_candidate")))
            diff_info.update(settled_meta)
            jpeg_b64, s_meta = strip_fn(
                before_rgb,
                after_rgb,
                roi_frame=eff_roi,
                diff_info=diff_info,
                show_grid=show_grid,
            )
            crop_f = s_meta.get("crop_frame") if isinstance(s_meta, dict) else None
            if isinstance(crop_f, (list, tuple)) and len(crop_f) >= 4:
                ox, oy, cw_c, ch_c = int(crop_f[0]), int(crop_f[1]), int(crop_f[2]), int(crop_f[3])
            else:
                ox, oy, cw_c, ch_c = 0, 0, fw, fh
            is_cropped_roi = ox != 0 or oy != 0 or cw_c != fw or ch_c != fh
            if isinstance(s_meta, dict):
                s_meta["crop_origin_frame"] = [ox, oy]
                s_meta["is_cropped_roi"] = is_cropped_roi
            diff_info["crop_origin_frame"] = [ox, oy]
            diff_info["frame_size"] = [fw, fh]
            diff_info["is_cropped_roi"] = is_cropped_roi
            base_guidance = str(diff_info.get("guidance") or "").strip()
            if show_grid:
                coord_reminder = (
                    f"Cropped AFTER panel crop_origin_frame=[{ox},{oy}]; X=/Y= grid labels are already in full-frame "
                    f"({fw}x{fh}) coordinates — for UI buttons always use spacedive_point or #N rather than raw pixel clicks."
                    if is_cropped_roi
                    else f"X=/Y= grid labels are in full-frame ({fw}x{fh}) coordinates; for UI buttons always use spacedive_point or #N rather than raw pixel clicks."
                )
                if "crop_origin_frame" not in base_guidance and "spacedive_point" not in base_guidance:
                    diff_info["guidance"] = f"{base_guidance} ({coord_reminder})".strip()
            if eff_roi is not None and pts is not None:
                self._last_canvas_roi_frame = eff_roi
            return diff_info, jpeg_b64, s_meta

        return await asyncio.to_thread(_compute_and_render)

    async def handle_temporal_begin(self, d: dict[str, Any]) -> None:
        req_id = str(d.get("req_id", ""))
        echo_id = str(d.get("echo_id", ""))
        self._active_temporal_echo = {
            "echo_id": echo_id,
            "before_snap": None,
            "rois": [],
            "stroke_pts": [],
            "injected": False,
            "is_click_only": False,
        }
        if req_id and self.ws is not None:
            with suppress(Exception):
                await self.send_ws("temporal.result", req_id=req_id, result={"ok": True, "echo_id": echo_id})

    async def handle_temporal_finish(self, d: dict[str, Any]) -> None:
        req_id = str(d.get("req_id", ""))
        echo_id = str(d.get("echo_id", ""))
        if d.get("cancel") is True:
            if self._active_temporal_echo and self._active_temporal_echo.get("echo_id") == echo_id:
                self._active_temporal_echo = None
            if req_id and self.ws is not None:
                with suppress(Exception):
                    await self.send_ws("temporal.result", req_id=req_id, result={"ok": False, "cancelled": True})
            return

        async with self._cmd_lock:
            state = self._active_temporal_echo
            if state is not None and (not echo_id or state.get("echo_id") == echo_id):
                self._active_temporal_echo = None
            else:
                state = None

        if (
            state is None
            or not state.get("injected")
            or not isinstance(state.get("before_snap"), dict)
        ):
            if req_id and self.ws is not None:
                with suppress(Exception):
                    await self.send_ws("temporal.result", req_id=req_id, result={"ok": False, "skipped": True})
            return

        before_snap = state["before_snap"]
        b_rgb: Image.Image = before_snap["rgb"]
        fw, fh = b_rgb.size
        rois: list[tuple[int, int, int, int]] = list(state.get("rois") or [])
        stroke_pts: list[tuple[float, float]] = list(state.get("stroke_pts") or [])
        combined_roi = _union_rois_frame(rois, fw, fh)
        built = None
        try:
            built = await self._capture_settled_after_and_build_echo(
                before_snap,
                roi_frame=combined_roi,
                stroke_points_frame=stroke_pts if stroke_pts else None,
                show_grid=True,
                min_wait_ms=75,
                max_wait_ms=240,
                click_fallback_full=bool(state.get("is_click_only") and not stroke_pts),
            )
        except Exception as exc:
            log_err(f"handle_temporal_finish error: {exc}")

        if built is None:
            res_payload: dict[str, Any] = {"ok": False, "error": "temporal_echo_failed"}
        else:
            diff_meta, strip_b64, strip_meta = built
            res_payload = {
                "ok": True,
                "echo_id": echo_id,
                "temporal_verify": diff_meta,
                "strip_meta": strip_meta,
                "jpeg_b64": strip_b64,
            }
        if req_id and self.ws is not None:
            with suppress(Exception):
                await self.send_ws("temporal.result", req_id=req_id, result=res_payload)

    async def _ensure_recent_frame(self, max_age_s: float = 0.6) -> Frame | None:
        self.wake_capture(12.0)
        frame = self.ring.newest()
        if (
            self.capturer is not None
            and (frame is None or (self.clock.now() - frame.t) > max_age_s)
        ):
            with suppress(Exception):
                fresh = await asyncio.to_thread(self.capturer.capture_once)
                if fresh is not None:
                    frame = fresh
                else:
                    frame = self.ring.newest()
                await self._send_frame_if_new(frame)
        return frame

    async def _is_text_or_order_input_focused(self) -> tuple[bool, str]:
        """Return `(True, desc)` if current UIA/Win32 keyboard focus is inside a text, search, or order input."""
        st = await self._query_live_state()
        focus = st.get("ax_focus") if isinstance(st, dict) else None
        if not isinstance(focus, dict):
            return False, ""
        role = str(focus.get("role") or "").strip().lower()
        title = str(focus.get("title") or "").strip()
        ctx = str(focus.get("context") or "").strip()
        if role in _TEXT_FOCUS_ROLES or _ORDER_INPUT_KEYWORDS_RE.search(f"{title} {ctx}"):
            return True, f"{role}:{title or ctx}"[:80]
        return False, ""

    def _send_physical_left_click_once(self, gx: float, gy: float, hold_s: float = 0.026) -> None:
        """Click physical `(gx, gy)` with `OUR_TAG` and guaranteed `MOUSEEVENTF_LEFTUP` in `try/finally`."""
        import freefall.act.windows as _win_act

        down_sent = False
        try:
            self.live_backend._dispatch(
                [
                    *self.live_backend._move_inputs(gx, gy),
                    _win_act._mouse_input(_win_act.MOUSEEVENTF_LEFTDOWN),
                ]
            )
            down_sent = True
            self.live_executor.held.button = "left"
            self.live_executor.pointer = (gx, gy)
            self._last_synthetic_xy = (gx, gy)
            time.sleep(max(0.010, float(hold_s)))
        finally:
            if down_sent:
                with suppress(OSError):
                    self.live_backend._dispatch([_win_act._mouse_input(_win_act.MOUSEEVENTF_LEFTUP)])
                self.live_executor.held.button = None
                self.live_executor.pressed_at = None

    async def _press_chord_live(self, combo_str: str, frame: Frame | None = None) -> str | None:
        from freefall.act.keys import parse_combo

        keys = parse_combo(combo_str)
        if not keys:
            return f"invalid_key_combo:{combo_str}"
        f_eff = frame or self.ring.newest()
        if f_eff is None:
            f_eff = Frame(jpeg=b"", width=1920, height=1200, t=self.clock.now())
        cmd = Command("press", {"keys": keys}, f"press {combo_str}", 0)
        try:
            res = await self.live_executor.execute(cmd, f_eff)
            return res.error
        except OSError:
            return "uipi_elevated_window"

    def _check_canvas_points_against_risky_uia(
        self,
        phys_pts: list[tuple[float, float]],
        *,
        extra_label: str = "",
    ) -> str:
        """Defense-in-depth bridge guard: return risky label if any physical canvas point lands on a risky UIA control."""
        risky_en = getattr(spacedive_win_patch._local_decide_mod, "RISKY", None)
        risky_id = getattr(spacedive_win_patch._local_decide_mod, "RISKY_I18N", None)
        backs_out = getattr(spacedive_win_patch._gate_mod, "BACKS_OUT", None)
        if risky_en is None or risky_id is None:
            return ""
        if extra_label and (risky_en.search(extra_label) or risky_id.search(extra_label)):
            if not (backs_out and backs_out.match(extra_label.strip())):
                return spacedive_win_patch.sanitize_untrusted_uia_text(extra_label, max_len=64)
        tbl = self.element_tables.get(self.latest_table_id) if self.latest_table_id else None
        if tbl is None or not tbl.phys_by_n:
            return ""
        for gx, gy in phys_pts:
            for phys in tbl.phys_by_n.values():
                try:
                    ex, ey = float(phys.get("x", 0)), float(phys.get("y", 0))
                    ew, eh = float(phys.get("w", 0)), float(phys.get("h", 0))
                except (TypeError, ValueError):
                    continue
                if ew <= 0 or eh <= 0 or not (ex <= gx <= ex + ew and ey <= gy <= ey + eh):
                    continue
                lbl = " ".join(str(phys.get(k) or "") for k in ("title", "auto_id") if phys.get(k)).strip()
                if lbl and (risky_en.search(lbl) or risky_id.search(lbl)):
                    if not (backs_out and backs_out.match(lbl)):
                        return spacedive_win_patch.sanitize_untrusted_uia_text(lbl, max_len=64)
        return ""

    async def _exec_canvas_draw_path(
        self,
        raw_value: str,
        *,
        frame: Frame | None = None,
        mode: str | None = None,
        already_locked: bool = False,
    ) -> dict[str, Any]:
        """120Hz (`8.33ms`) Live Vector/Spline Cursor Drawing (`drive`) or non-destructive overlay preview (`guide`/`dry-run`)."""
        eff_mode = str(mode or self.mode or "drive").strip().lower()
        try:
            frame_strokes = spacedive_win_patch.parse_canvas_strokes(raw_value)
        except ValueError as exc:
            return {"ok": False, "domain": "canvas", "action": "draw_path", "error": f"bad_draw_path: {exc}"}

        f_eff = frame or await self._ensure_recent_frame()
        if f_eff is None:
            disp = self.capturer.display if self.capturer is not None else pick_display(self.cfg.display)
            mapping = Mapping(1920, 1200, disp.x, disp.y, disp.width_pt, disp.height_pt, disp.display_id)
        else:
            mapping = Mapping.for_frame(f_eff)

        phys_strokes: list[list[tuple[float, float]]] = [
            [mapping.to_global(float(px), float(py)) for px, py in st]
            for st in frame_strokes
        ]
        speed_px = 1320.0 / max(0.35, min(2.0, float(self.speed_scale)))
        resampled = spacedive_win_patch.resample_strokes_120hz(
            phys_strokes,
            speed_px_per_s=speed_px,
            hz=120.0,
            max_total_samples=spacedive_win_patch.MAX_CANVAS_SAMPLES,
        )
        if not resampled:
            return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "empty_strokes"}

        for st in resampled:
            if _draw_overlaps_secure_rect({"pts": [[p[0], p[1]] for p in st]}, self.secure_rects):
                return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "draw_secure_field"}

        total_samples = sum(len(st) for st in resampled)
        first_pt = resampled[0][0]

        # Non-destructive overlay `stroke` preview in `guide` or `dry-run` mode
        if eff_mode in ("guide", "dry-run"):
            emit_ui("fly", x=round(first_pt[0], 1), y=round(first_pt[1], 1), ripple=False, hold_s=2.6, summary="Preview vector path")
            self.last_tip = (first_pt[0], first_pt[1])
            for st in resampled:
                stride = max(1, len(st) // 180)
                preview_pts = [[round(st[i][0], 1), round(st[i][1], 1)] for i in range(0, len(st), stride)]
                end_pt = [round(st[-1][0], 1), round(st[-1][1], 1)]
                if preview_pts[-1] != end_pt:
                    preview_pts.append(end_pt)
                if len(preview_pts) == 1:
                    preview_pts.append([round(end_pt[0] + 1.0, 1), round(end_pt[1] + 1.0, 1)])
                emit_ui("draw", verb="stroke", args={"pts": preview_pts, "color": "#38BDF8"}, ttl_s=5.0)
            return {
                "ok": True,
                "domain": "canvas",
                "action": "draw_path",
                "mode": eff_mode,
                "preview": True,
                "strokes": len(resampled),
                "samples": total_samples,
            }

        if eff_mode == "background":
            for st in resampled:
                if self.killswitch.stopped:
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "stopped by kill switch"}
                bg_err = await asyncio.to_thread(_fallback_bg_stroke, self.bg_target_hwnd, st)
                if bg_err is not None:
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": bg_err}
            emit_ui("os_toast", icon="canvas", title="Canvas Path (Background)", detail=f"{len(resampled)} stroke(s) • {total_samples} pts")
            return {
                "ok": True,
                "domain": "canvas",
                "action": "draw_path",
                "mode": "background",
                "strokes": len(resampled),
                "samples": total_samples,
            }

        # Guard against direct `canvas.draw_path` over risky UIA controls (financial/delete/send) when called outside DSL SafetyGate
        if not already_locked and resampled:
            risky_hit = self._check_canvas_points_against_risky_uia([resampled[0][0], resampled[-1][-1]])
            if risky_hit:
                return {
                    "ok": False,
                    "domain": "canvas",
                    "action": "draw_path",
                    "error": f"safety_denied_risky_control:{risky_hit}",
                }

        # Live `drive` 120Hz (`8.33ms`) streaming with guaranteed `<8.5ms` `try/finally` `MOUSEEVENTF_LEFTUP`
        if _is_foreground_high_il_or_secure_desktop():
            self._apply_high_il_guard(True)
            return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "uipi_elevated_window"}

        fw_cur = int(f_eff.width) if f_eff is not None else 1920
        fh_cur = int(f_eff.height) if f_eff is not None else 1200
        stroke_roi, dense_stroke_pts = _densify_frame_strokes(frame_strokes, fw_cur, fh_cur)

        async def _run_drive_strokes() -> dict[str, Any]:
            import freefall.act.windows as _win_act

            # CRITICAL Windows `WM_MOUSEACTIVATE` Auto-Canvas Focus Guard before `before_snap` & `LEFTDOWN`!
            focus_info = await asyncio.to_thread(_ensure_canvas_focus_at_phys, first_pt[0], first_pt[1])
            if focus_info.get("activated"):
                if not await self._interruptible_sleep(0.055):
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "stopped by kill switch"}
                if _is_foreground_high_il_or_secure_desktop():
                    self._apply_high_il_guard(True)
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "uipi_elevated_window"}

            batch_echo = self._active_temporal_echo if already_locked else None
            local_before_snap: dict[str, Any] | None = None
            if batch_echo is None:
                local_before_snap = await self._capture_before_snapshot()

            dt_120hz = 1.0 / 120.0
            completed_strokes = 0
            streamed_samples = 0
            for s_idx, st in enumerate(resampled):
                if self.killswitch.stopped:
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "stopped by kill switch", "strokes_done": completed_strokes}
                sx0, sy0 = st[0]
                x_cur, y_cur = _safe_cursor_position() or self.last_tip
                dur = self._flight_dur(x_cur, y_cur, sx0, sy0)
                emit_ui("fly", x=round(sx0, 1), y=round(sy0, 1), ripple=False, hold_s=0.65, summary=f"Stroke {s_idx + 1}/{len(resampled)}")
                self.last_tip = (sx0, sy0)
                glided = await self._glide_physical_cursor(sx0, sy0, dur)
                if not glided:
                    err_g = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": err_g, "strokes_done": completed_strokes}

                if not await self._interruptible_sleep(0.020):
                    return {"ok": False, "domain": "canvas", "action": "draw_path", "error": "stopped by kill switch", "strokes_done": completed_strokes}

                self._actively_driving_cursor = True
                button_down = False
                abort_err: str | None = None
                try:
                    if self.killswitch.stopped or self._check_uipi_cursor_takeover() is None:
                        abort_err = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                    else:
                        self.live_backend._dispatch(
                            [
                                *self.live_backend._move_inputs(sx0, sy0),
                                _win_act._mouse_input(_win_act.MOUSEEVENTF_LEFTDOWN),
                            ]
                        )
                        button_down = True
                        self.live_executor.held.button = "left"
                        self.live_executor.pointer = (sx0, sy0)
                        self._last_synthetic_xy = (sx0, sy0)
                        streamed_samples += 1

                        t_stroke0 = time.perf_counter()
                        for p_idx in range(1, len(st)):
                            if self.killswitch.stopped:
                                abort_err = "stopped by kill switch"
                                break
                            if self._check_uipi_cursor_takeover() is None:
                                abort_err = "uipi_elevated_window" if self._last_uipi_error else "stopped by mouse takeover"
                                break
                            target_t = t_stroke0 + p_idx * dt_120hz
                            rem = target_t - time.perf_counter()
                            if rem > 0:
                                await asyncio.sleep(min(rem, dt_120hz))
                                if self.killswitch.stopped:
                                    abort_err = "stopped by kill switch"
                                    break
                                if self._check_uipi_cursor_takeover() is None:
                                    abort_err = "uipi_elevated_window" if self._last_uipi_error else "stopped by mouse takeover"
                                    break
                            px, py = st[p_idx]
                            self.live_backend._dispatch(self.live_backend._move_inputs(px, py))
                            self.live_executor.pointer = (px, py)
                            self._last_synthetic_xy = (px, py)
                            self.last_tip = (px, py)
                            streamed_samples += 1
                            if p_idx == len(st) - 1 or (p_idx % 4) == 0:
                                emit_ui("fly", x=round(px, 1), y=round(py, 1), ripple=False, hold_s=0.30, summary="Drawing 120Hz...")

                        if abort_err is None:
                            await asyncio.sleep(0.010)
                except OSError:
                    abort_err = "uipi_elevated_window"
                finally:
                    if button_down:
                        with suppress(OSError):
                            self.live_backend._dispatch([_win_act._mouse_input(_win_act.MOUSEEVENTF_LEFTUP)])
                        self.live_executor.held.button = None
                        self.live_executor.pressed_at = None
                    self._actively_driving_cursor = False

                if abort_err is not None:
                    return {
                        "ok": False,
                        "domain": "canvas",
                        "action": "draw_path",
                        "error": abort_err,
                        "strokes_done": completed_strokes,
                        "samples_done": streamed_samples,
                    }

                completed_strokes += 1
                if s_idx + 1 < len(resampled):
                    if not await self._interruptible_sleep(0.018):
                        return {
                            "ok": False,
                            "domain": "canvas",
                            "action": "draw_path",
                            "error": "stopped by kill switch",
                            "strokes_done": completed_strokes,
                        }

            emit_ui(
                "os_toast",
                icon="canvas",
                title="120Hz Vector Path",
                detail=f"{completed_strokes} stroke(s) • {streamed_samples} samples",
            )
            out_dp: dict[str, Any] = {
                "ok": True,
                "domain": "canvas",
                "action": "draw_path",
                "mode": "drive",
                "strokes": completed_strokes,
                "samples": streamed_samples,
                "focus_guard": focus_info,
            }
            if batch_echo is not None:
                batch_echo["injected"] = True
                if stroke_roi is not None:
                    batch_echo["rois"].append(stroke_roi)
                if dense_stroke_pts:
                    batch_echo["stroke_pts"].extend(dense_stroke_pts)
            elif local_before_snap is not None:
                echo_built = await self._capture_settled_after_and_build_echo(
                    local_before_snap,
                    roi_frame=stroke_roi,
                    stroke_points_frame=dense_stroke_pts if dense_stroke_pts else None,
                    show_grid=True,
                    min_wait_ms=75,
                    max_wait_ms=240,
                )
                if echo_built is not None:
                    diff_meta, strip_b64, strip_meta = echo_built
                    out_dp["temporal_verify"] = diff_meta
                    out_dp["stroke_coverage_pct"] = diff_meta.get("stroke_coverage_pct")
                    out_dp["verdict"] = diff_meta.get("verdict")
                    out_dp["strip_meta"] = strip_meta
                    out_dp["jpeg_b64"] = strip_b64
            return out_dp

        if already_locked:
            return await _run_drive_strokes()
        async with self._cmd_lock:
            return await _run_drive_strokes()

    async def _exec_canvas_two_point(
        self,
        raw_value: str,
        *,
        target: str = "",
        frame: Frame | None = None,
        mode: str | None = None,
        already_locked: bool = False,
    ) -> dict[str, Any]:
        """TradingView 2-Click CAD Tool Placement: `click (X1,Y1)` -> 120Hz hover glide (NO drag!) -> `45ms` settle -> `click (X2,Y2)`."""
        eff_mode = str(mode or self.mode or "drive").strip().lower()
        try:
            x1, y1, x2, y2, inline_tool = spacedive_win_patch.parse_two_point_coords(raw_value)
        except ValueError as exc:
            return {"ok": False, "domain": "canvas", "action": "two_point", "error": f"bad_two_point: {exc}"}

        tool_name = (target or inline_tool or "").strip().lower()
        f_eff = frame or await self._ensure_recent_frame()
        if f_eff is None:
            disp = self.capturer.display if self.capturer is not None else pick_display(self.cfg.display)
            mapping = Mapping(1920, 1200, disp.x, disp.y, disp.width_pt, disp.height_pt, disp.display_id)
        else:
            mapping = Mapping.for_frame(f_eff)

        gx1, gy1 = mapping.to_global(float(x1), float(y1))
        gx2, gy2 = mapping.to_global(float(x2), float(y2))
        if _draw_overlaps_secure_rect({"x1": gx1, "y1": gy1, "x2": gx2, "y2": gy2}, self.secure_rects):
            return {"ok": False, "domain": "canvas", "action": "two_point", "error": "draw_secure_field"}

        if eff_mode in ("guide", "dry-run"):
            emit_ui("fly", x=round(gx2, 1), y=round(gy2, 1), ripple=False, hold_s=2.4, summary="Preview 2-point CAD")
            self.last_tip = (gx2, gy2)
            if tool_name in ("", "rectangle", "rect", "box", "zone") and abs(gx2 - gx1) >= 8 and abs(gy2 - gy1) >= 8:
                emit_ui(
                    "draw",
                    verb="highlight",
                    args={
                        "x": round(min(gx1, gx2), 1),
                        "y": round(min(gy1, gy2), 1),
                        "w": round(abs(gx2 - gx1), 1),
                        "h": round(abs(gy2 - gy1), 1),
                        "label": tool_name or "zone",
                    },
                    ttl_s=4.8,
                )
            else:
                emit_ui(
                    "draw",
                    verb="arrow",
                    args={"x1": round(gx1, 1), "y1": round(gy1, 1), "x2": round(gx2, 1), "y2": round(gy2, 1)},
                    ttl_s=4.8,
                )
            return {
                "ok": True,
                "domain": "canvas",
                "action": "two_point",
                "mode": eff_mode,
                "preview": True,
                "tool": tool_name or "current",
                "p1_phys": [round(gx1, 1), round(gy1, 1)],
                "p2_phys": [round(gx2, 1), round(gy2, 1)],
            }

        if eff_mode == "background":
            err1 = await asyncio.to_thread(_fallback_bg_click, int(round(gx1)), int(round(gy1)), "left", 1)
            if err1:
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": err1}
            if not await self._interruptible_sleep(0.060):
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}
            err2 = await asyncio.to_thread(_fallback_bg_click, int(round(gx2)), int(round(gy2)), "left", 1)
            if err2:
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": err2}
            return {
                "ok": True,
                "domain": "canvas",
                "action": "two_point",
                "mode": "background",
                "p1_phys": [round(gx1, 1), round(gy1, 1)],
                "p2_phys": [round(gx2, 1), round(gy2, 1)],
            }

        if not already_locked:
            risky_hit = self._check_canvas_points_against_risky_uia([(gx1, gy1), (gx2, gy2)], extra_label=tool_name)
            if risky_hit:
                return {
                    "ok": False,
                    "domain": "canvas",
                    "action": "two_point",
                    "error": f"safety_denied_risky_control:{risky_hit}",
                }

        if _is_foreground_high_il_or_secure_desktop():
            self._apply_high_il_guard(True)
            return {"ok": False, "domain": "canvas", "action": "two_point", "error": "uipi_elevated_window"}

        tool_hotkey_map = {
            "trendline": "option+t",
            "trend_line": "option+t",
            "alt+t": "option+t",
            "fib": "option+f",
            "fibonacci": "option+f",
            "alt+f": "option+f",
            "hline": "option+h",
            "horizontal_line": "option+h",
            "alt+h": "option+h",
            "hray": "option+j",
            "horizontal_ray": "option+j",
            "alt+j": "option+j",
            "vline": "option+v",
            "vertical_line": "option+v",
            "alt+v": "option+v",
        }

        fw_tp = int(f_eff.width) if f_eff is not None else 1920
        fh_tp = int(f_eff.height) if f_eff is not None else 1200
        if tool_name in ("rectangle", "rect", "box", "zone"):
            tp_strokes = [[(float(x1), float(y1)), (float(x2), float(y1)), (float(x2), float(y2)), (float(x1), float(y2)), (float(x1), float(y1))]]
        else:
            tp_strokes = [[(float(x1), float(y1)), (float(x2), float(y2))]]
        tp_roi, tp_dense_pts = _densify_frame_strokes(tp_strokes, fw_tp, fh_tp)

        async def _run_two_point_drive() -> dict[str, Any]:
            # CRITICAL Windows `WM_MOUSEACTIVATE` Auto-Canvas Focus Guard before `before_snap` & Anchor 1!
            focus_info = await asyncio.to_thread(_ensure_canvas_focus_at_phys, gx1, gy1)
            if focus_info.get("activated"):
                if not await self._interruptible_sleep(0.055):
                    return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}
                if _is_foreground_high_il_or_secure_desktop():
                    self._apply_high_il_guard(True)
                    return {"ok": False, "domain": "canvas", "action": "two_point", "error": "uipi_elevated_window"}

            batch_echo = self._active_temporal_echo if already_locked else None
            local_before_snap: dict[str, Any] | None = None
            if batch_echo is None:
                local_before_snap = await self._capture_before_snapshot()

            chord = tool_hotkey_map.get(tool_name)
            if chord:
                in_input, focus_desc = await self._is_text_or_order_input_focused()
                if in_input:
                    return {
                        "ok": False,
                        "domain": "canvas",
                        "action": "two_point",
                        "error": f"focus_in_input_field:{focus_desc}",
                    }
                k_err = await self._press_chord_live(chord, f_eff)
                if k_err:
                    return {"ok": False, "domain": "canvas", "action": "two_point", "error": k_err}
                if not await self._interruptible_sleep(0.050):
                    return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}

            # Click 1: Anchor point `(gx1, gy1)`
            x0, y0 = _safe_cursor_position() or self.last_tip
            dur1 = self._flight_dur(x0, y0, gx1, gy1)
            emit_ui("fly", x=round(gx1, 1), y=round(gy1, 1), ripple=True, hold_s=0.45, summary="CAD Anchor 1")
            self.last_tip = (gx1, gy1)
            if not await self._glide_physical_cursor(gx1, gy1, dur1):
                err_g1 = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": err_g1}
            if not await self._interruptible_sleep(0.032):
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}
            try:
                await asyncio.to_thread(self._send_physical_left_click_once, gx1, gy1, 0.026)
            except OSError:
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "uipi_elevated_window"}

            if not await self._interruptible_sleep(0.045):
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}

            # 120Hz Hover Glide to `(gx2, gy2)` with ZERO mouse buttons held down (no chart pan!)
            dur2 = max(0.10, self._flight_dur(gx1, gy1, gx2, gy2))
            emit_ui("fly", x=round(gx2, 1), y=round(gy2, 1), ripple=True, hold_s=0.75, summary="CAD Anchor 2")
            self.last_tip = (gx2, gy2)
            if not await self._glide_physical_cursor(gx2, gy2, dur2):
                err_g2 = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": err_g2}

            # 45ms settle so TradingView crosshair/magnet locks exact bar & price
            if not await self._interruptible_sleep(0.045):
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "stopped by kill switch"}

            # Click 2: Commit second corner `(gx2, gy2)`
            try:
                await asyncio.to_thread(self._send_physical_left_click_once, gx2, gy2, 0.026)
            except OSError:
                return {"ok": False, "domain": "canvas", "action": "two_point", "error": "uipi_elevated_window"}

            emit_ui(
                "os_toast",
                icon="canvas",
                title="2-Point CAD Placed",
                detail=f"({x1},{y1}) → ({x2},{y2})" + (f" • {tool_name}" if tool_name else ""),
            )
            out_tp: dict[str, Any] = {
                "ok": True,
                "domain": "canvas",
                "action": "two_point",
                "mode": "drive",
                "tool": tool_name or "current",
                "p1_phys": [round(gx1, 1), round(gy1, 1)],
                "p2_phys": [round(gx2, 1), round(gy2, 1)],
                "focus_guard": focus_info,
            }
            if batch_echo is not None:
                batch_echo["injected"] = True
                if tp_roi is not None:
                    batch_echo["rois"].append(tp_roi)
                if tp_dense_pts:
                    batch_echo["stroke_pts"].extend(tp_dense_pts)
            elif local_before_snap is not None:
                echo_built = await self._capture_settled_after_and_build_echo(
                    local_before_snap,
                    roi_frame=tp_roi,
                    stroke_points_frame=tp_dense_pts if tp_dense_pts else None,
                    show_grid=True,
                    min_wait_ms=75,
                    max_wait_ms=240,
                )
                if echo_built is not None:
                    diff_meta, strip_b64, strip_meta = echo_built
                    out_tp["temporal_verify"] = diff_meta
                    out_tp["stroke_coverage_pct"] = diff_meta.get("stroke_coverage_pct")
                    out_tp["verdict"] = diff_meta.get("verdict")
                    out_tp["strip_meta"] = strip_meta
                    out_tp["jpeg_b64"] = strip_b64
            return out_tp

        if already_locked:
            return await _run_two_point_drive()
        async with self._cmd_lock:
            return await _run_two_point_drive()

    async def _grab_native_region_rgb_safe(
        self,
        ox: int,
        oy: int,
        cw: int,
        ch: int,
        disp_bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int, Image.Image] | None:
        """Grab `1:1` physical masked `RGB` `PIL.Image` for `(ox, oy, cw, ch)` via `SpacediveSmartBackend` or fallback."""
        if self.smart_backend is not None and hasattr(self.smart_backend, "grab_native_region_rgb"):
            with suppress(Exception):
                got = await asyncio.to_thread(
                    self.smart_backend.grab_native_region_rgb,
                    int(ox),
                    int(oy),
                    int(cw),
                    int(ch),
                    list(self.secure_rects),
                    disp_bounds,
                )
                if (
                    isinstance(got, tuple)
                    and len(got) == 5
                    and isinstance(got[4], Image.Image)
                ):
                    return int(got[0]), int(got[1]), int(got[2]), int(got[3]), got[4].convert("RGB")

        cx_p = ox + cw * 0.5
        cy_p = oy + ch * 0.5
        patch = None
        if self.smart_backend is not None and hasattr(self.smart_backend, "grab_native_patch"):
            with suppress(Exception):
                patch = await asyncio.to_thread(
                    self.smart_backend.grab_native_patch,
                    cx_p,
                    cy_p,
                    int(cw),
                    int(ch),
                    92,
                    disp_bounds,
                    list(self.secure_rects),
                )
        if patch is None:
            patch = await asyncio.to_thread(
                _grab_native_crop_jpeg,
                cx_p,
                cy_p,
                int(cw),
                int(ch),
                disp_bounds,
                list(self.secure_rects),
                92,
            )
        if patch is None:
            return None
        pox, poy, pcw, pch, pb64 = patch
        with Image.open(BytesIO(base64.b64decode(pb64))) as pim:
            rgb_im = pim.convert("RGB")
        return int(pox), int(poy), int(pcw), int(pch), rgb_im

    async def _exec_canvas_inspect_menu(
        self,
        target: str = "",
        target2: str = "",
        limit: int = 15,
    ) -> dict[str, Any]:
        """1:1 HiDPI Toolbar/Ribbon/Popup Menu Inspector (`SpacediveUia.exe` `inspect_toolbar` + `#N` & `★ ACTIVE` Magnifier)."""
        valid_regions = {"auto", "top", "left", "right", "popup", "all"}
        raw_t = (target or "").strip()
        raw_t2 = (target2 or "").strip()
        if not raw_t:
            region = "auto"
            app_filter = raw_t2
        elif raw_t.lower() in valid_regions:
            region = raw_t.lower()
            app_filter = raw_t2
        elif not raw_t2:
            region = "auto"
            app_filter = raw_t
        else:
            region = "auto"
            app_filter = raw_t2

        max_items = 76 if int(limit or 15) <= 15 else max(1, min(80, int(limit)))
        frame = await self._ensure_recent_frame(max_age_s=0.35)
        disp = self._active_display(frame)
        dx, dy, dw, dh = int(disp.x), int(disp.y), int(disp.width_pt), int(disp.height_pt)
        disp_bounds = (dx, dy, dw, dh)
        if frame is None:
            mapping = Mapping(1920, 1200, dx, dy, dw, dh, disp.display_id)
            frame_w, frame_h = 1920, 1200
        else:
            mapping = Mapping.for_frame(frame)
            frame_w, frame_h = int(frame.width), int(frame.height)

        target_hwnd = 0
        win_title = ""
        if app_filter:
            target_hwnd, win_title = await self._resolve_window_for_background(app_filter)
        elif self.mode == "background" and self.bg_target_hwnd > 0:
            target_hwnd = int(self.bg_target_hwnd)
            win_title = self.bg_target_title

        uia_params: dict[str, Any] = {"region": region, "max_items": max_items}
        if target_hwnd > 0:
            uia_params["hwnd"] = int(target_hwnd)
        elif app_filter:
            uia_params["app"] = app_filter

        resp = await self.uia.request("inspect_toolbar", timeout=3.0, **uia_params)
        if not isinstance(resp, dict) or resp.get("ok") is not True:
            # Graceful fallback via `ax_query` if `inspect_toolbar` is temporarily unavailable
            ax_fb = await self._query_uia_ax_with_speculative_cache(target_hwnd)
            if not isinstance(ax_fb, dict) or ax_fb.get("ok") is not True:
                err_msg = str((resp or {}).get("error") or "inspect_toolbar_unavailable")
                return {"ok": False, "domain": "canvas", "action": "inspect_menu", "error": err_msg}
            fb_items: list[dict[str, Any]] = []
            for r_el in (ax_fb.get("elements") or [])[:max_items]:
                if not isinstance(r_el, dict) or r_el.get("is_password") is True:
                    continue
                rx, ry = int(r_el.get("x", 0)), int(r_el.get("y", 0))
                rw, rh = int(r_el.get("w", 0)), int(r_el.get("h", 0))
                if rw <= 2 or rh <= 2:
                    continue
                if region == "top" and (ry - dy) > int(dh * 0.32):
                    continue
                if region == "left" and (rx - dx) > int(dw * 0.24):
                    continue
                if region == "right" and (rx + rw - dx) < int(dw * 0.72):
                    continue
                nm = str(r_el.get("title") or "")
                hp = str(r_el.get("help") or "")
                aid = str(r_el.get("id") or "")
                lbl = nm or hp or aid
                fb_items.append(
                    {
                        "name": nm,
                        "help_text": hp,
                        "automation_id": aid,
                        "accelerator": "",
                        "role": str(r_el.get("role") or "Button"),
                        "label": lbl,
                        "is_selected": False,
                        "is_expanded": False,
                        "rect": [rx, ry, rw, rh],
                    }
                )
            resp = {
                "ok": True,
                "items": fb_items,
                "open_popups": [],
                "secure_rects": ax_fb.get("secure_rects") or [],
            }

        if "secure_rects" in resp:
            self._update_secure_rects_from_uia(resp.get("secure_rects"), from_full_scan=True)

        raw_items = [it for it in (resp.get("items") or []) if isinstance(it, dict)]
        raw_popups = [pp for pp in (resp.get("open_popups") or []) if isinstance(pp, dict)]

        norm_items: list[dict[str, Any]] = []
        item_boxes_phys: list[tuple[int, int, int, int]] = []
        for it in raw_items[:max_items]:
            raw_r = it.get("rect_phys") if isinstance(it.get("rect_phys"), (list, tuple)) else it.get("rect")
            if not isinstance(raw_r, (list, tuple)) or len(raw_r) < 4:
                continue
            try:
                rx, ry, rw, rh = int(round(float(raw_r[0]))), int(round(float(raw_r[1]))), int(round(float(raw_r[2]))), int(round(float(raw_r[3])))
            except (TypeError, ValueError):
                continue
            if rw <= 1 or rh <= 1:
                continue
            item_boxes_phys.append((rx, ry, rw, rh))
            nm = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("name") or "", max_len=100)
            hp = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("help_text") or it.get("help") or "", max_len=140)
            aid = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("automation_id") or it.get("id") or "", max_len=100)
            acc = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("accelerator") or "", max_len=48)
            role = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("role") or "Button", max_len=48) or "Button"
            lbl = spacedive_win_patch.sanitize_untrusted_uia_text(it.get("label") or nm or hp or aid, max_len=100)
            norm_items.append(
                {
                    "name": nm,
                    "help_text": hp,
                    "automation_id": aid,
                    "accelerator": acc,
                    "role": role,
                    "label": lbl,
                    "is_selected": bool(it.get("is_selected", False)),
                    "is_expanded": bool(it.get("is_expanded", False)),
                    "rect": [rx, ry, rw, rh],
                    "rect_phys": [rx, ry, rw, rh],
                }
            )

        clean_popups: list[dict[str, Any]] = []
        for pp in raw_popups[:12]:
            pr = pp.get("rect")
            p_rect: list[int] | None = None
            if isinstance(pr, (list, tuple)) and len(pr) >= 4:
                with suppress(TypeError, ValueError):
                    px, py, pw, ph = int(round(float(pr[0]))), int(round(float(pr[1]))), int(round(float(pr[2]))), int(round(float(pr[3])))
                    if pw > 2 and ph > 2:
                        p_rect = [px, py, pw, ph]
                        item_boxes_phys.append((px, py, pw, ph))
            clean_popups.append(
                {
                    "hwnd": int(pp.get("hwnd") or 0),
                    "class_name": spacedive_win_patch.sanitize_untrusted_uia_text(pp.get("class_name") or "", max_len=64),
                    "title": spacedive_win_patch.sanitize_untrusted_uia_text(pp.get("title") or "", max_len=100),
                    **({"rect_phys": p_rect} if p_rect else {}),
                }
            )

        crop_r = resp.get("crop_rect_phys")
        ox, oy, cw, ch = dx, dy, dw, min(dh, max(220, int(dh * 0.26)))
        if isinstance(crop_r, (list, tuple)) and len(crop_r) >= 4:
            with suppress(TypeError, ValueError):
                cox, coy, ccw, cch = int(round(float(crop_r[0]))), int(round(float(crop_r[1]))), int(round(float(crop_r[2]))), int(round(float(crop_r[3])))
                if ccw >= 64 and cch >= 40:
                    ox = max(dx, min(dx + dw - 64, cox))
                    oy = max(dy, min(dy + dh - 40, coy))
                    cw = max(64, min(dx + dw - ox, ccw))
                    ch = max(40, min(dy + dh - oy, cch))
        elif item_boxes_phys:
            bx0 = max(dx, min(b[0] for b in item_boxes_phys) - 24)
            by0 = max(dy, min(b[1] for b in item_boxes_phys) - 28)
            bx1 = min(dx + dw, max(b[0] + b[2] for b in item_boxes_phys) + 24)
            by1 = min(dy + dh, max(b[1] + b[3] for b in item_boxes_phys) + 24)
            if bx1 - bx0 >= 64 and by1 - by0 >= 40:
                ox, oy, cw, ch = bx0, by0, bx1 - bx0, by1 - by0

        grabbed_rgb = await self._grab_native_region_rgb_safe(ox, oy, cw, ch, disp_bounds)
        if grabbed_rgb is None:
            return {"ok": False, "domain": "canvas", "action": "inspect_menu", "error": "menu_crop_capture_failed"}
        act_ox, act_oy, act_cw, act_ch, native_rgb = grabbed_rgb

        sx_scale = float(mapping.shot_w) / max(1.0, float(mapping.width_pt))
        sy_scale = float(mapping.shot_h) / max(1.0, float(mapping.height_pt))
        frame_scale = (sx_scale, sy_scale, float(mapping.origin_x), float(mapping.origin_y))

        ts_mod = _get_temporal_stream_mod()
        mag_fn = getattr(ts_mod, "build_menu_magnifier_jpeg", None)

        def _render_magnifier() -> tuple[str, list[dict[str, Any]]]:
            if callable(mag_fn):
                return mag_fn(native_rgb, (act_ox, act_oy), norm_items, frame_scale, 88)
            # Fallback badge renderer if `temporal_stream.py` is absent
            canvas_im = native_rgb.copy()
            dr = ImageDraw.Draw(canvas_im)
            font = _get_ruler_font()
            out_list: list[dict[str, Any]] = []
            for idx_m, m_it in enumerate(norm_items, 1):
                rx, ry, rw, rh = m_it["rect_phys"]
                lx, ly = rx - act_ox, ry - act_oy
                sel = bool(m_it.get("is_selected"))
                col = (16, 185, 129) if sel else (56, 189, 248)
                if 0 <= lx < act_cw and 0 <= ly < act_ch:
                    dr.rectangle([lx, ly, min(act_cw - 1, lx + rw), min(act_ch - 1, ly + rh)], outline=col, width=2 if sel else 1)
                    tag = f"#{idx_m} ★" if sel else f"#{idx_m}"
                    by_tag = max(0, ly - 15) if ly >= 16 else min(act_ch - 15, ly + 1)
                    tw = 7 * len(tag) + 6
                    bx_tag = max(0, min(act_cw - tw - 1, lx))
                    dr.rectangle([bx_tag, by_tag, bx_tag + tw, by_tag + 14], fill=(15, 23, 42), outline=col, width=1)
                    dr.text((bx_tag + 3, by_tag + 1), tag, fill=(248, 250, 252), font=font)
                out_list.append({**m_it, "n": idx_m, "index": idx_m, "tag": f"#{idx_m}"})
            buf = BytesIO()
            canvas_im.save(buf, format="JPEG", quality=88)
            return base64.b64encode(buf.getvalue()).decode("ascii"), out_list

        mag_b64, raw_enriched = await asyncio.to_thread(_render_magnifier)

        # Guarantee exact `n` (1:1 with stamped `#1..#N` badge), `frame_rect`, `frame_center: [fx, fy]`, and `#N` cache!
        enriched_items: list[dict[str, Any]] = []
        active_tools: list[dict[str, Any]] = []
        self.last_menu_items_by_n.clear()
        self._ax_table_seq += 1
        menu_tbl = _BridgeElementTable(f"menu_{self._ax_table_seq}")

        src_for_enrich = raw_enriched if isinstance(raw_enriched, list) else norm_items
        for seq_i, it_e in enumerate(src_for_enrich, 1):
            if not isinstance(it_e, dict):
                continue
            idx = int(it_e.get("index") or it_e.get("n") or seq_i)
            r_phys = it_e.get("rect_phys") or it_e.get("rect") or [0, 0, 16, 16]
            rx, ry, rw, rh = int(r_phys[0]), int(r_phys[1]), int(r_phys[2]), int(r_phys[3])
            pcx = rx + rw * 0.5
            pcy = ry + rh * 0.5
            shot_c = mapping.to_shot(pcx, pcy)
            sr = scale_rect_to_frame(float(rx), float(ry), float(rw), float(rh), mapping)
            if shot_c is not None:
                fcx, fcy = int(shot_c[0]), int(shot_c[1])
            elif sr is not None:
                fcx, fcy = int(sr[0] + sr[2] // 2), int(sr[1] + sr[3] // 2)
            else:
                fcx = max(0, min(frame_w - 1, int(round((pcx - dx) * sx_scale))))
                fcy = max(0, min(frame_h - 1, int(round((pcy - dy) * sy_scale))))
            f_rect = [sr[0], sr[1], sr[2], sr[3]] if sr is not None else [max(0, fcx - 8), max(0, fcy - 8), 16, 16]

            lbl_s = str(it_e.get("label") or it_e.get("name") or it_e.get("help_text") or it_e.get("automation_id") or "")
            nm_s = str(it_e.get("name") or "")
            hp_s = str(it_e.get("help_text") or "")
            aid_s = str(it_e.get("automation_id") or "")
            acc_s = str(it_e.get("accelerator") or "")
            role_s = str(it_e.get("role") or "Button")
            is_sel = bool(it_e.get("is_selected", False))
            is_exp = bool(it_e.get("is_expanded", False))

            merged_item: dict[str, Any] = {
                **it_e,
                "n": idx,
                "index": idx,
                "tag": f"#{idx}",
                "label": lbl_s,
                "name": nm_s,
                "help_text": hp_s,
                "automation_id": aid_s,
                "accelerator": acc_s,
                "role": role_s,
                "is_selected": is_sel,
                "is_expanded": is_exp,
                "rect_phys": [rx, ry, rw, rh],
                "frame_rect": f_rect,
                "rect_frame": f_rect,
                "frame_center": [fcx, fcy],
                "phys_center": [round(pcx, 1), round(pcy, 1)],
            }
            enriched_items.append(merged_item)
            self.last_menu_items_by_n[idx] = merged_item
            menu_tbl.by_n[idx] = {
                "role": normalize_ax_query_role(role_s),
                "title": lbl_s,
                "help": hp_s,
                "id": aid_s,
                "x": f_rect[0],
                "y": f_rect[1],
                "w": f_rect[2],
                "h": f_rect[3],
                "enabled": True,
            }
            menu_tbl.phys_by_n[idx] = {
                "x": float(rx),
                "y": float(ry),
                "w": float(rw),
                "h": float(rh),
                "role": normalize_ax_query_role(role_s),
                "title": lbl_s,
                "auto_id": aid_s,
            }
            if is_sel:
                active_tools.append(
                    {
                        "n": idx,
                        "tag": f"#{idx}",
                        "label": lbl_s or aid_s or f"#{idx}",
                        "automation_id": aid_s,
                        "frame_center": [fcx, fcy],
                        "status": "★ ACTIVE",
                    }
                )

        if menu_tbl.by_n:
            self.element_tables[menu_tbl.table] = menu_tbl
            self.latest_table_id = menu_tbl.table
            while len(self.element_tables) > 10:
                self.element_tables.pop(next(iter(self.element_tables)), None)

        win_label = spacedive_win_patch.sanitize_untrusted_uia_text(
            resp.get("window_title") or win_title or _quick_frontmost_app_name(),
            max_len=120,
        )
        return {
            "ok": True,
            "domain": "canvas",
            "action": "inspect_menu",
            "region": region,
            "window": win_label,
            "table_id": menu_tbl.table if menu_tbl.by_n else "",
            "origin_phys": [act_ox, act_oy],
            "size_phys": [act_cw, act_ch],
            "frame_size": [frame_w, frame_h],
            "count": len(enriched_items),
            "active_tools": active_tools,
            "open_popups": clean_popups,
            "items": enriched_items,
            "jpeg_b64": mag_b64,
        }

    async def _exec_canvas_hover_probe(
        self,
        target: str = "",
        value: str = "",
        eff_mode: str = "drive",
    ) -> dict[str, Any]:
        """Glide cursor (`120Hz`), hold `360ms` to trigger native tooltip, read `SpacediveUia` `read_tooltips`, and return `1:1` `560x320` crop."""
        frame = await self._ensure_recent_frame(max_age_s=0.35)
        disp = self._active_display(frame)
        dx, dy, dw, dh = int(disp.x), int(disp.y), int(disp.width_pt), int(disp.height_pt)
        disp_bounds = (dx, dy, dw, dh)
        if frame is None:
            mapping = Mapping(1920, 1200, dx, dy, dw, dh, disp.display_id)
            frame_w, frame_h = 1920, 1200
        else:
            mapping = Mapping.for_frame(frame)
            frame_w, frame_h = int(frame.width), int(frame.height)

        fx: float | None = None
        fy: float | None = None
        gx: float | None = None
        gy: float | None = None
        matched_label = ""

        # 1. Check `value="X,Y"` or `target="X,Y"`
        for coord_src in ((value or "").strip(), (target or "").strip()):
            if not coord_src:
                continue
            m_tag = re.fullmatch(r"#(\d{1,3})", coord_src)
            if m_tag:
                idx_n = int(m_tag.group(1))
                cached_it = self.last_menu_items_by_n.get(idx_n)
                if cached_it is not None:
                    fc = cached_it.get("frame_center") or [0, 0]
                    pc = cached_it.get("phys_center") or [0.0, 0.0]
                    fx, fy = float(fc[0]), float(fc[1])
                    gx, gy = float(pc[0]), float(pc[1])
                    matched_label = str(cached_it.get("label") or f"#{idx_n}")
                    break
            toks = [t for t in re.split(r"[\s,]+", coord_src) if t]
            if len(toks) == 2:
                try:
                    cand_x, cand_y = float(toks[0]), float(toks[1])
                    if math.isfinite(cand_x) and math.isfinite(cand_y):
                        fx, fy = cand_x, cand_y
                        gx, gy = mapping.to_global(fx, fy)
                        break
                except ValueError:
                    pass

        # 2. Check `target="button description"` against cached `inspect_menu` items + live UIA `ax_query`
        if (gx is None or gy is None) and (target or "").strip():
            q_low = target.strip().lower()
            for idx_n, m_it in self.last_menu_items_by_n.items():
                hay = " ".join(
                    str(m_it.get(k) or "") for k in ("label", "name", "help_text", "automation_id")
                ).lower()
                if q_low in hay:
                    fc = m_it.get("frame_center") or [0, 0]
                    pc = m_it.get("phys_center") or [0.0, 0.0]
                    fx, fy = float(fc[0]), float(fc[1])
                    gx, gy = float(pc[0]), float(pc[1])
                    matched_label = str(m_it.get("label") or f"#{idx_n}")
                    break

            if gx is None or gy is None:
                ax_resp = await self._query_uia_ax_with_speculative_cache(0)
                if isinstance(ax_resp, dict) and ax_resp.get("ok") is True:
                    for el in ax_resp.get("elements") or []:
                        if not isinstance(el, dict) or el.get("is_password") is True:
                            continue
                        hay_el = " ".join(str(el.get(k) or "") for k in ("title", "help", "id")).lower()
                        if q_low in hay_el and float(el.get("w", 0)) > 1 and float(el.get("h", 0)) > 1:
                            gx = float(el["x"]) + float(el["w"]) * 0.5
                            gy = float(el["y"]) + float(el["h"]) * 0.5
                            shot_xy = mapping.to_shot(gx, gy)
                            fx, fy = (float(shot_xy[0]), float(shot_xy[1])) if shot_xy else (0.0, 0.0)
                            matched_label = spacedive_win_patch.sanitize_untrusted_uia_text(
                                el.get("title") or el.get("help") or el.get("id") or target,
                                max_len=80,
                            )
                            break

        if gx is None or gy is None or fx is None or fy is None:
            return {
                "ok": False,
                "domain": "canvas",
                "action": "hover_probe",
                "error": 'hover_probe requires value="X,Y" (frame px), "#N", or a visible target description',
            }

        if _draw_overlaps_secure_rect({"x": gx, "y": gy}, self.secure_rects):
            return {"ok": False, "domain": "canvas", "action": "hover_probe", "error": "draw_secure_field"}

        emit_ui(
            "fly",
            x=round(gx, 1),
            y=round(gy, 1),
            ripple=False,
            hold_s=1.1,
            summary=f"Hover probe {matched_label or f'({int(round(fx))},{int(round(fy))})'}",
        )
        self.last_tip = (gx, gy)

        if eff_mode == "drive":
            if _is_foreground_high_il_or_secure_desktop():
                self._apply_high_il_guard(True)
                return {"ok": False, "domain": "canvas", "action": "hover_probe", "error": "uipi_elevated_window"}
            async with self._cmd_lock:
                x0, y0 = _safe_cursor_position() or self.last_tip
                dur = self._flight_dur(x0, y0, gx, gy)
                glided = await self._glide_physical_cursor(gx, gy, dur)
                if not glided:
                    err_g = "uipi_elevated_window" if self._last_uipi_error else "stopped by kill switch"
                    return {"ok": False, "domain": "canvas", "action": "hover_probe", "error": err_g}
                # Hold 360ms so Win32/XAML/Qt/Chromium tooltip materializes
                if not await self._interruptible_sleep(0.365):
                    return {"ok": False, "domain": "canvas", "action": "hover_probe", "error": "stopped by kill switch"}
        else:
            await asyncio.sleep(0.06)

        ix_p, iy_p = int(round(gx)), int(round(gy))
        tt_resp = await self.uia.request("read_tooltips", timeout=1.5, x=ix_p, y=iy_p)
        if isinstance(tt_resp, dict) and "secure_rects" in tt_resp:
            self._update_secure_rects_from_uia(tt_resp.get("secure_rects"))

        clean_tooltips: list[dict[str, Any]] = []
        clean_popups: list[dict[str, Any]] = []
        if isinstance(tt_resp, dict) and tt_resp.get("ok") is True:
            for tt in (tt_resp.get("tooltips") or [])[:12]:
                if isinstance(tt, dict):
                    txt = spacedive_win_patch.sanitize_untrusted_uia_text(tt.get("text") or tt.get("title") or "", max_len=200)
                    if txt:
                        entry_tt: dict[str, Any] = {"text": txt}
                        if isinstance(tt.get("rect"), (list, tuple)) and len(tt["rect"]) >= 4:
                            entry_tt["rect_phys"] = [int(round(float(v))) for v in tt["rect"][:4]]
                        clean_tooltips.append(entry_tt)
                elif isinstance(tt, str) and tt.strip():
                    clean_tooltips.append({"text": spacedive_win_patch.sanitize_untrusted_uia_text(tt, max_len=200)})
            for pp in (tt_resp.get("open_popups") or [])[:10]:
                if isinstance(pp, dict):
                    clean_popups.append(
                        {
                            "hwnd": int(pp.get("hwnd") or 0),
                            "class_name": spacedive_win_patch.sanitize_untrusted_uia_text(pp.get("class_name") or "", max_len=64),
                            "title": spacedive_win_patch.sanitize_untrusted_uia_text(pp.get("title") or "", max_len=120),
                            **(
                                {"rect_phys": [int(round(float(v))) for v in pp["rect"][:4]]}
                                if isinstance(pp.get("rect"), (list, tuple)) and len(pp["rect"]) >= 4
                                else {}
                            ),
                        }
                    )

        el_at_info: dict[str, Any] | None = None
        el_resp = await self.uia.request("element_at", timeout=0.9, lock_timeout=0.25, x=ix_p, y=iy_p, depth=2)
        if isinstance(el_resp, dict) and el_resp.get("ok") is True:
            chain = [c for c in (el_resp.get("chain") or []) if isinstance(c, dict)]
            if chain:
                top_c = chain[0]
                el_at_info = {
                    "role": spacedive_win_patch.sanitize_untrusted_uia_text(top_c.get("role") or "", max_len=48),
                    "title": spacedive_win_patch.sanitize_untrusted_uia_text(top_c.get("title") or "", max_len=120),
                    **(
                        {"help_text": spacedive_win_patch.sanitize_untrusted_uia_text(top_c.get("help") or top_c.get("help_text") or "", max_len=140)}
                        if (top_c.get("help") or top_c.get("help_text"))
                        else {}
                    ),
                    **(
                        {"automation_id": spacedive_win_patch.sanitize_untrusted_uia_text(top_c.get("id") or top_c.get("automation_id") or "", max_len=100)}
                        if (top_c.get("id") or top_c.get("automation_id"))
                        else {}
                    ),
                }

        # Crop `1:1` physical `560x320` patch centered at `(gx, gy)` masked by `self.secure_rects`
        crop_got: tuple[int, int, int, int, str] | None = None
        if self.smart_backend is not None and hasattr(self.smart_backend, "grab_native_patch"):
            with suppress(Exception):
                crop_got = await asyncio.to_thread(
                    self.smart_backend.grab_native_patch,
                    gx,
                    gy,
                    560,
                    320,
                    88,
                    disp_bounds,
                    list(self.secure_rects),
                )
        if crop_got is None:
            crop_got = await asyncio.to_thread(
                _grab_native_crop_jpeg,
                gx,
                gy,
                560,
                320,
                disp_bounds,
                list(self.secure_rects),
                88,
            )
        if crop_got is None:
            return {"ok": False, "domain": "canvas", "action": "hover_probe", "error": "hover_crop_capture_failed"}

        cox, coy, ccw, cch, crop_b64 = crop_got
        return {
            "ok": True,
            "domain": "canvas",
            "action": "hover_probe",
            "mode": eff_mode,
            "frame_xy": [int(round(fx)), int(round(fy))],
            "phys_xy": [round(gx, 1), round(gy, 1)],
            **({"matched_target": matched_label} if matched_label else {}),
            "crop_origin_phys": [cox, coy],
            "crop_size_phys": [ccw, cch],
            "tooltips": clean_tooltips,
            "open_popups": clean_popups,
            **({"element_at": el_at_info} if el_at_info else {}),
            "jpeg_b64": crop_b64,
        }

    async def _exec_canvas_verify_canvas(
        self,
        value: str = "",
        amount: float = -1.0,
    ) -> dict[str, Any]:
        """Grab fresh masked frame and stamp AI-only spatial coordinate grid (`step_px=100` in frame px)."""
        snap = await self._capture_before_snapshot()
        if not isinstance(snap, dict) or not isinstance(snap.get("rgb"), Image.Image):
            return {"ok": False, "domain": "canvas", "action": "verify_canvas", "error": "canvas_capture_failed"}

        frame_rgb: Image.Image = snap["rgb"]
        fw, fh = frame_rgb.size
        disp = self._active_display()
        await self._push_rgb_to_ring(frame_rgb, disp)
        mapping = Mapping(fw, fh, disp.x, disp.y, disp.width_pt, disp.height_pt, disp.display_id)

        roi_frame: tuple[int, int, int, int] | None = None
        clean_val = (value or "").strip()
        if clean_val:
            toks = [t for t in re.split(r"[\s,]+", clean_val) if t]
            if len(toks) != 4:
                return {
                    "ok": False,
                    "domain": "canvas",
                    "action": "verify_canvas",
                    "error": 'verify_canvas value expects optional "X,Y,W,H" in frame px',
                }
            try:
                rx = max(0, min(fw - 16, int(round(float(toks[0])))))
                ry = max(0, min(fh - 16, int(round(float(toks[1])))))
                rw = max(16, min(fw - rx, int(round(float(toks[2])))))
                rh = max(16, min(fh - ry, int(round(float(toks[3])))))
                roi_frame = (rx, ry, rw, rh)
            except ValueError:
                return {"ok": False, "domain": "canvas", "action": "verify_canvas", "error": "invalid verify_canvas ROI"}

        step_px = max(25, min(400, int(round(amount)))) if (amount is not None and amount >= 25) else 100
        ts_mod = _get_temporal_stream_mod()
        grid_fn = getattr(ts_mod, "build_canvas_grid_jpeg", None)

        def _render_grid() -> tuple[str, dict[str, Any]]:
            if callable(grid_fn):
                return grid_fn(frame_rgb, roi_frame=roi_frame, step_px=step_px, jpeg_quality=86)
            x0, y0, cw, ch = roi_frame if roi_frame is not None else (0, 0, fw, fh)
            sub = frame_rgb.crop((x0, y0, x0 + cw, y0 + ch)).convert("RGB")
            dr = ImageDraw.Draw(sub)
            font = _get_ruler_font()
            start_gx = ((x0 // step_px) + (1 if x0 % step_px else 0)) * step_px
            for gx in range(start_gx, x0 + cw, step_px):
                lx = gx - x0
                dr.line([(lx, 0), (lx, ch - 1)], fill=(56, 189, 248), width=1)
                if lx >= 4:
                    dr.rectangle([lx + 2, 2, min(cw - 1, lx + 46), 16], fill=(15, 23, 42))
                    dr.text((lx + 4, 2), f"X={gx}", fill=(248, 250, 252), font=font)
            start_gy = ((y0 // step_px) + (1 if y0 % step_px else 0)) * step_px
            for gy in range(start_gy, y0 + ch, step_px):
                ly = gy - y0
                dr.line([(0, ly), (cw - 1, ly)], fill=(56, 189, 248), width=1)
                if ly >= 4:
                    dr.rectangle([2, ly + 2, min(cw - 1, 48), min(ch - 1, ly + 16)], fill=(15, 23, 42))
                    dr.text((4, ly + 2), f"Y={gy}", fill=(248, 250, 252), font=font)
            buf = BytesIO()
            sub.save(buf, format="JPEG", quality=86)
            return base64.b64encode(buf.getvalue()).decode("ascii"), {
                "roi_frame": [x0, y0, cw, ch],
                "step_px": step_px,
            }

        grid_b64, grid_meta = await asyncio.to_thread(_render_grid)

        u32, k32 = _win32_apis()
        fg = int(self.bg_target_hwnd) if (self.mode == "background" and self.bg_target_hwnd > 0) else int(u32.GetForegroundWindow() or 0)
        win_frame_rect: list[int] | None = None
        win_title = ""
        if fg and u32.IsWindowVisible(fg) and not u32.IsIconic(fg):
            _, pname, fpath = _hwnd_proc_info(u32, k32, fg)
            if not _is_spacedive_own_process(pname, fpath):
                win_title = spacedive_win_patch.sanitize_untrusted_uia_text(_hwnd_title(u32, fg) or pname, max_len=120)
                rc = wintypes.RECT()
                if u32.GetWindowRect(fg, ctypes.byref(rc)):
                    sr = scale_rect_to_frame(
                        float(rc.left),
                        float(rc.top),
                        float(max(0, rc.right - rc.left)),
                        float(max(0, rc.bottom - rc.top)),
                        mapping,
                    )
                    if sr is not None:
                        win_frame_rect = [sr[0], sr[1], sr[2], sr[3]]

        return {
            "ok": True,
            "domain": "canvas",
            "action": "verify_canvas",
            "frame_size": [fw, fh],
            "display_phys": [int(disp.width_pt), int(disp.height_pt)],
            "roi_frame": list(roi_frame) if roi_frame is not None else [0, 0, fw, fh],
            "step_px": step_px,
            **({"window": win_title} if win_title else {}),
            **({"window_frame_rect": win_frame_rect} if win_frame_rect else {}),
            "grid_meta": grid_meta,
            "jpeg_b64": grid_b64,
        }

    async def _exec_canvas_tv_timeframe(self, raw_interval: str, eff_mode: str) -> dict[str, Any]:
        interval = (raw_interval or "").strip()
        if not _TV_INTERVAL_RE.fullmatch(interval):
            return {
                "ok": False,
                "domain": "canvas",
                "action": "tv_timeframe",
                "error": f"invalid_tv_timeframe:{interval!r} (expected ^[1-9]\\d{{0,2}}[mhdwMHDW]?$)",
            }
        norm_iv = interval.upper()
        if eff_mode in ("guide", "dry-run"):
            return {"ok": True, "domain": "canvas", "action": "tv_timeframe", "mode": eff_mode, "dry_run": True, "interval": norm_iv}

        in_input, focus_desc = await self._is_text_or_order_input_focused()
        if in_input:
            return {
                "ok": False,
                "domain": "canvas",
                "action": "tv_timeframe",
                "error": f"tv_focus_in_input_field:{focus_desc}",
            }
        if _is_foreground_high_il_or_secure_desktop():
            self._apply_high_il_guard(True)
            return {"ok": False, "domain": "canvas", "action": "tv_timeframe", "error": "uipi_elevated_window"}

        f_eff = self.ring.newest() or Frame(jpeg=b"", width=1920, height=1200, t=self.clock.now())
        async with self._cmd_lock:
            type_cmd = Command("type", {"text": norm_iv}, f'type "{norm_iv}"', 0)
            t_res = await self.live_executor.execute(type_cmd, f_eff)
            if t_res.error:
                return {"ok": False, "domain": "canvas", "action": "tv_timeframe", "error": t_res.error}
            if not await self._interruptible_sleep(0.035):
                return {"ok": False, "domain": "canvas", "action": "tv_timeframe", "error": "stopped by kill switch"}
            k_err = await self._press_chord_live("return", f_eff)
            if k_err:
                return {"ok": False, "domain": "canvas", "action": "tv_timeframe", "error": k_err}

        emit_ui("os_toast", icon="canvas", title="TradingView Timeframe", detail=norm_iv)
        return {"ok": True, "domain": "canvas", "action": "tv_timeframe", "interval": norm_iv}

    async def _exec_canvas_chart_crop(self, value: str, amount: float) -> dict[str, Any]:
        """Crop `1:1` native `2880x1800` right-edge Price-Axis strip with fail-closed masking & `Y=` frame ruler ticks."""
        frame = await self._ensure_recent_frame(max_age_s=0.35)
        disp = (frame.display if (frame is not None and frame.display is not None) else None) or (
            self.capturer.display if self.capturer is not None else pick_display(self.cfg.display)
        )
        dx, dy, dw, dh = int(disp.x), int(disp.y), int(disp.width_pt), int(disp.height_pt)
        disp_bounds = (dx, dy, dw, dh)
        if frame is None:
            mapping = Mapping(1920, 1200, dx, dy, dw, dh, disp.display_id)
            frame_w, frame_h = 1920, 1200
        else:
            mapping = Mapping.for_frame(frame)
            frame_w, frame_h = int(frame.width), int(frame.height)

        clean_val = (value or "").strip()
        if clean_val:
            toks = [t for t in re.split(r"[\s,]+", clean_val) if t]
            if len(toks) != 4:
                return {"ok": False, "domain": "canvas", "action": "chart_crop", "error": 'chart_crop value expects "X,Y,W,H" in frame px'}
            try:
                fx, fy, fw, fh = float(toks[0]), float(toks[1]), float(toks[2]), float(toks[3])
            except ValueError:
                return {"ok": False, "domain": "canvas", "action": "chart_crop", "error": "invalid chart_crop coordinates"}
            gx0, gy0 = mapping.to_global(fx, fy)
            gw0, gh0 = mapping.scale_delta(fw, fh)
            cw = max(64, min(dw, int(round(abs(gw0)))))
            ch = max(64, min(dh, int(round(abs(gh0)))))
            ox = max(dx, min(dx + dw - cw, int(round(gx0))))
            oy = max(dy, min(dy + dh - ch, int(round(gy0))))
        else:
            strip_w = int(round(amount)) if amount and amount >= 64 else 240
            cw = max(64, min(min(640, dw), strip_w))
            # Use foreground window bounds if large chart window is active, else full display bounds
            u32, k32 = _win32_apis()
            fg = int(self.bg_target_hwnd) if (self.mode == "background" and self.bg_target_hwnd > 0) else int(u32.GetForegroundWindow() or 0)
            win_box: tuple[int, int, int, int] | None = None
            if fg and u32.IsWindowVisible(fg) and not u32.IsIconic(fg):
                _, pname, fpath = _hwnd_proc_info(u32, k32, fg)
                if not _is_spacedive_own_process(pname, fpath):
                    rc = wintypes.RECT()
                    if u32.GetWindowRect(fg, ctypes.byref(rc)):
                        wx = max(dx, int(rc.left))
                        wy = max(dy, int(rc.top))
                        wx2 = min(dx + dw, int(rc.right))
                        wy2 = min(dy + dh, int(rc.bottom))
                        if (wx2 - wx) >= 480 and (wy2 - wy) >= 320:
                            win_box = (wx, wy, wx2 - wx, wy2 - wy)
            if win_box is not None:
                wx, wy, ww, wh = win_box
                cw = min(cw, ww)
                ch = max(64, wh)
                ox = max(dx, min(dx + dw - cw, wx + ww - cw))
                oy = max(dy, min(dy + dh - ch, wy))
            else:
                ch = max(64, dh)
                ox = dx + dw - cw
                oy = dy

        cx_phys = ox + cw * 0.5
        cy_phys = oy + ch * 0.5
        grabbed: tuple[int, int, int, int, str] | None = None
        if self.smart_backend is not None and hasattr(self.smart_backend, "grab_native_patch"):
            grabbed = await asyncio.to_thread(
                self.smart_backend.grab_native_patch,
                cx_phys,
                cy_phys,
                cw,
                ch,
                92,
                disp_bounds,
                list(self.secure_rects),
            )
        if grabbed is None:
            grabbed = await asyncio.to_thread(
                _grab_native_crop_jpeg,
                cx_phys,
                cy_phys,
                cw,
                ch,
                disp_bounds,
                list(self.secure_rects),
                92,
            )
        if grabbed is None:
            return {"ok": False, "domain": "canvas", "action": "chart_crop", "error": "chart_crop_capture_failed"}

        act_ox, act_oy, act_cw, act_ch, raw_b64 = grabbed
        stamped_b64, frame_y_range = await asyncio.to_thread(
            _stamp_chart_crop_ruler,
            raw_b64,
            oy=act_oy,
            ch=act_ch,
            mapping=mapping,
        )
        return {
            "ok": True,
            "domain": "canvas",
            "action": "chart_crop",
            "origin_phys": [act_ox, act_oy],
            "size_phys": [act_cw, act_ch],
            "display_phys": [dw, dh],
            "frame_size": [frame_w, frame_h],
            "frame_y_range": frame_y_range,
            "major_tick_frame_px": 50,
            "minor_tick_frame_px": 25,
            "phys_per_frame_y": round(float(mapping.height_pt) / max(1.0, float(mapping.shot_h)), 4),
            "jpeg_b64": stamped_b64,
        }

    async def _exec_canvas_capcut_action(
        self,
        target: str,
        value: str,
        amount: float,
        eff_mode: str,
    ) -> dict[str, Any]:
        act_key = (target or value or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not act_key:
            return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": "missing_capcut_action_target"}

        # 120Hz Timeline Playhead Scrub (`value="X1,Y,X2"` or `"X1,Y1,X2,Y2"`)
        if act_key == "scrub":
            toks = [t for t in re.split(r"[\s,]+", (value or "").strip()) if t]
            if len(toks) not in (3, 4):
                return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": 'scrub expects value="X1,Y,X2"'}
            try:
                fx1 = float(toks[0])
                fy1 = float(toks[1])
                fx2 = float(toks[2])
                fy2 = float(toks[3]) if len(toks) == 4 else fy1
            except ValueError:
                return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": "invalid scrub coordinates"}
            scrub_svg = f"M {fx1:.1f} {fy1:.1f} L {fx2:.1f} {fy2:.1f}"
            res_sc = await self._exec_canvas_draw_path(scrub_svg, mode=eff_mode)
            res_sc["action"] = "capcut_action"
            res_sc["capcut_op"] = "scrub"
            return res_sc

        chord_map: dict[str, tuple[str, str]] = {
            "play_pause": ("space", "Play / Pause"),
            "play": ("space", "Play / Pause"),
            "pause": ("space", "Play / Pause"),
            "toggle": ("space", "Play / Pause"),
            "split": ("control+b", "Split Clip (Ctrl+B)"),
            "split_all": ("control+shift+b", "Split All Tracks (Ctrl+Shift+B)"),
            "ripple_trim_left": ("q", "Ripple Trim Left (Q)"),
            "trim_left": ("q", "Ripple Trim Left (Q)"),
            "ripple_trim_right": ("w", "Ripple Trim Right (W)"),
            "trim_right": ("w", "Ripple Trim Right (W)"),
            "prev_cut": ("up", "Previous Cut Point"),
            "next_cut": ("down", "Next Cut Point"),
            "zoom_in": ("control+=", "Timeline Zoom In"),
            "zoom_out": ("control+-", "Timeline Zoom Out"),
            "zoom_fit": ("shift+z", "Zoom to Fit Timeline"),
            "marker": ("m", "Add Marker (M)"),
            "undo": ("control+z", "Undo (Ctrl+Z)"),
            "redo": ("control+shift+z", "Redo (Ctrl+Shift+Z)"),
        }

        if act_key in ("step_frame", "next_frame", "prev_frame"):
            v_low = (value or "").strip().lower()
            is_left = (
                act_key == "prev_frame"
                or v_low in ("left", "prev", "back", "backward", "-1")
                or (amount != -1.0 and amount < 0)
            )
            key_name = "left" if is_left else "right"
            steps = max(1, min(60, int(round(abs(amount))))) if (amount != -1.0 and amount != 0.0) else 1
            if eff_mode in ("guide", "dry-run"):
                return {
                    "ok": True,
                    "domain": "canvas",
                    "action": "capcut_action",
                    "capcut_op": act_key,
                    "dry_run": True,
                    "key": key_name,
                    "steps": steps,
                }
            async with self._cmd_lock:
                for idx in range(steps):
                    if self.killswitch.stopped:
                        return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": "stopped by kill switch"}
                    err_k = await self._press_chord_live(key_name)
                    if err_k:
                        return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": err_k}
                    if idx + 1 < steps:
                        await asyncio.sleep(0.018)
            emit_ui("os_toast", icon="canvas", title="CapCut Step Frame", detail=f"{'←' if is_left else '→'} {steps} frame(s)")
            return {"ok": True, "domain": "canvas", "action": "capcut_action", "capcut_op": act_key, "key": key_name, "steps": steps}

        if act_key not in chord_map:
            return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": f"unsupported_capcut_action:{act_key}"}

        chord, label_txt = chord_map[act_key]
        if eff_mode in ("guide", "dry-run"):
            return {
                "ok": True,
                "domain": "canvas",
                "action": "capcut_action",
                "capcut_op": act_key,
                "dry_run": True,
                "chord": chord,
            }

        # Guard single-key shortcuts (`space`, `q`, `w`, `m`) from accidentally typing into a text box
        if "+" not in chord and chord in ("space", "q", "w", "m"):
            in_input, focus_desc = await self._is_text_or_order_input_focused()
            if in_input:
                return {
                    "ok": False,
                    "domain": "canvas",
                    "action": "capcut_action",
                    "error": f"capcut_focus_in_text_input:{focus_desc}",
                }

        async with self._cmd_lock:
            err_c = await self._press_chord_live(chord)
        if err_c:
            return {"ok": False, "domain": "canvas", "action": "capcut_action", "error": err_c}
        emit_ui("os_toast", icon="canvas", title="CapCut NLE", detail=label_txt)
        return {"ok": True, "domain": "canvas", "action": "capcut_action", "capcut_op": act_key, "chord": chord}

    def _maybe_emit_os_toast(
        self,
        domain: str,
        action: str,
        target: str,
        target2: str,
        value: str,
        amount: float,
        resp: dict[str, Any],
    ) -> None:
        """Emit 120Hz click-through Liquid Glass `#osToastPill` feedback on active OS mutations."""
        if resp.get("ok") is False or action in ("status", "snapshot", "list", "catalog", "search", "explorer_selected"):
            return

        if domain == "media" and action in ("play", "pause", "toggle", "next", "prev"):
            title_track = str(resp.get("title") or "").strip()
            artist = str(resp.get("artist") or "").strip()
            pb_status = str(resp.get("status") or resp.get("playback_status") or action.capitalize()).strip()
            detail = f"{title_track} — {artist}" if (title_track and artist) else (title_track or target or pb_status)
            hdr = {
                "play": "Playing",
                "pause": "Paused",
                "toggle": pb_status or "Media",
                "next": "Next Track",
                "prev": "Previous Track",
            }.get(action, "Media")
            emit_ui("os_toast", icon="media", title=hdr[:40], detail=detail[:72])

        elif domain == "system":
            if action == "volume":
                lvl = resp.get("volume", resp.get("level", amount if amount >= 0 else None))
                muted = bool(resp.get("muted", False))
                lbl_t = f"{target.title()} Volume" if target else "Volume"
                if isinstance(lvl, (int, float)) and 0 <= float(lvl) <= 100:
                    num_lvl = int(round(float(lvl)))
                    emit_ui(
                        "os_toast",
                        icon="mute" if (muted or num_lvl == 0) else "volume",
                        title=lbl_t[:40],
                        detail=f"{num_lvl}%",
                        level=num_lvl,
                    )
                else:
                    emit_ui("os_toast", icon="volume", title=lbl_t[:40], detail=str(value or "Updated")[:40])
            elif action == "mute":
                is_muted = resp.get("muted")
                if is_muted is None:
                    is_muted = value.strip().lower() != "off"
                lbl_t = f"{target.title()} Audio" if target else "System Audio"
                emit_ui(
                    "os_toast",
                    icon="mute" if is_muted else "volume",
                    title=lbl_t[:40],
                    detail="Muted" if is_muted else "Unmuted",
                )
            elif action == "brightness":
                lvl = resp.get("brightness", resp.get("level", amount if amount >= 0 else None))
                if isinstance(lvl, (int, float)) and 0 <= float(lvl) <= 100:
                    num_b = int(round(float(lvl)))
                    emit_ui("os_toast", icon="brightness", title="Brightness", detail=f"{num_b}%", level=num_b)
                else:
                    emit_ui("os_toast", icon="brightness", title="Brightness", detail=str(value or "Updated")[:40])
            elif action == "theme":
                th = str(resp.get("theme") or value or "").strip().lower()
                emit_ui(
                    "os_toast",
                    icon="theme",
                    title="Dark Mode" if th == "dark" else ("Light Mode" if th == "light" else "Windows Theme"),
                    detail="Enabled",
                )
            elif action == "settings":
                emit_ui("os_toast", icon="app", title="Windows Settings", detail=str(resp.get("uri") or target or "ms-settings:")[:64])

        elif domain == "window":
            if action == "snap":
                win_lbl = str(resp.get("title") or resp.get("app") or target or "Active Window")[:36]
                emit_ui("os_toast", icon="window", title="Window Snap", detail=f"{win_lbl} → {value or 'snap'}"[:72])
            elif action == "split":
                emit_ui("os_toast", icon="window", title="Split Screen", detail=f"{target}  |  {target2}"[:72])
            elif action == "pin":
                pinned = resp.get("pinned", value.strip().lower() != "off")
                emit_ui("os_toast", icon="window", title="Always on Top", detail="Pinned" if pinned else "Unpinned")
            elif action == "focus_mode":
                restored = value.strip().lower() == "restore"
                emit_ui("os_toast", icon="window", title="Focus Mode", detail="Windows Restored" if restored else "Background Windows Minimized")
            elif action in ("desktop", "virtual_desktop", "switch_desktop", "desktop_switch", "move_to_desktop"):
                vd_op = str(resp.get("op") or "").strip().lower()
                if vd_op == "move_window":
                    win_lbl = str(resp.get("app") or resp.get("title") or target or "Window")[:30]
                    dst_nm = str(resp.get("target_desktop_name") or f"Desktop {resp.get('target_desktop_index', '')}").strip()
                    emit_ui("os_toast", icon="window", title="Moved to Desktop", detail=f"{win_lbl} → {dst_nm}"[:72])
                elif vd_op in ("switch", "new", "close"):
                    cur_i = resp.get("current_index", "")
                    cnt_i = resp.get("desktop_count", "")
                    cur_nm = str(resp.get("current_name") or f"Desktop {cur_i}").strip()
                    det = f"{cur_nm} ({cur_i}/{cnt_i})" if (cur_i and cnt_i) else cur_nm
                    emit_ui("os_toast", icon="window", title="Virtual Desktop", detail=det[:72])
            elif action == "close":
                emit_ui("os_toast", icon="window", title="Window Closed", detail=str(target or "Foreground")[:48])

        elif domain == "office" and action in ("write", "undo"):
            app_lbl = str(resp.get("app") or "Office").strip()
            addr = str(resp.get("address") or resp.get("selection") or target or "").strip()
            det = ("Preview • " if resp.get("preview") else "") + (addr or action.capitalize())
            emit_ui("os_toast", icon="office", title=f"{app_lbl} {action.capitalize()}"[:40], detail=det[:64])

        elif domain == "app" and action == "calculate":
            expr_s = str(resp.get("expression") or value or "").strip()
            res_s = str(resp.get("result") or "").strip()
            if expr_s and res_s:
                emit_ui("os_toast", icon="app", title="Calculator", detail=f"{expr_s} = {res_s}"[:72])

    async def _exec_app_calculate(
        self,
        raw_expr: str,
        *,
        target: str = "",
        eff_mode: str = "drive",
    ) -> dict[str, Any]:
        """Atomic Windows 11 Calculator Fast-Path:
        Launches/focuses `CalculatorApp.exe` if needed, injects `Escape` + full VirtualKey expression + `Enter`
        in ONE atomic burst (`<25-40ms` keystroke burst, zero per-button thinking!), and verifies the exact
        displayed answer via UIA `AutomationId == 'CalculatorResults'` in `<5ms`."""
        t_start = time.perf_counter()
        expr_candidate = (raw_expr or "").strip()
        if not expr_candidate and target and target.lower() not in ("calculator", "kalkulator", "calc"):
            expr_candidate = target.strip()
        norm_expr = spacedive_win_patch.normalize_calculator_expression(expr_candidate, require_operator=False)
        if not norm_expr:
            return {
                "ok": False,
                "domain": "app",
                "action": "calculate",
                "error": f"invalid_calculator_expression:{expr_candidate[:64]}",
            }

        if eff_mode in ("guide", "dry-run"):
            return {
                "ok": True,
                "domain": "app",
                "action": "calculate",
                "mode": eff_mode,
                "dry_run": True,
                "expression": norm_expr,
                "summary": f"Preview Calculator: {norm_expr}",
            }

        calc_hwnd, calc_title = await asyncio.to_thread(_find_visible_calculator_hwnd)
        launched_new = False
        if calc_hwnd <= 0:
            launched_new = True
            err_open = await asyncio.to_thread(open_windows_app, "calculator:", activate_existing=True)
            if err_open is not None:
                err_open = await asyncio.to_thread(open_windows_app, "Calculator", activate_existing=True)
            if err_open is not None:
                return {"ok": False, "domain": "app", "action": "calculate", "error": err_open}
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                await asyncio.sleep(0.035)
                calc_hwnd, calc_title = await asyncio.to_thread(_find_visible_calculator_hwnd)
                if calc_hwnd > 0:
                    pre_clean, pre_raw, _ = await asyncio.to_thread(read_calculator_results_uia, calc_hwnd)
                    if pre_raw:
                        break
            if calc_hwnd <= 0:
                return {"ok": False, "domain": "app", "action": "calculate", "error": "calculator_window_not_found"}

        async with self._cmd_lock:
            focused_ok = await asyncio.to_thread(_activate_hwnd_reliable, calc_hwnd)
            if not focused_ok:
                await asyncio.sleep(0.025)
                await asyncio.to_thread(_activate_hwnd_reliable, calc_hwnd)
            if launched_new:
                await asyncio.sleep(0.030)

            t_burst0 = time.perf_counter()

            def _send_atomic_calculator_vks() -> None:
                # 1. Clear both Entry (CE) and Memory/Accumulator (C) cleanly via double VK_ESCAPE
                esc_pair = [*self.live_backend._vk_inputs(0x1B, up=False), *self.live_backend._vk_inputs(0x1B, up=True)]
                self.live_backend._dispatch(esc_pair)
                time.sleep(0.002)
                self.live_backend._dispatch(esc_pair)
                time.sleep(0.004)
                # 2. Stream exact VirtualKey accelerators for every digit/operator in FIFO order
                vk_map = spacedive_win_patch._CALC_CHAR_VK_CHORDS
                for ch in norm_expr:
                    spec = vk_map.get(ch)
                    if spec is None:
                        continue
                    vk_code, need_shift = spec
                    ev_list = []
                    if need_shift:
                        ev_list.extend(self.live_backend._vk_inputs(0x10, up=False))
                    ev_list.extend(self.live_backend._vk_inputs(vk_code, up=False))
                    ev_list.extend(self.live_backend._vk_inputs(vk_code, up=True))
                    if need_shift:
                        ev_list.extend(self.live_backend._vk_inputs(0x10, up=True))
                    self.live_backend._dispatch(ev_list)
                    time.sleep(0.0018)
                # 3. Evaluate immediately via VK_RETURN
                enter_pair = [*self.live_backend._vk_inputs(0x0D, up=False), *self.live_backend._vk_inputs(0x0D, up=True)]
                self.live_backend._dispatch(enter_pair)

            try:
                await asyncio.to_thread(_send_atomic_calculator_vks)
            except OSError:
                return {"ok": False, "domain": "app", "action": "calculate", "error": "uipi_elevated_window"}
            burst_ms = (time.perf_counter() - t_burst0) * 1000.0

            # Allow XAML dispatcher 12ms to commit evaluation to `CalculatorResults`, then read UIA (<2.5ms)
            await asyncio.sleep(0.012)
            clean_res, raw_uia, uia_ms = await asyncio.to_thread(read_calculator_results_uia, calc_hwnd)
            # If XAML is still updating on a cold window, poll briefly (up to 6 x 15ms)
            expected_nonzero = any(c in norm_expr for c in "123456789") and norm_expr not in ("0", "0+0", "0-0")
            for _ in range(6):
                if raw_uia and (not expected_nonzero or clean_res not in ("", "0")):
                    break
                await asyncio.sleep(0.015)
                clean_res, raw_uia, uia_ms = await asyncio.to_thread(read_calculator_results_uia, calc_hwnd)

        _, num_val = clean_calculator_display_text(raw_uia or clean_res)
        total_ms = (time.perf_counter() - t_start) * 1000.0
        return {
            "ok": bool(clean_res or raw_uia),
            "domain": "app",
            "action": "calculate",
            "hwnd": int(calc_hwnd),
            "window": spacedive_win_patch.sanitize_untrusted_uia_text(calc_title or "Calculator", max_len=80),
            "launched": launched_new,
            "expression": norm_expr,
            "result": clean_res,
            "result_numeric": num_val,
            "raw_uia_display": spacedive_win_patch.sanitize_untrusted_uia_text(raw_uia, max_len=120),
            "burst_ms": round(burst_ms, 2),
            "uia_read_ms": round(uia_ms, 2),
            "elapsed_ms": round(total_ms, 1),
            "summary": f"{norm_expr} = {clean_res}" if clean_res else norm_expr,
            **({} if (clean_res or raw_uia) else {"error": "calculator_uia_results_empty"}),
        }

    async def handle_os_call(self, d: dict[str, Any]) -> None:
        """Execute WebSocket `os.call` across `canvas` (Python 120Hz) and 7 native C# `SpacediveOsBridge` domains."""
        req_id = str(d.get("req_id", ""))
        if not req_id or self.ws is None:
            return
        domain = str(d.get("domain") or "").strip().lower()
        action = str(d.get("action") or "status").strip().lower()
        target = str(d.get("target") or "").strip()
        target2 = str(d.get("target2") or "").strip()
        value = str(d.get("value") or "")
        amount = float(d.get("amount", -1.0))
        limit = int(d.get("limit", 15))
        eff_mode = str(d.get("mode") or self.mode or "background").strip().lower()

        res: dict[str, Any]
        try:
            if domain == "canvas":
                if action == "draw_path":
                    res = await self._exec_canvas_draw_path(value, mode=eff_mode)
                elif action == "two_point":
                    res = await self._exec_canvas_two_point(value, target=target, mode=eff_mode)
                elif action in ("inspect_menu", "inspect_toolbar"):
                    res = await self._exec_canvas_inspect_menu(target, target2, limit)
                elif action == "hover_probe":
                    res = await self._exec_canvas_hover_probe(target, value, eff_mode)
                elif action == "verify_canvas":
                    res = await self._exec_canvas_verify_canvas(value, amount)
                elif action == "tv_timeframe":
                    res = await self._exec_canvas_tv_timeframe(value or target, eff_mode)
                elif action == "chart_crop":
                    res = await self._exec_canvas_chart_crop(value, amount)
                elif action == "capcut_drafts":
                    res = await asyncio.to_thread(_inspect_capcut_drafts, target, limit)
                elif action == "capcut_action":
                    res = await self._exec_canvas_capcut_action(target, value, amount, eff_mode)
                else:
                    res = {"ok": False, "domain": "canvas", "action": action, "error": f"unknown_canvas_action:{action}"}
            elif domain in ("app", "apps") and action in ("calculate", "calc", "eval"):
                res = await self._exec_app_calculate(value, target=target, eff_mode=eff_mode)
                self._maybe_emit_os_toast("app", "calculate", target, target2, value, amount, res)
            else:
                is_office_preview = domain == "office" and action == "write" and eff_mode in ("guide", "dry-run")
                uia_action = "read" if is_office_preview else action
                uia_target = (target or "selection") if is_office_preview else target
                uia_timeout = 0.85 if (domain == "context" and action == "snapshot") else 4.5
                uia_resp = await self.uia.request(
                    "os",
                    timeout=uia_timeout,
                    domain=domain,
                    action=uia_action,
                    target=uia_target,
                    target2=target2,
                    value="" if is_office_preview else value,
                    amount=amount,
                    limit=limit,
                    mode=eff_mode,
                )
                if isinstance(uia_resp, dict):
                    res = {k: v for k, v in uia_resp.items() if k != "id"}
                else:
                    res = {"ok": False, "domain": domain, "action": action, "error": "uia_os_unavailable"}

                # Resilient Python fallbacks for `system.settings` & `app.open_uri` if daemon returned unknown_op
                if res.get("ok") is False and res.get("error") in ("unknown_op", "uia_os_unavailable"):
                    if domain == "system" and action == "settings":
                        uri = spacedive_win_patch.resolve_settings_uri(target)
                        if uri is not None:
                            err_s = await asyncio.to_thread(open_windows_app, uri, activate_existing=True)
                            res = {"ok": err_s is None, "domain": "system", "action": "settings", "uri": uri, **({"error": err_s} if err_s else {})}
                    elif domain == "app" and action in ("open_uri", "launch"):
                        err_a = await asyncio.to_thread(open_windows_app, target, activate_existing=(eff_mode != "background"))
                        res = {"ok": err_a is None, "domain": "app", "action": action, "target": target, **({"error": err_a} if err_a else {})}

                if is_office_preview and res.get("ok") is True:
                    res["action"] = "write"
                    res["dry_run"] = True
                    res["preview"] = True
                    res["proposed_value"] = value

                # Office 120Hz Manta + Liquid Glass `highlight` Synergy (`rect_phys`)
                if domain == "office" and isinstance(res.get("rect_phys"), dict):
                    rp = res["rect_phys"]
                    with suppress(KeyError, TypeError, ValueError):
                        rx = float(rp["x"])
                        ry = float(rp["y"])
                        rw = max(16.0, float(rp["w"]))
                        rh = max(16.0, float(rp["h"]))
                        rcx = float(rp.get("cx", rx + rw * 0.5))
                        rcy = float(rp.get("cy", ry + rh * 0.5))
                        hl_args: dict[str, Any] = {
                            "x": round(rx, 1),
                            "y": round(ry, 1),
                            "w": round(rw, 1),
                            "h": round(rh, 1),
                        }
                        lbl_cell = str(res.get("address") or res.get("selection") or target or "").strip()[:40]
                        if lbl_cell:
                            hl_args["label"] = ("Preview " + lbl_cell) if is_office_preview else lbl_cell
                        if not _draw_overlaps_secure_rect(hl_args, self.secure_rects):
                            emit_ui(
                                "fly",
                                x=round(rcx, 1),
                                y=round(rcy, 1),
                                ripple=(action == "write" and not is_office_preview),
                                hold_s=1.8,
                                summary=f"{res.get('app') or 'Office'} • {lbl_cell or action}",
                            )
                            self.last_tip = (rcx, rcy)
                            emit_ui("draw", verb="highlight", args=hl_args, ttl_s=3.6)

                self._maybe_emit_os_toast(domain, action, target, target2, value, amount, res)
        except Exception as exc:
            log_err(f"handle_os_call({domain}.{action}) error: {exc}")
            res = {"ok": False, "domain": domain, "action": action, "error": f"os_bridge_exception: {exc}"}

        with suppress(Exception):
            await self.send_ws("os.result", req_id=req_id, result=res)

    async def _handle_voice_partial(self, partial_text: str) -> None:
        """Speculative Voice Pre-Warming while the user is still speaking (`>= 2` words)."""
        clean = (partial_text or "").strip()
        if not clean:
            return
        now = time.monotonic()
        if self._speech_onset_pointer is None or (now - self._speech_onset_pointer[2]) > 15.0:
            cur = _safe_cursor_position()
            if cur is not None:
                self._speech_onset_pointer = (cur[0], cur[1], now)

        words = [w for w in re.findall(r"\w+", clean) if len(w) > 1]
        if len(words) < 2:
            return

        self.wake_capture(12.0)
        if (now - self._last_voice_prewarm_t) < 0.45:
            return
        self._last_voice_prewarm_t = now

        # 1. Pre-check `find_window` if `"di <app>"` / `"buka <app>"` / `"on <app>"` / `"open <app>"` is mentioned
        pre_hwnd = int(self.bg_target_hwnd) if (self.mode == "background" and self.bg_target_hwnd > 0) else 0
        m_app = _VOICE_APP_MENTION_RE.search(clean)
        if m_app:
            app_mention = m_app.group(1).strip()
            if len(app_mention) >= 2:
                mapped_app = spacedive_win_patch._ID_OPEN_APP_ALIASES.get(app_mention.lower(), app_mention)
                f_resp = await self.uia.request("find_window", timeout=0.75, lock_timeout=0.25, text=mapped_app)
                if isinstance(f_resp, dict) and f_resp.get("ok") is True and int(f_resp.get("hwnd") or 0) > 0:
                    self._speculative_window_cache = (time.monotonic(), mapped_app.lower(), f_resp)
                    if self.mode == "background":
                        pre_hwnd = int(f_resp["hwnd"])

        # 2. Pre-warm `ax_query` into `4.5s` cache so end-of-speech turn-start takes <1ms!
        ax_kwargs: dict[str, Any] = {"hwnd": pre_hwnd} if pre_hwnd > 0 else {}
        ax_resp = await self.uia.request("ax_query", timeout=1.1, lock_timeout=0.30, **ax_kwargs)
        if isinstance(ax_resp, dict) and ax_resp.get("ok") is True:
            if "secure_rects" in ax_resp:
                self._update_secure_rects_from_uia(ax_resp.get("secure_rects"), from_full_scan=True)
            self._speculative_ax_cache = (time.monotonic(), pre_hwnd, ax_resp)

    def _schedule_google_oauth_prewarm(self, provider_spec: str) -> None:
        """Fire-and-forget background `google_oauth_provider.prewarm_async()` so Turn 1 skips cold `agy acp` boot."""
        if getattr(self, "_oauth_prewarm_started", False):
            return
        self._oauth_prewarm_started = True

        async def _prewarm_runner() -> None:
            try:
                import google_oauth_provider as _go_mod

                fn = getattr(_go_mod, "prewarm_async", None)
                if callable(fn):
                    model_id = provider_spec.partition(":")[2].strip() or "gemini-helium-low"
                    try:
                        await fn(model_id)
                    except TypeError:
                        await fn()
            except Exception as exc:
                log_err(f"google_oauth_provider.prewarm_async skipped: {type(exc).__name__}: {exc}")

        asyncio.create_task(_prewarm_runner())

    async def ws_loop(self) -> None:
        while self.running:
            try:
                if self.brain_proc is not None and self.brain_proc.poll() is not None:
                    log_err(f"Patched brain exited with code {self.brain_proc.returncode}; restarting")
                    self.brain_proc = None
                    self.owner_token = None
                if self.brain_proc is None:
                    proc, actual_port, token = await asyncio.to_thread(start_bundled_brain, self.preferred_port)
                    self.brain_proc = proc
                    self.port = actual_port
                    self.ws_url = f"ws://127.0.0.1:{self.port}/v1/session"
                    self.owner_token = token
                await self.uia.ensure_started()

                displays_payload = [
                    {
                        "id": int(d.display_id),
                        "width_pt": int(d.width_pt),
                        "height_pt": int(d.height_pt),
                        "scale": float(d.scale),
                        "origin": [int(d.x), int(d.y)],
                    }
                    for d in list_displays()
                ]
                if not displays_payload:
                    displays_payload = [
                        {"id": 1, "width_pt": 1920, "height_pt": 1080, "scale": 1.0, "origin": [0, 0]}
                    ]

                async with ws_connect(self.ws_url, max_size=16 << 20, proxy=None) as ws:
                    self.ws = ws
                    self.last_cmd_id = ""
                    self.wake_capture(6.0)
                    owner_fields: dict[str, Any] = {}
                    owner_nonce = ""
                    if self.owner_token:
                        owner_nonce = secrets.token_hex(24)
                        owner_fields = {
                            "owner_nonce": owner_nonce,
                            "owner_proof": compute_owner_proof(self.owner_token, OWNER_APP_ROLE, owner_nonce),
                        }
                    await self.send_ws(
                        "session.create",
                        client="Spacedive/0.6.0",
                        platform="windows",
                        mode=self.mode,
                        modes=list(VALID_MODES),
                        drive_consent=bool(self.user_consented_drive),
                        capabilities=[
                            "draw",
                            "ax.query",
                            "ax.elements.win",
                            "native.crop",
                            "os.call",
                            "temporal.echo",
                            "routines",
                            "live",
                            "voice.out",
                        ],
                        displays=displays_payload,
                        **owner_fields,
                    )
                    pump_task = asyncio.create_task(self.frame_pump())
                    state_task = asyncio.create_task(self.state_pump())
                    try:
                        async for raw in ws:
                            if isinstance(raw, bytes):
                                if len(raw) > HEADER.size:
                                    b_kind, _b_ts, _b_seq = HEADER.unpack_from(raw)
                                    if b_kind == 3:
                                        pcm_payload = raw[HEADER.size :]
                                        if pcm_payload:
                                            emit_ui(
                                                "live_audio_out",
                                                pcmB64=base64.b64encode(pcm_payload).decode("ascii"),
                                                rate=24000,
                                            )
                                continue
                            ev = json.loads(raw)
                            kind = ev.get("type", "")
                            d = ev.get("data") or {}
                            if kind == "session.created":
                                if self.owner_token and owner_nonce:
                                    expected_proof = compute_owner_proof(
                                        self.owner_token, OWNER_BRAIN_ROLE, owner_nonce
                                    )
                                    got_proof = str(d.get("owner_proof") or "")
                                    if not hmac.compare_digest(got_proof, expected_proof):
                                        raise RuntimeError("brain owner_proof mismatch on session.created")
                                # Enable 6-task follow-up `Session._history` immediately on connect!
                                if self.session_memory_text:
                                    await self.send_ws("memory.set", text=self.session_memory_text)
                                if self.saved_routines and d.get("routines") is True:
                                    await self.send_ws("routines.set", routines=self.saved_routines)
                                emit_ui(
                                    "connected",
                                    session=d.get("session"),
                                    brain=d.get("brain"),
                                    provider=d.get("provider"),
                                    decider=d.get("decider"),
                                    stt=d.get("stt"),
                                    routines=bool(d.get("routines")),
                                    voice_local=bool(d.get("voice_local")),
                                    port=self.port,
                                    mode=self.mode,
                                )
                                prov_now = str(d.get("provider") or getattr(self.cfg, "provider", "") or "").strip().lower()
                                if prov_now.startswith(("google-oauth:", "agy:", "antigravity:", "gemini-ultra:")):
                                    self._schedule_google_oauth_prewarm(prov_now)
                            elif kind == "computer.label.updated":
                                lbl = str(d.get("label", "Listening"))
                                det = str(d.get("detail", ""))
                                if det.startswith("mode:"):
                                    synced_mode = det.partition(":")[2].strip()
                                    if synced_mode in VALID_MODES:
                                        self.mode = synced_mode
                                        if synced_mode == "drive":
                                            self.user_consented_drive = True
                                        elif synced_mode in ("dry-run", "guide"):
                                            self.user_consented_drive = False
                                        if synced_mode != "background":
                                            self.clear_bg_target_hwnd()
                                        emit_ui("mode", mode=self.mode)
                                    det = ""
                                self.task_active = lbl in ("Thinking", "Working", "Waiting for you")
                                if self.task_active:
                                    self.wake_capture(14.0)
                                emit_ui("label", label=lbl, detail=det)
                            elif kind == "task.updated":
                                st = str(d.get("state", ""))
                                self.task_active = st in ("active", "running", "queued")
                                if not self.task_active:
                                    self._pending_confirm_id = ""
                                if self.task_active:
                                    self.wake_capture(14.0)
                                clean_notes = _sanitize_user_task_notes(d.get("notes") or [])
                                emit_ui(
                                    "task",
                                    task_id=d.get("task_id"),
                                    title=d.get("title", ""),
                                    state=st,
                                    notes=clean_notes,
                                    origin=d.get("origin", "user"),
                                    **({"routine": d["routine"]} if isinstance(d.get("routine"), dict) else {}),
                                )
                            elif kind == "computer.safety.started":
                                self.wake_capture(12.0)
                                tgt = d.get("target")
                                frame_now = self.ring.newest()
                                if isinstance(tgt, dict) and "x" in tgt and "y" in tgt and frame_now is not None:
                                    gx, gy = Mapping.for_frame(frame_now).to_global(float(tgt["x"]), float(tgt["y"]))
                                    emit_ui("fly", x=gx, y=gy, ripple=False, hold_s=0.45, summary="Safety check...")
                            elif kind == "computer.safety.finished":
                                if self._pending_confirm_id or d.get("confirm_id"):
                                    resolved_cid = str(d.get("confirm_id") or self._pending_confirm_id or "")
                                    self._pending_confirm_id = ""
                                    emit_ui(
                                        "confirm_resolved",
                                        confirm_id=resolved_cid,
                                        approved=not bool(d.get("withdrawn")),
                                    )
                                if d.get("withdrawn") is True:
                                    cx, cy = _safe_cursor_position() or self.last_tip
                                    emit_ui("fly", x=cx + 24.0, y=cy + 20.0, ripple=False, hold_s=0.2, summary="")
                            elif kind == "say":
                                emit_ui("say", text=d.get("text", ""))
                            elif kind == "error":
                                emit_ui(
                                    "error",
                                    code=d.get("code", ""),
                                    message=d.get("message", "Task failed"),
                                    speech_fallback=bool(d.get("speech_fallback")),
                                )
                            elif kind == "live.state":
                                self.live_active = bool(d.get("on"))
                                prov_name = str(d.get("provider") or "")
                                err_msg = str(d.get("error") or "").strip()
                                raw_rate = d.get("audio_rate")
                                if isinstance(raw_rate, (int, float)) and int(raw_rate) > 0:
                                    self._live_audio_rate = int(raw_rate)
                                if self.live_active:
                                    self.wake_capture(30.0)
                                    live_state_str = "connected"
                                elif err_msg:
                                    live_state_str = "error"
                                else:
                                    live_state_str = "stopped"
                                emit_ui(
                                    "live_state",
                                    on=self.live_active,
                                    state=live_state_str,
                                    provider=prov_name,
                                    detail=prov_name if self.live_active else "",
                                    fps=d.get("fps"),
                                    audio_rate=self._live_audio_rate,
                                    error=err_msg,
                                )
                            elif kind == "live.transcript":
                                raw_role = str(d.get("role", "agent") or "agent")
                                who_val = "user" if raw_role == "user" else "assistant"
                                is_final = bool(d.get("final"))
                                emit_ui(
                                    "live_transcript",
                                    who=who_val,
                                    role=raw_role,
                                    text=str(d.get("text", "") or ""),
                                    final=is_final,
                                )
                                if who_val == "assistant" and is_final:
                                    emit_ui(
                                        "live_activity",
                                        kind="turn_complete",
                                        who="agent",
                                        active=False,
                                        interrupted=False,
                                    )
                            elif kind == "live.activity":
                                who_act = str(d.get("who", "agent") or "agent")
                                is_act = bool(d.get("active"))
                                is_int = bool(d.get("interrupted"))
                                if is_int:
                                    act_kind = "interrupted"
                                elif who_act == "user":
                                    act_kind = "listening" if is_act else "turn_complete"
                                else:
                                    act_kind = "speaking" if is_act else "turn_complete"
                                emit_ui(
                                    "live_activity",
                                    kind=act_kind,
                                    who=who_act,
                                    active=is_act,
                                    interrupted=is_int,
                                )
                            elif kind == "ink.draw":
                                frame = self.ring.newest()
                                params = dict(d.get("params") or {})
                                if frame is not None:
                                    params = scale_draw_args(
                                        str(d.get("shape", "rect")), params, Mapping.for_frame(frame)
                                    )
                                if not _draw_overlaps_secure_rect(params, self.secure_rects):
                                    emit_ui(
                                        "draw",
                                        verb=d.get("shape", "rect"),
                                        args={**params, "color": d.get("color", "#7EAFFF")},
                                        ttl_ms=d.get("ttl_ms", 1800),
                                    )
                            elif kind == "confirm.request":
                                cid_req = str(d.get("confirm_id", ""))
                                self._pending_confirm_id = cid_req
                                emit_ui(
                                    "confirm",
                                    confirm_id=cid_req,
                                    summary=d.get("summary", "Confirm action"),
                                    countdown_s=float(d.get("countdown_s", 60)),
                                )
                            elif kind == "computer.commands":
                                asyncio.create_task(self.handle_commands(list(d.get("cmds") or [])))
                            elif kind == "ax.query":
                                asyncio.create_task(self.handle_ax_query(str(d.get("query_id", ""))))
                            elif kind == "native.crop":
                                asyncio.create_task(self.handle_native_crop(dict(d)))
                            elif kind == "os.call":
                                asyncio.create_task(self.handle_os_call(dict(d)))
                            elif kind == "temporal.begin":
                                asyncio.create_task(self.handle_temporal_begin(dict(d)))
                            elif kind == "temporal.finish":
                                asyncio.create_task(self.handle_temporal_finish(dict(d)))
                    finally:
                        pump_task.cancel()
                        state_task.cancel()
                        self._pending_confirm_id = ""
                        if self.live_active:
                            self.live_active = False
                            emit_ui("live_state", on=False, state="error", detail="", error="Bridge disconnected")
                        self.ws = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log_err(f"WebSocket session loop error: {type(exc).__name__}: {exc}")
                emit_ui("disconnected", reason=str(exc)[:200])
                await asyncio.sleep(1.2)

    def start_stdin_reader(self, loop: asyncio.AbstractEventLoop) -> None:
        def reader() -> None:
            try:
                for line in sys.stdin:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        cmd = json.loads(line)
                    except ValueError:
                        continue
                    loop.call_soon_threadsafe(self._stdin_queue.put_nowait, cmd)
            except Exception:
                pass
            loop.call_soon_threadsafe(self._stdin_queue.put_nowait, None)

        threading.Thread(target=reader, name="ui-stdin", daemon=True).start()

    async def ui_command_loop(self) -> None:
        while self.running:
            cmd = await self._stdin_queue.get()
            if cmd is None:
                self.running = False
                break
            op = cmd.get("op")
            try:
                if op == "quit":
                    self.running = False
                    break
                elif op == "voice_partial":
                    partial_txt = str(cmd.get("text", "")).strip()
                    if partial_txt:
                        prev_task = self._voice_partial_task
                        if prev_task is not None and not prev_task.done():
                            prev_task.cancel()
                        self._voice_partial_task = asyncio.create_task(self._handle_voice_partial(partial_txt))
                elif op == "ask":
                    text = str(cmd.get("text", "")).strip()
                    prev_partial = self._voice_partial_task
                    if prev_partial is not None:
                        if not prev_partial.done():
                            prev_partial.cancel()
                        self._voice_partial_task = None
                    if text and self.ws is None:
                        emit_ui("error", code="bridge", message="Bridge disconnected")
                    elif text and self.ws is not None:
                        self.wake_capture(14.0)
                        is_spoken = cmd.get("spoken") is True
                        now_m = time.monotonic()
                        onset = self._speech_onset_pointer
                        self._speech_onset_pointer = None
                        if is_spoken and onset is not None and (now_m - onset[2]) <= 15.0:
                            cx, cy = onset[0], onset[1]
                        else:
                            cx, cy = _safe_cursor_position() or self.last_tip
                        self.last_tip = (cx + 24.0, cy + 20.0)
                        extra_ask: dict[str, Any] = {}
                        if cmd.get("routine_only") is True:
                            extra_ask["routine_only"] = True
                        elif cmd.get("replay") is True:
                            extra_ask["replay"] = True
                        else:
                            if is_spoken:
                                extra_ask["spoken"] = True
                            extra_ask["pointer"] = {"x": round(float(cx), 1), "y": round(float(cy), 1)}
                            if is_spoken or _DEICTIC_ASK_RE.search(text):
                                sel_resp = await self.uia.request("selected_text", timeout=0.30, lock_timeout=0.15)
                                if isinstance(sel_resp, dict) and sel_resp.get("ok") is True:
                                    sel_val = str(sel_resp.get("text") or "").strip()
                                    if sel_val:
                                        extra_ask["selected_text"] = sel_val[:240]
                        await self.send_ws("input.text.append", text=text, **extra_ask)
                elif op == "set_speed":
                    raw_lvl = cmd.get("level", cmd.get("speedLevel", cmd.get("speed", 3)))
                    try:
                        lvl = max(1, min(5, int(raw_lvl)))
                    except (TypeError, ValueError):
                        lvl = 3
                    self.speed_level = lvl
                    self.speed_scale = SPEED_LEVEL_MULTIPLIERS.get(lvl, 1.0)
                elif op == "set_target_app":
                    raw_hwnd = cmd.get("hwnd")
                    raw_name = str(cmd.get("app") or cmd.get("name") or cmd.get("text") or "").strip()
                    if isinstance(raw_hwnd, int) and raw_hwnd > 0:
                        u32, _ = _win32_apis()
                        title = _hwnd_title(u32, raw_hwnd) if u32.IsWindow(raw_hwnd) else ""
                        if title or u32.IsWindow(raw_hwnd):
                            self.set_bg_target_hwnd(raw_hwnd, title or raw_name)
                        else:
                            self.clear_bg_target_hwnd()
                    elif raw_name:
                        found_hwnd, found_title = await self._resolve_window_for_background(raw_name)
                        if found_hwnd > 0:
                            self.set_bg_target_hwnd(found_hwnd, found_title or raw_name)
                        else:
                            self.clear_bg_target_hwnd()
                    else:
                        self.clear_bg_target_hwnd()
                elif op == "routines_set":
                    routines_list = cmd.get("routines")
                    if isinstance(routines_list, list):
                        self.saved_routines = routines_list
                        if self.ws is not None:
                            await self.send_ws("routines.set", routines=routines_list)
                elif op == "run_routine":
                    rname = str(cmd.get("name", "")).strip()
                    if rname and self.ws is not None:
                        self.wake_capture(12.0)
                        await self.send_ws("input.text.append", text=rname, routine_only=True)
                elif op == "live_start":
                    if self.ws is None:
                        self.live_active = False
                        emit_ui("live_state", on=False, state="error", detail="", error="Bridge disconnected")
                    else:
                        self.wake_capture(30.0)
                        prov = cmd.get("provider")
                        chosen_prov = prov.strip() if isinstance(prov, str) and prov.strip() else ""
                        if not chosen_prov:
                            env_prov = os.environ.get("SPACEDIVE_LIVE_PROVIDER", "").strip()
                            cfg_prov = str(getattr(self.cfg, "live_provider", "") or "").strip()
                            if env_prov:
                                chosen_prov = env_prov
                            elif not cfg_prov or cfg_prov in _OBSOLETE_LIVE_PROVIDERS:
                                chosen_prov = DEFAULT_LIVE_PROVIDER
                        payload_live: dict[str, Any] = {"speak": bool(cmd.get("speak", True))}
                        if chosen_prov:
                            payload_live["provider"] = chosen_prov
                        self._audio_seq = 0
                        await self.send_ws("live.start", **payload_live)
                elif op == "live_stop":
                    self.live_active = False
                    if self.ws is not None:
                        await self.send_ws("live.stop")
                elif op == "live_audio":
                    if self.ws is not None and self.live_active:
                        pcm_b64 = cmd.get("pcm_b64") or cmd.get("pcmB64") or ""
                        if isinstance(pcm_b64, str) and pcm_b64:
                            try:
                                pcm_bytes = base64.b64decode(pcm_b64)
                            except Exception:
                                pcm_bytes = b""
                            if len(pcm_bytes) >= 2:
                                if len(pcm_bytes) % 2:
                                    pcm_bytes = pcm_bytes[:-1]
                                try:
                                    in_rate = int(cmd.get("rate") or 16000)
                                except (TypeError, ValueError):
                                    in_rate = 16000
                                if in_rate <= 0:
                                    in_rate = 16000
                                target_rate = self._live_audio_rate or 24000
                                if in_rate != target_rate:
                                    pcm_bytes = _bridge_resample_pcm16(pcm_bytes, in_rate, target_rate)
                                if pcm_bytes:
                                    self._audio_seq = (self._audio_seq + 1) & 0xFFFFFFFF
                                    ts = max(0.0, float(self.clock.now()))
                                    with suppress(Exception):
                                        await self.ws.send(HEADER.pack(2, ts, self._audio_seq) + pcm_bytes)
                elif op == "memory_set":
                    mem_txt = str(cmd.get("text", ""))[:2000]
                    self.session_memory_text = mem_txt
                    if self.ws is not None:
                        await self.send_ws("memory.set", text=mem_txt)
                elif op == "answer_insert":
                    ins_txt = str(cmd.get("text", "")).strip()
                    if ins_txt and self.ws is not None:
                        self.wake_capture(10.0)
                        await self.send_ws("answer.insert", text=ins_txt[:2000])
                elif op == "set_provider":
                    new_prov = str(cmd.get("provider", "")).strip()
                    if new_prov:
                        res = await control_call(self.port, "set_provider", provider=new_prov)
                        emit_ui("provider", provider=str((res or {}).get("provider", new_prov)))
                elif op == "set_mode":
                    new_mode = str(cmd.get("mode", "dry-run")).strip().lower()
                    if new_mode not in VALID_MODES:
                        raise ValueError(f"Unsupported mode: {new_mode!r}")
                    self.user_consented_drive = new_mode == "drive"
                    if new_mode != "background":
                        self.clear_bg_target_hwnd()
                    # Push updated `drive_consent` first so `Session.validate_mode("drive")` sees UI consent immediately!
                    if self.ws is not None:
                        await self._push_client_state_now()
                    if new_mode == self.mode:
                        emit_ui("mode", mode=self.mode)
                    else:
                        res = await control_call(self.port, "set_mode", mode=new_mode)
                        self.mode = str((res or {}).get("mode", new_mode))
                        emit_ui("mode", mode=self.mode)
                elif op == "stop":
                    self.task_active = False
                    self._pending_confirm_id = ""
                    with suppress(OSError):
                        self.live_executor.release_all()
                    await control_call(self.port, "stop")
                    emit_ui("stopped")
                elif op == "confirm":
                    cid = str(cmd.get("confirm_id", ""))
                    approved = bool(cmd.get("approved", False))
                    if not cid or cid == self._pending_confirm_id:
                        self._pending_confirm_id = ""
                    self.wake_capture(12.0)
                    await self.send_ws("confirm.reply", confirm_id=cid, approved=approved)
                elif op == "set_takeover":
                    self.mouse_takeover_yield = bool(cmd.get("enabled", True))
                elif op == "clear_draw":
                    if self.ws is not None:
                        await self.send_ws("draw.event", kind="cleared", ids=[], by="user")
            except Exception as exc:
                log_err(f"UI command op={op!r} failed: {exc}")
                emit_ui("error", code="bridge", message=str(exc)[:160])

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        _ensure_child_job_object()
        await self.uia.ensure_started()
        self.start_capture_and_hooks(loop)
        self.start_stdin_reader(loop)
        ws_task = asyncio.create_task(self.ws_loop())
        ui_task = asyncio.create_task(self.ui_command_loop())
        try:
            await ui_task
        finally:
            self.running = False
            ws_task.cancel()
            await asyncio.gather(ws_task, return_exceptions=True)
            with suppress(OSError):
                self.live_executor.release_all()
            await self.uia.close()
            if self.capturer:
                self.capturer.stop()
            if self.monitor:
                self.monitor.stop()
            if self.brain_proc is not None:
                try:
                    # Closing stdin triggers `_win32_exit_with_app`'s graceful `KeyboardInterrupt`,
                    # unwinding `_WindowsControl.__aexit__` so `control-<port>.json` unlinks cleanly!
                    if self.brain_proc.stdin:
                        self.brain_proc.stdin.close()
                    try:
                        self.brain_proc.wait(timeout=1.8)
                    except subprocess.TimeoutExpired:
                        self.brain_proc.terminate()
                except Exception:
                    pass
                with suppress(OSError):
                    Path(socket_path(self.port)).unlink(missing_ok=True)
        return 0


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Spacedive Windows Session Bridge")
    parser.add_argument("--mode", default=None, help="Initial session mode (drive, background, guide, dry-run)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Spacedive brain WebSocket port")
    args, _ = parser.parse_known_args(argv)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_cli_args(argv)
    initial_mode = resolve_initial_mode(args.mode)
    bridge = SpacediveSessionBridge(port=int(args.port), mode=initial_mode)
    return asyncio.run(bridge.run())


if __name__ == "__main__":
    sys.exit(main())
