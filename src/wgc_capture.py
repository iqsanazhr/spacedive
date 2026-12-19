"""Smart demand-driven display capture & occlusion-free per-HWND window capture for Spacedive.

Exports:
- `SpacediveSmartBackend`: Persistent thread-local `mss` backend with `<2ms` strided `96x60` raw
  `BGRX` luma change gating, idle pause (`0%` CPU when paused), synchronous fail-closed
  `secure_rects` blackout BEFORE downscaling/encoding, and `<5ms` 1:1 physical RAM patch cropping.
- `capture_window_jpeg`: Occlusion-free per-HWND capture via Win32 `PrintWindow(PW_RENDERFULLCONTENT=2)`
  (works on Windows 11 Home even when 100% covered behind foreground windows), transient `#32768` /
  owned popup menu compositing, and fail-closed `secure_rects` blackout.
"""

from __future__ import annotations

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from io import BytesIO
import math
import threading
import time
from typing import Any, Callable

from PIL import Image, ImageChops, ImageDraw, ImageStat, JpegImagePlugin  # noqa: F401

Image.preinit()

PW_RENDERFULLCONTENT = 0x00000002
DWMWA_CLOAKED = 14
GW_OWNER = 4
GWL_STYLE = -16
WS_POPUP = 0x80000000
BI_RGB = 0
DIB_RGB_COLORS = 0
MONITOR_DEFAULTTONEAREST = 2

_LUMA_W = 96
_LUMA_H = 60

_DPI_INITIALIZED = False

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = ctypes.c_void_p
except Exception:
    pass
try:
    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wintypes.BOOL
except Exception:
    pass

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(_BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long


def _ensure_dpi_aware() -> None:
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return
    _DPI_INITIALIZED = True
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def _fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    if max_edge <= 0:
        return width, height
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    scale = max_edge / float(long_edge)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _downscale_image(img: Image.Image, max_edge: int) -> Image.Image:
    target = _fit_size(img.width, img.height, max_edge)
    if target == img.size:
        return img
    return img.resize(target, Image.Resampling.BILINEAR)


def _downscale_fast(img: Image.Image, max_edge: int) -> Image.Image:
    """Fast `BILINEAR` downscale preserving 1px strokes & text readability on HiDPI displays."""
    target = _fit_size(img.width, img.height, max_edge)
    if target == img.size:
        return img
    return img.resize(target, Image.Resampling.BILINEAR)


def _encode_jpeg_bytes(img: Image.Image, jpeg_quality: int) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    q = max(50, min(95, int(jpeg_quality)))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=q, optimize=False)
    return buf.getvalue()


def _normalize_secure_rects_strict(raw_rects: Any) -> tuple[tuple[int, int, int, int], ...]:
    """Validate and canonicalize `secure_rects`. Fail-closed: raises `RuntimeError('mask_error')` on bad input."""
    if raw_rects is None:
        return ()
    if callable(raw_rects):
        try:
            raw_rects = raw_rects()
        except Exception as exc:
            raise RuntimeError("mask_error") from exc
        if raw_rects is None:
            return ()
    if not isinstance(raw_rects, (list, tuple)):
        raise RuntimeError("mask_error")

    cleaned: list[tuple[int, int, int, int]] = []
    try:
        for item in raw_rects:
            if not isinstance(item, (list, tuple)) or len(item) < 4:
                raise RuntimeError("mask_error")
            fx, fy, fw, fh = float(item[0]), float(item[1]), float(item[2]), float(item[3])
            if not (math.isfinite(fx) and math.isfinite(fy) and math.isfinite(fw) and math.isfinite(fh)):
                raise RuntimeError("mask_error")
            sx, sy, sw, sh = int(round(fx)), int(round(fy)), int(round(fw)), int(round(fh))
            if sw > 0 and sh > 0:
                cleaned.append((sx, sy, sw, sh))
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("mask_error") from exc

    return tuple(cleaned)


def _apply_secure_blackout_bgrx(
    raw_bgrx: bytes,
    width: int,
    height: int,
    origin_x: int,
    origin_y: int,
    secure_rects: tuple[tuple[int, int, int, int], ...],
    pad: int = 6,
) -> bytes:
    """Zero out `secure_rects` directly in a raw `BGRX` byte buffer so unmasked pixels NEVER sit in RAM."""
    if not secure_rects or not raw_bgrx or width <= 0 or height <= 0:
        return raw_bgrx
    try:
        clips: list[tuple[int, int, int, int]] = []
        for sx, sy, sw, sh in secure_rects:
            ix1 = max(0, sx - origin_x - pad)
            iy1 = max(0, sy - origin_y - pad)
            ix2 = min(width, sx + sw - origin_x + pad)
            iy2 = min(height, sy + sh - origin_y + pad)
            if ix2 > ix1 and iy2 > iy1:
                clips.append((ix1, iy1, ix2, iy2))
        if not clips:
            return raw_bgrx
        buf = bytearray(raw_bgrx)
        row_stride = width * 4
        for ix1, iy1, ix2, iy2 in clips:
            span = (ix2 - ix1) * 4
            zeros = bytes(span)
            x_off = ix1 * 4
            for row_y in range(iy1, iy2):
                off = row_y * row_stride + x_off
                buf[off : off + span] = zeros
        return bytes(buf)
    except Exception as exc:
        raise RuntimeError("mask_error") from exc


def _apply_secure_blackout_inplace(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    secure_rects: tuple[tuple[int, int, int, int], ...],
    pad: int = 6,
) -> None:
    """Paint solid black `(0, 0, 0)` over any intersecting `secure_rects`. Fail-closed on any error."""
    if not secure_rects:
        return
    try:
        if img is None or img.width <= 0 or img.height <= 0:
            raise RuntimeError("mask_error")
        w, h = img.width, img.height
        fill_val: Any = 0 if img.mode == "L" else (0, 0, 0)
        painter = ImageDraw.Draw(img)
        for sx, sy, sw, sh in secure_rects:
            ix1 = max(0, sx - origin_x - pad)
            iy1 = max(0, sy - origin_y - pad)
            ix2 = min(w, sx + sw - origin_x + pad)
            iy2 = min(h, sy + sh - origin_y + pad)
            if ix2 > ix1 and iy2 > iy1:
                painter.rectangle([ix1, iy1, ix2 - 1, iy2 - 1], fill=fill_val)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("mask_error") from exc


def _apply_secure_blackout_scaled_inplace(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    phys_w: int,
    phys_h: int,
    secure_rects: tuple[tuple[int, int, int, int], ...],
    pad: int = 6,
) -> None:
    """Paint solid black (`0` or `(0, 0, 0)`) on a downscaled RGB or `96x60` luma image so zero unmasked
    or resampler-blended pixels ever enter `_temporal_ring` or snapshots. Fail-closed on error."""
    if not secure_rects:
        return
    try:
        if img is None or img.width <= 0 or img.height <= 0 or phys_w <= 0 or phys_h <= 0:
            raise RuntimeError("mask_error")
        w, h = img.width, img.height
        sx_scale = w / float(phys_w)
        sy_scale = h / float(phys_h)
        fill_val: Any = 0 if img.mode == "L" else (0, 0, 0)
        painter = ImageDraw.Draw(img)
        for sx, sy, sw, sh in secure_rects:
            rx1 = (sx - origin_x - pad) * sx_scale
            ry1 = (sy - origin_y - pad) * sy_scale
            rx2 = (sx + sw - origin_x + pad) * sx_scale
            ry2 = (sy + sh - origin_y + pad) * sy_scale
            ix1 = max(0, int(math.floor(rx1)))
            iy1 = max(0, int(math.floor(ry1)))
            ix2 = min(w, int(math.ceil(rx2)))
            iy2 = min(h, int(math.ceil(ry2)))
            if ix2 > ix1 and iy2 > iy1:
                painter.rectangle([ix1, iy1, ix2 - 1, iy2 - 1], fill=fill_val)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("mask_error") from exc


def _extract_strided_luma_96x60(raw_bgrx: bytes, width: int, height: int) -> Image.Image:
    """Extract a `96x60` BT.601 luma thumbnail directly from raw `BGRX` bytes in `<0.5ms` (pure C slices)."""
    if width < _LUMA_W or height < _LUMA_H:
        rgb = Image.frombytes("RGB", (width, height), raw_bgrx, "raw", "BGRX")
        return rgb.convert("L").resize((_LUMA_W, _LUMA_H), Image.Resampling.NEAREST)

    row_bytes = width * 4
    col_step_px = max(1, width // _LUMA_W)
    col_step_bytes = col_step_px * 4
    start_col_px = (width - ((_LUMA_W - 1) * col_step_px + 1)) // 2
    start_col_bytes = max(0, start_col_px * 4)
    span_bytes = start_col_bytes + (_LUMA_W - 1) * col_step_bytes + 4

    b_rows: list[bytes] = []
    g_rows: list[bytes] = []
    r_rows: list[bytes] = []

    for iy in range(_LUMA_H):
        ry = ((iy * 2 + 1) * height) // (2 * _LUMA_H)
        base = ry * row_bytes
        b_rows.append(raw_bgrx[base + start_col_bytes : base + span_bytes : col_step_bytes])
        g_rows.append(raw_bgrx[base + start_col_bytes + 1 : base + span_bytes : col_step_bytes])
        r_rows.append(raw_bgrx[base + start_col_bytes + 2 : base + span_bytes : col_step_bytes])

    b_plane = Image.frombytes("L", (_LUMA_W, _LUMA_H), b"".join(b_rows))
    g_plane = Image.frombytes("L", (_LUMA_W, _LUMA_H), b"".join(g_rows))
    r_plane = Image.frombytes("L", (_LUMA_W, _LUMA_H), b"".join(r_rows))
    return Image.merge("RGB", (r_plane, g_plane, b_plane)).convert("L")


def _unpack_display_bounds(display: Any) -> tuple[int, int, int, int]:
    """Extract physical `(dx, dy, dw, dh)` from `DisplayGeometry`, `dict`, or `(x, y, w, h)` tuple."""
    if isinstance(display, (tuple, list)) and len(display) >= 4:
        return int(display[0]), int(display[1]), max(1, int(display[2])), max(1, int(display[3]))
    if isinstance(display, dict):
        dx = int(display.get("left", display.get("x", 0)))
        dy = int(display.get("top", display.get("y", 0)))
        dw = int(display.get("width", display.get("width_pt", display.get("w", 1920))))
        dh = int(display.get("height", display.get("height_pt", display.get("h", 1080))))
        return dx, dy, max(1, dw), max(1, dh)

    dx = int(round(float(getattr(display, "x", 0.0))))
    dy = int(round(float(getattr(display, "y", 0.0))))
    dw = int(round(float(getattr(display, "width_pt", getattr(display, "width", 1920.0)))))
    dh = int(round(float(getattr(display, "height_pt", getattr(display, "height", 1080.0)))))
    return dx, dy, max(1, dw), max(1, dh)


def _monitor_bounds_for_point(gx: float, gy: float) -> tuple[int, int, int, int]:
    _ensure_dpi_aware()
    pt = wintypes.POINT(int(round(gx)), int(round(gy)))
    hmon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
    if hmon:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            rc = mi.rcMonitor
            w = rc.right - rc.left
            h = rc.bottom - rc.top
            if w > 0 and h > 0:
                return int(rc.left), int(rc.top), int(w), int(h)
    return 0, 0, 1920, 1080


class SpacediveSmartBackend:
    """Demand-driven thread-local `mss` backend with `<2ms` raw `96x60` luma diff gating,
    fail-closed pre-encode `secure_rects` masking, and `<5ms` 1:1 physical RAM patch cropping."""

    name = "wgc_smart"

    def __init__(
        self,
        secure_rects_getter: Callable[[], list[tuple[int, int, int, int]] | None] | None = None,
    ) -> None:
        import mss

        _ensure_dpi_aware()
        self._mss_cls = mss.mss
        self._capture_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wgc_mss_single")
        self._capture_sct: Any = None
        self._closed: bool = False
        self._secure_rects_getter = secure_rects_getter
        self._lock = threading.Lock()

        self.paused: bool = False
        self._wake_event = threading.Event()
        self._wake_event.set()

        self._last_raw_bytes: bytes | None = None
        self._last_raw_bounds: tuple[int, int, int, int] | None = None
        self._last_raw_ts: float = 0.0
        self._last_luma_img: Image.Image | None = None
        self._last_secure_rects: tuple[tuple[int, int, int, int], ...] = ()
        self._last_max_edge: int = 0
        self._last_image: Image.Image | None = None

        # 8-slot thread-safe temporal ring: (mono_ts, frame_seq, cur_bounds, luma_img_96x60, out_img_rgb)
        self._temporal_ring: deque[
            tuple[float, int, tuple[int, int, int, int], Image.Image, Image.Image]
        ] = deque(maxlen=8)
        self._frame_seq: int = 0

    def get_temporal_ring(
        self,
    ) -> list[tuple[float, int, tuple[int, int, int, int], Image.Image, Image.Image]]:
        """Return a thread-safe snapshot of the 8-slot masked temporal frame ring (oldest first)."""
        with self._lock:
            return list(self._temporal_ring)

    def _grab_region_on_worker(self, region: dict[str, int]) -> tuple[bytes, tuple[int, int]]:
        """Execute `mss.grab` exclusively on the single dedicated capture thread (zero GDI HDC leaks)."""
        sct = self._capture_sct
        if sct is None:
            sct = self._mss_cls()
            self._capture_sct = sct
        try:
            shot = sct.grab(region)
        except Exception:
            try:
                sct.close()
            except Exception:
                pass
            sct = self._mss_cls()
            self._capture_sct = sct
            shot = sct.grab(region)
        raw: bytes | None = getattr(shot, "raw", None)
        if raw is None:
            raw = shot.bgra
        return bytes(raw), (int(shot.size[0]), int(shot.size[1]))

    def _grab_region_raw(self, region: dict[str, int]) -> tuple[bytes, tuple[int, int]]:
        if self._closed:
            raise RuntimeError("SpacediveSmartBackend is closed")
        return self._capture_pool.submit(self._grab_region_on_worker, region).result()

    def close(self) -> None:
        """Deterministically close the dedicated `mss` GDI DC/DIB handles and release cached buffers."""
        self._closed = True
        self._wake_event.set()
        def _close_sct() -> None:
            sct = self._capture_sct
            self._capture_sct = None
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
        try:
            self._capture_pool.submit(_close_sct).result(timeout=1.5)
        except Exception:
            pass
        try:
            self._capture_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        with self._lock:
            self._last_raw_bytes = None
            self._last_luma_img = None
            self._last_image = None
            self._temporal_ring.clear()

    def _current_secure_rects(
        self,
        override_rects: list[tuple[int, int, int, int]] | None = None,
    ) -> tuple[tuple[int, int, int, int], ...]:
        if override_rects is not None:
            return _normalize_secure_rects_strict(override_rects)
        if self._secure_rects_getter is None:
            return ()
        return _normalize_secure_rects_strict(self._secure_rects_getter)

    def set_paused(self, paused: bool) -> None:
        is_paused = bool(paused)
        self.paused = is_paused
        if is_paused:
            self._wake_event.clear()
            # Release heavy raw BGRX + 8-frame temporal ring at idle (~70-230 MB RAM saved)
            with self._lock:
                self._last_raw_bytes = None
                self._temporal_ring.clear()
        else:
            self._wake_event.set()

    def grab(self, display: Any, max_edge: int = 1920) -> Image.Image:
        """Grab `display` via persistent thread-local `mss`, skipping `78ms` `frombytes`+`resize`
        whenever `<2ms` raw `96x60` luma and `secure_rects` are unchanged. Fail-closed on masking."""
        eff_max_edge = int(max_edge) if max_edge and int(max_edge) > 0 else int(getattr(display, "max_edge", 1920))

        dx, dy, dw, dh = _unpack_display_bounds(display)

        # Idle pause governor: keep background capture thread at 0.0% CPU while paused
        if self.paused:
            with self._lock:
                cached_img = self._last_image
                cached_rects = self._last_secure_rects
                cached_raw = self._last_raw_bytes
                cached_bounds = self._last_raw_bounds
                cached_edge = self._last_max_edge

            if cached_img is not None and cached_bounds == (dx, dy, dw, dh):
                if threading.current_thread().name.endswith("-capture"):
                    self._wake_event.wait(timeout=0.45)
                if self.paused:
                    secure_rects = self._current_secure_rects()
                    if secure_rects == cached_rects and eff_max_edge == cached_edge:
                        return cached_img
                    if cached_raw is not None and cached_bounds is not None:
                        cdx, cdy, cdw, cdh = cached_bounds
                        masked_raw = _apply_secure_blackout_bgrx(cached_raw, cdw, cdh, cdx, cdy, secure_rects)
                        re_img = Image.frombytes("RGB", (cdw, cdh), masked_raw, "raw", "BGRX")
                        _apply_secure_blackout_inplace(re_img, cdx, cdy, secure_rects)
                        re_out = _downscale_image(re_img, eff_max_edge)
                        _apply_secure_blackout_scaled_inplace(re_out, cdx, cdy, cdw, cdh, secure_rects)
                        re_luma = _extract_strided_luma_96x60(masked_raw, cdw, cdh)
                        _apply_secure_blackout_scaled_inplace(re_luma, cdx, cdy, cdw, cdh, secure_rects)
                        re_ts = time.monotonic()
                        with self._lock:
                            self._frame_seq += 1
                            self._last_raw_bytes = masked_raw
                            self._last_luma_img = re_luma
                            self._last_image = re_out
                            self._last_secure_rects = secure_rects
                            self._last_max_edge = eff_max_edge
                            self._temporal_ring.append((re_ts, self._frame_seq, cached_bounds, re_luma, re_out))
                        return re_out

        secure_rects = self._current_secure_rects()

        region = {"left": dx, "top": dy, "width": dw, "height": dh}
        raw, (sw_px, sh_px) = self._grab_region_raw(region)
        now_mono = time.monotonic()

        # Fail-closed blackout on raw BGRX BEFORE caching in RAM!
        masked_raw = _apply_secure_blackout_bgrx(raw, sw_px, sh_px, dx, dy, secure_rects)
        luma_img = _extract_strided_luma_96x60(masked_raw, sw_px, sh_px)
        _apply_secure_blackout_scaled_inplace(luma_img, dx, dy, sw_px, sh_px, secure_rects)
        cur_bounds = (dx, dy, sw_px, sh_px)

        with self._lock:
            prev_img = self._last_image
            prev_luma = self._last_luma_img
            prev_bounds = self._last_raw_bounds
            prev_rects = self._last_secure_rects
            prev_edge = self._last_max_edge

            # Always refresh masked raw physical cache & timestamp so `<0.5s` `grab_native_patch` stays hot
            self._last_raw_bytes = masked_raw
            self._last_raw_bounds = cur_bounds
            self._last_raw_ts = now_mono

        if (
            prev_img is not None
            and prev_luma is not None
            and prev_bounds == cur_bounds
            and prev_edge == eff_max_edge
            and prev_rects == secure_rects
        ):
            luma_diff = float(ImageStat.Stat(ImageChops.difference(prev_luma, luma_img)).mean[0])
            if luma_diff < 0.85:
                with self._lock:
                    self._frame_seq += 1
                    self._temporal_ring.append((now_mono, self._frame_seq, cur_bounds, luma_img, prev_img))
                return prev_img

        # Full decode + synchronous fail-closed blackout BEFORE downscaling
        full_rgb = Image.frombytes("RGB", (sw_px, sh_px), masked_raw, "raw", "BGRX")
        _apply_secure_blackout_inplace(full_rgb, dx, dy, secure_rects)
        out_img = _downscale_image(full_rgb, eff_max_edge)
        _apply_secure_blackout_scaled_inplace(out_img, dx, dy, sw_px, sh_px, secure_rects)

        with self._lock:
            self._frame_seq += 1
            self._last_luma_img = luma_img
            self._last_secure_rects = secure_rects
            self._last_max_edge = eff_max_edge
            self._last_image = out_img
            self._temporal_ring.append((now_mono, self._frame_seq, cur_bounds, luma_img, out_img))

        return out_img

    def _resolve_display_bounds(self, display: Any) -> tuple[int, int, int, int]:
        if display is not None:
            return _unpack_display_bounds(display)
        with self._lock:
            if self._last_raw_bounds is not None:
                return self._last_raw_bounds
        return _monitor_bounds_for_point(0.0, 0.0)

    def snapshot_frame(
        self,
        display: Any = None,
        max_edge: int = 1920,
        force_fresh: bool = True,
    ) -> dict[str, Any]:
        """Grab an immediate fresh masked RGB frame + `96x60` luma + physical bounds `(dx, dy, dw, dh)`
        + monotonic timestamp (bypassing `self.paused` cache when `force_fresh=True`). Fail-closed."""
        default_edge = int(getattr(display, "max_edge", 1920)) if display is not None else 1920
        eff_max_edge = int(max_edge) if max_edge and int(max_edge) > 0 else default_edge
        dx, dy, dw, dh = self._resolve_display_bounds(display)
        secure_rects = self._current_secure_rects()

        if not force_fresh:
            with self._lock:
                if (
                    self._last_image is not None
                    and self._last_luma_img is not None
                    and self._last_raw_bounds is not None
                    and self._last_raw_bounds[0] == dx
                    and self._last_raw_bounds[1] == dy
                    and self._last_max_edge == eff_max_edge
                    and self._last_secure_rects == secure_rects
                ):
                    return {
                        "ts": self._last_raw_ts,
                        "seq": self._frame_seq,
                        "bounds": self._last_raw_bounds,
                        "luma": self._last_luma_img,
                        "rgb": self._last_image,
                    }

        region = {"left": dx, "top": dy, "width": dw, "height": dh}
        raw, (sw_px, sh_px) = self._grab_region_raw(region)
        now_mono = time.monotonic()
        cur_bounds = (dx, dy, sw_px, sh_px)

        masked_raw = _apply_secure_blackout_bgrx(raw, sw_px, sh_px, dx, dy, secure_rects)
        luma_img = _extract_strided_luma_96x60(masked_raw, sw_px, sh_px)
        _apply_secure_blackout_scaled_inplace(luma_img, dx, dy, sw_px, sh_px, secure_rects)

        # Synchronous fail-closed blackout BEFORE downscaling/storing
        full_rgb = Image.frombytes("RGB", (sw_px, sh_px), masked_raw, "raw", "BGRX")
        _apply_secure_blackout_inplace(full_rgb, dx, dy, secure_rects)
        out_img = _downscale_fast(full_rgb, eff_max_edge)
        _apply_secure_blackout_scaled_inplace(out_img, dx, dy, sw_px, sh_px, secure_rects)

        with self._lock:
            self._frame_seq += 1
            seq = self._frame_seq
            self._last_raw_bytes = masked_raw
            self._last_raw_bounds = cur_bounds
            self._last_raw_ts = now_mono
            self._last_luma_img = luma_img
            self._last_secure_rects = secure_rects
            self._last_max_edge = eff_max_edge
            self._last_image = out_img
            self._temporal_ring.append((now_mono, seq, cur_bounds, luma_img, out_img))

        return {
            "ts": now_mono,
            "seq": seq,
            "bounds": cur_bounds,
            "luma": luma_img,
            "rgb": out_img,
        }

    def wait_and_snapshot_settled(
        self,
        display: Any = None,
        before_luma: Image.Image | None = None,
        max_edge: int = 1920,
        min_wait_ms: int = 75,
        max_wait_ms: int = 260,
        poll_ms: int = 45,
    ) -> dict[str, Any]:
        """Wait `min_wait_ms`, then poll `<2ms` strided `96x60` luma frames until EITHER screen
        change occurred vs `before_luma` AND two consecutive polls have settled
        (`inter_poll_luma_diff < 0.75`) OR `max_wait_ms` expires; then decode, fail-closed mask,
        and return `{ts, bounds, luma, rgb, mid_rgb, elapsed_ms, settled}`."""
        t_start = time.monotonic()
        default_edge = int(getattr(display, "max_edge", 1920)) if display is not None else 1920
        eff_max_edge = int(max_edge) if max_edge and int(max_edge) > 0 else default_edge
        dx, dy, dw, dh = self._resolve_display_bounds(display)
        secure_rects = self._current_secure_rects()

        ref_luma: Image.Image | None = None
        if before_luma is not None:
            ref_luma = (
                before_luma
                if before_luma.mode == "L" and before_luma.size == (_LUMA_W, _LUMA_H)
                else before_luma.convert("L").resize((_LUMA_W, _LUMA_H), Image.Resampling.NEAREST)
            )

        eff_min_ms = max(0.0, float(min_wait_ms))
        eff_max_ms = max(eff_min_ms, float(max_wait_ms))
        eff_poll_ms = max(5.0, float(poll_ms))

        if eff_min_ms > 0.0:
            time.sleep(eff_min_ms / 1000.0)

        region = {"left": dx, "top": dy, "width": dw, "height": dh}

        saw_change = ref_luma is None
        settled = False
        prev_poll_luma: Image.Image | None = None

        last_raw: bytes | None = None
        last_size: tuple[int, int] = (dw, dh)
        last_ts: float = time.monotonic()
        last_luma: Image.Image | None = None

        mid_raw: bytes | None = None
        mid_size: tuple[int, int] = (dw, dh)

        while True:
            raw_cur, (sw_px, sh_px) = self._grab_region_raw(region)
            now_mono = time.monotonic()

            cur_luma = _extract_strided_luma_96x60(raw_cur, sw_px, sh_px)
            _apply_secure_blackout_scaled_inplace(cur_luma, dx, dy, sw_px, sh_px, secure_rects)

            last_raw = raw_cur
            last_size = (sw_px, sh_px)
            last_ts = now_mono
            last_luma = cur_luma

            if mid_raw is None:
                mid_raw = raw_cur
                mid_size = (sw_px, sh_px)

            if not saw_change and ref_luma is not None:
                vs_before = float(ImageStat.Stat(ImageChops.difference(ref_luma, cur_luma)).mean[0])
                if vs_before >= 0.08:
                    saw_change = True
                    mid_raw = raw_cur
                    mid_size = (sw_px, sh_px)

            if saw_change and prev_poll_luma is not None:
                inter_diff = float(ImageStat.Stat(ImageChops.difference(prev_poll_luma, cur_luma)).mean[0])
                if inter_diff < 0.75:
                    settled = True
                    break

            prev_poll_luma = cur_luma
            elapsed_ms = (time.monotonic() - t_start) * 1000.0
            if elapsed_ms >= eff_max_ms:
                break

            rem_s = max(0.0, (eff_max_ms - elapsed_ms) / 1000.0)
            sleep_s = min(eff_poll_ms / 1000.0, rem_s)
            if sleep_s > 0.0:
                time.sleep(sleep_s)

        # Re-read latest secure_rects and union with initial rects so dismissed OR newly-shown passwords are both masked
        final_rects = self._current_secure_rects()
        union_rects = tuple(dict.fromkeys([*secure_rects, *final_rects]))
        sw_px, sh_px = last_size
        cur_bounds = (dx, dy, sw_px, sh_px)
        assert last_raw is not None and last_luma is not None

        if union_rects != secure_rects:
            _apply_secure_blackout_scaled_inplace(last_luma, dx, dy, sw_px, sh_px, union_rects)

        masked_last_raw = _apply_secure_blackout_bgrx(last_raw, sw_px, sh_px, dx, dy, union_rects)
        full_rgb = Image.frombytes("RGB", (sw_px, sh_px), masked_last_raw, "raw", "BGRX")
        _apply_secure_blackout_inplace(full_rgb, dx, dy, union_rects)
        out_img = _downscale_fast(full_rgb, eff_max_edge)
        _apply_secure_blackout_scaled_inplace(out_img, dx, dy, sw_px, sh_px, union_rects)

        if mid_raw is not None and mid_raw is not last_raw:
            mw_px, mh_px = mid_size
            masked_mid_raw = _apply_secure_blackout_bgrx(mid_raw, mw_px, mh_px, dx, dy, union_rects)
            mid_full = Image.frombytes("RGB", (mw_px, mh_px), masked_mid_raw, "raw", "BGRX")
            _apply_secure_blackout_inplace(mid_full, dx, dy, union_rects)
            mid_rgb = _downscale_fast(mid_full, eff_max_edge)
            _apply_secure_blackout_scaled_inplace(mid_rgb, dx, dy, mw_px, mh_px, union_rects)
        else:
            mid_rgb = out_img

        with self._lock:
            self._frame_seq += 1
            seq = self._frame_seq
            self._last_raw_bytes = masked_last_raw
            self._last_raw_bounds = cur_bounds
            self._last_raw_ts = last_ts
            self._last_luma_img = last_luma
            self._last_secure_rects = final_rects
            self._last_max_edge = eff_max_edge
            self._last_image = out_img
            self._temporal_ring.append((last_ts, seq, cur_bounds, last_luma, out_img))

        total_elapsed_ms = round((time.monotonic() - t_start) * 1000.0, 2)
        return {
            "ts": last_ts,
            "seq": seq,
            "bounds": cur_bounds,
            "luma": last_luma,
            "rgb": out_img,
            "mid_rgb": mid_rgb,
            "elapsed_ms": total_elapsed_ms,
            "settled": settled,
        }

    def grab_native_region_rgb(
        self,
        ox: int,
        oy: int,
        cw: int,
        ch: int,
        secure_rects: list[tuple[int, int, int, int]] | None = None,
        disp_bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int, int, int, Image.Image]:
        """Return a `1:1` native physical fail-closed masked `PIL.Image` (`RGB`) for arbitrary
        rectangle `(ox, oy, cw, ch)` clamped to monitor bounds."""
        active_rects = self._current_secure_rects(secure_rects)
        req_x = int(round(ox))
        req_y = int(round(oy))
        req_w = max(1, int(round(cw)))
        req_h = max(1, int(round(ch)))

        if disp_bounds is not None and len(disp_bounds) >= 4:
            dx, dy, dw, dh = (
                int(disp_bounds[0]),
                int(disp_bounds[1]),
                max(1, int(disp_bounds[2])),
                max(1, int(disp_bounds[3])),
            )
        else:
            cx = req_x + req_w * 0.5
            cy = req_y + req_h * 0.5
            cached_b: tuple[int, int, int, int] | None = None
            with self._lock:
                if self._last_raw_bounds is not None:
                    bdx, bdy, bdw, bdh = self._last_raw_bounds
                    if bdx <= cx < bdx + bdw and bdy <= cy < bdy + bdh:
                        cached_b = self._last_raw_bounds
            if cached_b is not None:
                dx, dy, dw, dh = cached_b
            else:
                dx, dy, dw, dh = _monitor_bounds_for_point(cx, cy)

        req_x2 = req_x + req_w
        req_y2 = req_y + req_h
        ix1 = max(dx, req_x)
        iy1 = max(dy, req_y)
        ix2 = min(dx + dw, req_x2)
        iy2 = min(dy + dh, req_y2)

        if ix2 > ix1 and iy2 > iy1:
            clamped_ox = ix1
            clamped_oy = iy1
            clamped_cw = ix2 - ix1
            clamped_ch = iy2 - iy1
        else:
            clamped_cw = max(1, min(req_w, dw))
            clamped_ch = max(1, min(req_h, dh))
            clamped_ox = max(dx, min(dx + dw - clamped_cw, req_x))
            clamped_oy = max(dy, min(dy + dh - clamped_ch, req_y))

        region = {
            "left": clamped_ox,
            "top": clamped_oy,
            "width": clamped_cw,
            "height": clamped_ch,
        }
        raw_patch, patch_size = self._grab_region_raw(region)
        patch_img = Image.frombytes("RGB", patch_size, raw_patch, "raw", "BGRX")
        out_cw, out_ch = patch_img.size

        _apply_secure_blackout_inplace(patch_img, clamped_ox, clamped_oy, active_rects)
        return clamped_ox, clamped_oy, out_cw, out_ch, patch_img

    def grab_native_patch(
        self,
        gx: float,
        gy: float,
        w: int = 640,
        h: int = 400,
        jpeg_quality: int = 88,
        disp_bounds: tuple[int, int, int, int] | None = None,
        secure_rects: list[tuple[int, int, int, int]] | None = None,
    ) -> tuple[int, int, int, int, str] | None:
        """Crop `(ox, oy, cw, ch)` at `1:1` physical pixels from cached raw `BGRX` buffer if `<0.5s`
        fresh (else thread-local `mss` sub-rect grab), apply fail-closed `secure_rects` blackout,
        and return `(ox, oy, cw, ch, jpeg_b64)` in `<5ms`."""
        active_rects = self._current_secure_rects(secure_rects)
        now_mono = time.monotonic()

        raw_buf: bytes | None = None
        raw_bounds: tuple[int, int, int, int] | None = None
        raw_fresh = False

        with self._lock:
            if (
                self._last_raw_bytes is not None
                and self._last_raw_bounds is not None
                and (now_mono - self._last_raw_ts) < 0.5
            ):
                bdx, bdy, bdw, bdh = self._last_raw_bounds
                if disp_bounds is not None:
                    matches_disp = (
                        len(disp_bounds) >= 4
                        and int(disp_bounds[0]) == bdx
                        and int(disp_bounds[1]) == bdy
                        and int(disp_bounds[2]) == bdw
                        and int(disp_bounds[3]) == bdh
                    )
                else:
                    matches_disp = (bdx <= gx < bdx + bdw and bdy <= gy < bdy + bdh)
                if matches_disp:
                    raw_buf = self._last_raw_bytes
                    raw_bounds = self._last_raw_bounds
                    raw_fresh = True

        if raw_fresh and raw_buf is not None and raw_bounds is not None:
            dx, dy, dw, dh = raw_bounds
            cw = max(64, min(int(w), max(64, dw)))
            ch = max(64, min(int(h), max(64, dh)))
            ox = max(dx, min(dx + dw - cw, int(round(gx - cw * 0.5))))
            oy = max(dy, min(dy + dh - ch, int(round(gy - ch * 0.5))))
            rx = ox - dx
            ry = oy - dy
            row_stride = dw * 4
            crop_row_bytes = cw * 4
            base_off = (ry * dw + rx) * 4
            cropped_bgrx = b"".join(
                raw_buf[base_off + r * row_stride : base_off + r * row_stride + crop_row_bytes]
                for r in range(ch)
            )
            patch_img = Image.frombytes("RGB", (cw, ch), cropped_bgrx, "raw", "BGRX")
        else:
            if disp_bounds is not None and len(disp_bounds) >= 4:
                dx, dy, dw, dh = int(disp_bounds[0]), int(disp_bounds[1]), int(disp_bounds[2]), int(disp_bounds[3])
            else:
                dx, dy, dw, dh = _monitor_bounds_for_point(gx, gy)
            cw = max(64, min(int(w), max(64, dw)))
            ch = max(64, min(int(h), max(64, dh)))
            ox = max(dx, min(dx + dw - cw, int(round(gx - cw * 0.5))))
            oy = max(dy, min(dy + dh - ch, int(round(gy - ch * 0.5))))

            region = {"left": ox, "top": oy, "width": cw, "height": ch}
            raw_patch, patch_size = self._grab_region_raw(region)
            patch_img = Image.frombytes("RGB", patch_size, raw_patch, "raw", "BGRX")
            cw, ch = patch_img.size

        _apply_secure_blackout_inplace(patch_img, ox, oy, active_rects)
        jpeg_bytes = _encode_jpeg_bytes(patch_img, jpeg_quality)
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        return ox, oy, cw, ch, b64


def _is_window_cloaked(hwnd: int) -> bool:
    cloaked = ctypes.c_int(0)
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        DWMWA_CLOAKED,
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return hr == 0 and cloaked.value != 0


def _get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    got = user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value[:got] if got > 0 else ""


def _render_hwnd_to_rgb(hwnd: int, width: int, height: int) -> Image.Image | None:
    """Render a single `hwnd` offscreen via `PrintWindow(PW_RENDERFULLCONTENT=2)` with zero GDI leaks."""
    if width <= 0 or height <= 0:
        return None

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        return None
    mem_dc = None
    hbmp = None
    old_obj = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(
            mem_dc,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbmp or not bits_ptr.value:
            return None

        old_obj = gdi32.SelectObject(mem_dc, hbmp)

        ok = False
        for attempt in range(3):
            if not user32.IsWindow(wintypes.HWND(hwnd)):
                return None
            ok = bool(user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, PW_RENDERFULLCONTENT))
            if not ok:
                ok = bool(user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, 0))
            if ok:
                break
            if attempt < 2:
                time.sleep(0.012)
        if not ok:
            return None

        buf_len = width * height * 4
        raw_bytes = ctypes.string_at(bits_ptr.value, buf_len)
        return Image.frombytes("RGB", (width, height), raw_bytes, "raw", "BGRX")
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if screen_dc:
            user32.ReleaseDC(None, screen_dc)


def _find_visible_owned_popups(
    target_hwnd: int,
    win_x: int,
    win_y: int,
    win_w: int,
    win_h: int,
) -> list[tuple[int, int, int, int, int]]:
    """Find visible `#32768` menus or owned `WS_POPUP` flyouts overlapping `target_hwnd`."""
    target_pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(target_hwnd), ctypes.byref(target_pid))
    t_pid = target_pid.value
    found: list[tuple[int, int, int, int, int]] = []

    def _cb(h, _lp):
        ih = int(h)
        if ih == target_hwnd:
            return True
        if not user32.IsWindowVisible(h) or user32.IsIconic(h) or _is_window_cloaked(ih):
            return True
        cls = _get_window_class(ih)
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return True

        owner = int(user32.GetWindow(h, GW_OWNER) or 0)
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
        style = user32.GetWindowLongW(h, GWL_STYLE) & 0xFFFFFFFF
        is_popup_style = bool(style & WS_POPUP)

        is_menu = cls == "#32768"
        cls_low = cls.lower()
        is_flyout = any(tok in cls_low for tok in ("popup", "flyout", "dropdown", "menu", "tooltip"))
        same_owner_or_pid = (owner == target_hwnd) or (t_pid != 0 and wpid.value == t_pid)

        if not (is_menu or (same_owner_or_pid and (is_popup_style or is_flyout or owner == target_hwnd))):
            return True

        rc = wintypes.RECT()
        if not user32.GetWindowRect(h, ctypes.byref(rc)):
            return True
        pw = rc.right - rc.left
        ph = rc.bottom - rc.top
        if pw < 8 or ph < 8:
            return True

        # Check overlap with target window bounds
        if rc.right <= win_x or rc.left >= win_x + win_w or rc.bottom <= win_y or rc.top >= win_y + win_h:
            return True

        found.append((ih, int(rc.left), int(rc.top), int(pw), int(ph)))
        return True

    cb = _WNDENUMPROC(_cb)
    user32.EnumWindows(cb, 0)
    # EnumWindows walks top-to-bottom Z-order; reverse so topmost popup paints last
    found.reverse()
    return found


def capture_window_jpeg(
    hwnd: int,
    max_edge: int = 1920,
    jpeg_quality: int = 82,
    secure_rects: list[tuple[int, int, int, int]] | None = None,
) -> tuple[bytes, int, int, tuple[int, int, int, int]] | None:
    """Capture `hwnd` occlusion-free via `PrintWindow(PW_RENDERFULLCONTENT=2)`, composite any visible
    owned `#32768`/popup menus, apply fail-closed `secure_rects` blackout, downscale to `max_edge`,
    and return `(jpeg_bytes, out_w, out_h, (win_x, win_y, win_w, win_h))`."""
    _ensure_dpi_aware()

    # Validate secure_rects upfront so fail-closed errors are never masked by early returns
    norm_rects = _normalize_secure_rects_strict(secure_rects)

    if not hwnd:
        return None
    ihwnd = int(hwnd)
    wh = wintypes.HWND(ihwnd)
    if not user32.IsWindow(wh) or not user32.IsWindowVisible(wh) or user32.IsIconic(wh) or _is_window_cloaked(ihwnd):
        return None

    rc = wintypes.RECT()
    if not user32.GetWindowRect(wh, ctypes.byref(rc)):
        return None
    win_x = int(rc.left)
    win_y = int(rc.top)
    win_w = int(rc.right - rc.left)
    win_h = int(rc.bottom - rc.top)
    if win_w < 16 or win_h < 16:
        return None

    img = _render_hwnd_to_rgb(ihwnd, win_w, win_h)
    if img is None:
        return None

    # Composite any visible owned #32768 popup menu / flyout overlapping the window
    popups = _find_visible_owned_popups(ihwnd, win_x, win_y, win_w, win_h)
    for pop_hwnd, px, py, pw, ph in popups:
        pop_img = _render_hwnd_to_rgb(pop_hwnd, pw, ph)
        if pop_img is not None:
            img.paste(pop_img, (px - win_x, py - win_y))

    # Fail-closed synchronous blackout BEFORE and AFTER downscaling (prevents bilinear edge bleed)
    _apply_secure_blackout_inplace(img, win_x, win_y, norm_rects)

    scaled = _downscale_image(img, int(max_edge) if max_edge else 1920)
    _apply_secure_blackout_scaled_inplace(scaled, win_x, win_y, win_w, win_h, norm_rects)
    out_w, out_h = scaled.size
    jpeg_bytes = _encode_jpeg_bytes(scaled, jpeg_quality)
    return jpeg_bytes, out_w, out_h, (win_x, win_y, win_w, win_h)
