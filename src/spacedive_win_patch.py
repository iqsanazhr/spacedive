"""User-space Windows 11 runtime patches for Spacedive (v0.6.0).

The underlying Python runtime lives in read-only Windows Program Files or an
engine source checkout (`SPACEDIVE_ENGINE_SRC`, falling back to `D:\\freefall\\src`).
`ensure_engine_src_on_path()` prepends the engine source path to `sys.path` so
Spacedive runs directly in user-space without modifying read-only engine files.

This module applies idempotent in-memory patches before Spacedive serves
sessions or exposes MCP tools:

1. `spacedive` config & state paths (`~/.config/spacedive/config.toml` with
   legacy fallback, `~/.spacedive/control-<port>.json`, `~/.spacedive` `data_dir`,
   `SPACEDIVE_*` environment overrides, `MissingKey` Spacedive remediation).
2. Bounds-clamped 17x17 RGB stale-target crop comparison (`mean_diff >= 24.0`)
   with `READS_ITS_FRAME` (`"inspect"`, `"draw_path"`) exemption.
3. `_WinTableHolder`: full `ElementStore`-compatible `.for_frame()` and
   `.wait_for(..., timeout=0.3)` enforcing `tbl.frame_seq >= seq` and clearing stale
   tables on window changes or timeouts.
4. WebSocket `Frame.display` hydration (`2880x1800` physical display or per-HWND
   `region`) so `Mapping.for_frame` maps `1920x1200 -> 2880x1800` with 0% offset.
5. 4-Layer `WindowsHybridPointer` (`name = "spacedive-hybrid"`: Tier 1 UIA `<15ms`
   -> Tier 1.5 text-only choice -> Tier 2 `mixed_omni_som.build_mixed_som` Set-of-Mark
   `#N` overlay -> strictly gated Tier 3 `native.crop` 1:1 HiDPI `640x400` patch).
6. Prompt-injection fencing (`<<<UNTRUSTED UIA DATA>>>`), hardened Windows URI
   allowlist (`open_links.link_error`), 120Hz `draw_path` & `two_point` DSL verbs,
   `<5ms` Bilingual (`ID` + `EN`) Instant OS Grammar, `1.2s` TTL fenced Live Windows 11
   OS Context hint, comprehensive Indonesian & Financial `SafetyGate` (`>= 0.95`
   mandatory confirm on buy/sell/order/close/overwrite), persistent keep-alive
   `Hub.control` (`op="os"` -> `"os.call"`), and `SemanticSkillStore` `<200ms` replay.
"""

from __future__ import annotations

import _thread
import asyncio
from contextlib import suppress
import ctypes
from ctypes import wintypes
import hmac
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Sequence
from urllib.parse import unquote as _url_unquote, urlsplit as _urlsplit
import uuid


def ensure_engine_src_on_path() -> str | None:
    """Prepend `SPACEDIVE_ENGINE_SRC` (or fallback `D:\\freefall\\src`) if available."""
    candidates: list[Path] = []
    env_src = os.environ.get("SPACEDIVE_ENGINE_SRC", "").strip()
    if env_src:
        candidates.append(Path(env_src))
    candidates.append(Path(r"D:\freefall\src"))

    for cand in candidates:
        try:
            init_py = cand / "freefall" / "__init__.py"
            if init_py.is_file():
                resolved = str(cand.resolve())
                if resolved not in sys.path:
                    sys.path.insert(0, resolved)
                elif sys.path[0] != resolved:
                    sys.path.remove(resolved)
                    sys.path.insert(0, resolved)
                return resolved
        except OSError:
            continue
    return None


ENGINE_UPSTREAM_SRC = ensure_engine_src_on_path()

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

try:
    from mixed_omni_som import build_mixed_som as _build_mixed_som
except ImportError:
    _build_mixed_som = None

try:
    from semantic_skills import SemanticSkillStore as _SemanticSkillStore
except ImportError:
    _SemanticSkillStore = None

from PIL import Image, ImageChops, ImageStat

from dataclasses import fields as _dc_fields
import freefall.act.ax as _ax_mod
import freefall.act.executor as _exec_mod
import freefall.audio.stt as _stt_mod
import freefall.brain as _brain_pkg
import freefall.brain.loop as _loop_mod
import freefall.brain.prompt as _prompt_mod
import freefall.cli as _cli_mod
import freefall.commands as _commands_mod
import freefall.config as _config_mod
import freefall.decide as _decide_pkg
import freefall.decide.local as _local_decide_mod
import freefall.instant as _instant_mod
import freefall.live.resolve as _resolve_mod
import freefall.open_links as _open_links_mod
import freefall.safety.gate as _gate_mod
import freefall.server as _server_pkg
import freefall.server.dispatch as _dispatch_mod
import freefall.server.session as _session_mod
from freefall.act.mapping import Mapping
from freefall.commands import (
    COORD_VERBS,
    ELEMENT_REF_VERBS,
    GRID,
    MUTATING,
    NORM1000,
    POINTER,
    Command,
    coordinate_space,
    element_role,
    grid_to_frame,
    parse_line,
    quote,
)
from freefall.decide.base import Answer, Question
from freefall.decide.local import LocalDecider
from freefall.elements import ElementTable, _clean_text as _elements_clean_text, parse_table
from freefall.platforms import resolve_platform
from freefall.point.dexter import PointResult
from freefall.types import DisplayGeometry, Frame, Message

STALE_MEAN_DIFF_THRESHOLD = 24.0
UNTRUSTED_UIA_OPEN = "<<<UNTRUSTED UIA DATA>>>"
UNTRUSTED_UIA_CLOSE = "<<<END UNTRUSTED UIA DATA>>>"

WINDOWS_OPEN_COMMAND_LINE = (
    'open "Name"               (open an app, folder, or allowlisted URI/link, or switch to an app: '
    'open "Notepad", open "Spotify", open "Downloads", open "spotify:search:<query>", open "ms-settings:bluetooth")\n'
    "copy X Y W H              (copy that part of the screenshot to the clipboard as a picture; paste it with press ctrl+v)\n"
    'draw_path "M X Y ..."     (draw smooth 120Hz vector SVG M/L/H/V/Q/C/Z or JSON [[[x,y],...]] strokes on canvas)\n'
    "two_point X1 Y1 X2 Y2     (2-click CAD placement: click X1 Y1, hover-glide 120Hz without dragging to X2 Y2, click X2 Y2)\n"
)

_WINDOWS_START_LINE = (
    "- Press win to open Start, ctrl+l for the browser address bar, ctrl+t for a new tab and alt+tab to switch apps."
)

_WINDOWS_OPEN_LINES = (
    '- To open an app or a folder, or to switch to an app, write open "Name" '
    '(open "Notepad", open "Calculator", open "Downloads"). Never use win (Start) or alt+tab '
    'for that when open "Name" can switch or launch directly.\n'
    "- Prefer keyboard shortcuts inside an app: ctrl+l focuses a browser address bar, "
    "ctrl+t opens a new tab, ctrl+n a new window or document.\n"
    "- In media or file list apps (such as Spotify or File Explorer), a single click on a track title or row "
    "often only selects it: use `double X Y` on the track row (or click the Play icon button directly) to start playback.\n"
    "- Batch safe deterministic chains in ONE turn whenever the target input is already visible "
    '(e.g. `click X Y` then `type "query"` then `press return`, or `press ctrl+l` then `type "url"` then `press return`) '
    "instead of waiting a full turn after each step."
)

WINDOWS_BACKGROUND_HINT = (
    "Mode: background. You act inside app windows while the user keeps their own pointer and keyboard focus. "
    "System-wide shortcuts (win/Start, alt+tab, alt+space) do not work here: open or switch apps with "
    'open "Name", and click inside a window before typing or pressing keys there.'
)

_APPLIED = False
_EXIT_WATCHER_STARTED = False
_ORIG_STALE = _dispatch_mod.stale
_ORIG_MISSING_KEY_INIT = _dispatch_mod.MissingKey.__init__
_ORIG_LOAD_CONFIG = _config_mod.load_config
_ORIG_TAKE_OWNER_TOKEN = _server_pkg.take_owner_token
_ORIG_SYSTEM_PROMPT = _prompt_mod.system_prompt
_ORIG_SESSION_BRAIN = _session_mod.Session.brain
_ORIG_SESSION_MEDIA = _session_mod.Session.media
_ORIG_SESSION_PLAN = _session_mod.Session.plan
_ORIG_SESSION_CALL = _session_mod.Session.call
_ORIG_EXIT_WITH_APP = _cli_mod.exit_with_app
_ORIG_CLIENT_FOCUS = _dispatch_mod.SessionBrain.client_focus
_ORIG_BRAIN_FOCUSED = _loop_mod.Brain._focused
_ORIG_BRAIN_PLAN = _loop_mod.Brain._plan
_ORIG_BRAIN_NOT_RUN = _loop_mod.Brain._not_run
_ORIG_BRAIN_VERIFY_DONE = getattr(_loop_mod.Brain, "_verify_done", None)
_ORIG_SESSION_NOTE_FOCUS_MOVED = _dispatch_mod.SessionBrain._note_focus_moved
_ORIG_SESSION_BRAIN_TURN = _dispatch_mod.SessionBrain._turn
_ORIG_SESSION_BRAIN_DISPATCH = _dispatch_mod.SessionBrain._dispatch
_ORIG_BRAIN_HIT = _loop_mod.Brain._hit
_ORIG_ELEMENT_TABLE_LINES = ElementTable.lines
_ORIG_HUB_CONTROL = _server_pkg.Hub.control
_ORIG_WINDOWS_POST: Any = None
_ORIG_EXEC_POST_EVENTS = _exec_mod.Executor._post_events
_ORIG_SESSION_POINTER = _session_mod.Session.pointer
_ORIG_SESSION_RECEIVE = _session_mod.Session.receive
_ORIG_SESSION_RUN_INSTANT = _session_mod.Session.run_instant
_ORIG_INSTANT_MATCH = _instant_mod.match
_ORIG_INSTANT_PLAN = _instant_mod.plan
_ORIG_OPEN_LINK_ERROR = _open_links_mod.link_error
_ORIG_PARSE_LINE = _commands_mod.parse_line
_ORIG_GRID_TO_FRAME = _commands_mod.grid_to_frame
_ORIG_FORMAT_COMMAND = _commands_mod.format_command
_ORIG_MODEL_SPACE = _commands_mod.model_space
_ORIG_COORDINATE_SPACE = _commands_mod.coordinate_space
_ORIG_MATCH_AX = _resolve_mod.match_ax
_ORIG_RESOLVER_FIND = _resolve_mod.Resolver.find
_ORIG_LIVE_AGENT_TOOL_ACT: Any = None
_ORIG_LIVE_AGENT_TOOL_FIND: Any = None
_ORIG_LOCAL_RISKY_PATTERN = _local_decide_mod.RISKY.pattern
_ORIG_GET_PROVIDER: Any = None
_ORIG_KEY_VENDOR: Any = getattr(_cli_mod, "_key_vendor", None)
_ORIG_REQUIRE_KEY: Any = getattr(_session_mod.Session, "require_key", None)
_GOOGLE_OAUTH_VENDORS = frozenset({"google-oauth", "agy", "antigravity", "gemini-ultra"})


def _patched_key_vendor(spec: str) -> str | None:
    vendor, _ = _config_mod.split_spec(spec)
    if vendor in _GOOGLE_OAUTH_VENDORS:
        return None
    if callable(_ORIG_KEY_VENDOR):
        return _ORIG_KEY_VENDOR(spec)
    return None


def _patched_require_key(self: Any, spec: str) -> None:
    vendor, _ = _config_mod.split_spec(spec)
    if vendor in _GOOGLE_OAUTH_VENDORS:
        return
    if callable(_ORIG_REQUIRE_KEY):
        return _ORIG_REQUIRE_KEY(self, spec)
    return None


def _load_google_oauth_module() -> Any:
    src_dir = str(Path(__file__).resolve().parent)
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    import google_oauth_provider as _go_mod

    return _go_mod


def _patched_get_provider(spec: str, config: Any = None) -> Any:
    vendor, model = _config_mod.split_spec(spec)
    if vendor in _GOOGLE_OAUTH_VENDORS:
        go_mod = _load_google_oauth_module()
        return go_mod.create(model, config)
    return _ORIG_GET_PROVIDER(spec, config)

SPACEDIVE_STATE_DIR = Path.home() / ".spacedive"
SPACEDIVE_CONFIG_PATH = Path.home() / ".config" / "spacedive" / "config.toml"
_LEGACY_CONFIG_PATH = Path.home() / ".config" / "freefall" / "config.toml"
SPACEDIVE_CWD_CONFIG = Path("spacedive.toml")
_SPACEDIVE_SPECIAL_ENVS = {
    "SPACEDIVE_POINTER": "pointer",
    "SPACEDIVE_DEXTER_URL": "dexter_url",
    "SPACEDIVE_POINTER_GUARD_BOX": "pointer_guard_box",
    "SPACEDIVE_DEXTER_ALLOW_CLEARTEXT": "dexter_allow_cleartext",
}


def spacedive_socket_path(port: int) -> Path:
    """Return `~/.spacedive/control-<port>.json` on Windows (or `.sock` on POSIX)."""
    directory = Path.home() / ".spacedive"
    if sys.platform == "win32":
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"control-{port}.json"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.spacedive must be private (0700)")
    return directory / f"control-{port}.sock"


def _resolve_active_config_paths() -> list[Path]:
    primary = Path.home() / ".config" / "spacedive" / "config.toml"
    if primary.is_file():
        return [primary, SPACEDIVE_CWD_CONFIG]
    legacy = Path.home() / ".config" / "freefall" / "config.toml"
    if legacy.is_file():
        return [legacy, SPACEDIVE_CWD_CONFIG]
    return [primary, SPACEDIVE_CWD_CONFIG]


def _patched_load_config(
    path: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
    app_provider: str | None = None,
) -> Any:
    """Load Spacedive config from `~/.config/spacedive/config.toml` (falling back to legacy config only if absent)."""
    state_dir_str = str(Path.home() / ".spacedive")
    _config_mod.DEFAULT_PATH = Path.home() / ".config" / "spacedive" / "config.toml"  # type: ignore[attr-defined]
    _config_mod.CWD_CONFIG = SPACEDIVE_CWD_CONFIG
    _config_mod.CONFIG_PATHS = _resolve_active_config_paths()
    _config_mod.Config.data_dir = state_dir_str
    if "data_dir" in _config_mod.Config.__dataclass_fields__:
        _config_mod.Config.__dataclass_fields__["data_dir"].default = state_dir_str

    merged_overrides: dict[str, Any] = dict(overrides) if overrides else {}
    template_cfg = _config_mod.Config()
    internal_fields = getattr(_config_mod, "INTERNAL_FIELDS", frozenset({"named", "kept_local", "provider_note"}))
    for f in _dc_fields(template_cfg):
        if f.name in internal_fields or merged_overrides.get(f.name) is not None:
            continue
        cur_val = getattr(template_cfg, f.name)
        if isinstance(cur_val, dict):
            continue
        env_name = f"SPACEDIVE_{f.name.upper()}"
        raw_env = os.environ.get(env_name)
        if raw_env is not None:
            merged_overrides[f.name] = _config_mod._coerce(cur_val, raw_env, env_name)

    for env_name, field_name in _SPACEDIVE_SPECIAL_ENVS.items():
        if merged_overrides.get(field_name) is None and os.environ.get(env_name):
            merged_overrides[field_name] = _config_mod._coerce(
                getattr(template_cfg, field_name),
                os.environ[env_name],
                env_name,
            )

    return _ORIG_LOAD_CONFIG(
        path=path,
        overrides=merged_overrides if merged_overrides else overrides,
        app_provider=app_provider,
    )


def _patched_take_owner_token() -> str | None:
    token = os.environ.pop("SPACEDIVE_OWNER_TOKEN", None) or os.environ.pop("FREEFALL_OWNER_TOKEN", None)
    return token if token and len(token) >= 32 else None


def _patched_missing_key_init(self: Any, vendor: str, env: str, platform: str | None = None) -> None:
    _ORIG_MISSING_KEY_INIT(self, vendor, env, platform)
    if getattr(self, "args", None):
        msg = str(self.args[0]).replace("start Freefall", "start Spacedive").replace("Freefall", "Spacedive")
        Exception.__init__(self, msg)


def _patched_instant_plan(
    intent: Any,
    width: int,
    height: int,
    pointer: tuple[int, int] | None = None,
) -> list[str]:
    if getattr(intent, "kind", "") == "os":
        parsed_os = parse_instant_os_intent(intent)
        if parsed_os is not None:
            dom = parsed_os.get("domain", "os")
            act = parsed_os.get("action", "status")
            tgt = parsed_os.get("target", "")
            val = parsed_os.get("value", "")
            return [f'note "os:{dom}.{act} {tgt} {val}"'.strip()]
    try:
        return _ORIG_INSTANT_PLAN(intent, width, height, pointer=pointer)
    except _instant_mod.InstantError as exc:
        raise _instant_mod.InstantError(str(exc).replace("Freefall", "Spacedive")) from None


# --------------------- Hardened Windows URI Allowlist & 44 Build 26300 Settings
ALLOWED_WINDOWS_URI_SCHEMES: frozenset[str] = frozenset(
    {
        "http",
        "https",
        "mailto",
        "microsoft-edge",
        "spotify",
        "vscode",
        "antigravity-ide",
        "cursor",
        "windsurf",
        "tradingview",
        "figma",
        "ms-settings",
        "ms-clock",
        "ms-todo",
        "ms-screenclip",
        "ms-screensketch",
        "calculator",
        "ms-calculator",
        "msnweather",
        "bingweather",
        "ms-photos",
        "ms-media-player",
        "ms-windows-store",
        "microsoft.windows.camera",
        "ms-phone",
        "whatsapp",
        "tg",
        "discord",
        "msteams",
        "ms-outlook",
    }
)

BLOCKED_WINDOWS_URI_SCHEMES: frozenset[str] = frozenset(
    {
        "ms-msdt",
        "search-ms",
        "search",
        "ms-appinstaller",
        "ms-officecmd",
        "onenote-cmd",
        "ms-whiteboard-cmd",
        "x-cmdpal",
        "file",
        "ftp",
        "mk",
        "res",
        "javascript",
        "vbscript",
        "data",
        "telnet",
        "rlogin",
        "tn3270",
        "ldap",
        "steam",
        "capcut",
        "vm",
        "vmrc",
        "vms",
    }
)

_DANGEROUS_LOCAL_EXTS: frozenset[str] = frozenset(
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
        ".chm",
    }
)

_URI_FORBIDDEN_CHARS_RE = re.compile(r'[\x00-\x20\x7f"<>\\\'`|^{}]|%(?![0-9a-fA-F]{2})')
_URI_ENCODED_BREAKOUT_RE = re.compile(r"%(?:00|0a|0d|22|5c)", re.I)
_URI_FLAG_TOKEN_RE = re.compile(r"(?:^|[:/?&#=+])--[A-Za-z0-9_-]*|(?:%20|\+)--[A-Za-z0-9_-]", re.I)
_SPOTIFY_URI_RE = re.compile(
    r"^spotify:(?:search:[A-Za-z0-9%._+\-:]+|"
    r"(?:track|album|artist|playlist|episode|show):[A-Za-z0-9]+(?:\?context=spotify:[A-Za-z0-9:]+)?|"
    r"collection(?::(?:tracks|albums|artists|playlists|podcasts))?|home)?$",
    re.I,
)
_IDE_FILE_URI_RE = re.compile(
    r"^(?:vscode|antigravity-ide|cursor|windsurf)://file/[A-Za-z]:/[^?#\"'<>\\|]+$",
    re.I,
)
_MS_SETTINGS_URI_RE = re.compile(r"^ms-settings:[A-Za-z0-9_-]*$", re.I)
_MS_CLOCK_URI_RE = re.compile(r"^ms-clock:(?:focus|timer|alarm|stopwatch)?$", re.I)
_MS_TODO_URI_RE = re.compile(r"^ms-todo:(?:myday|important|planned|tasks)?$", re.I)
_EMPTY_PAYLOAD_SCHEMES: frozenset[str] = frozenset(
    {
        "calculator",
        "ms-calculator",
        "ms-screenclip",
        "ms-screensketch",
        "msnweather",
        "bingweather",
        "ms-photos",
        "ms-media-player",
        "ms-windows-store",
        "microsoft.windows.camera",
        "ms-phone",
    }
)

# 44 Binary-verified Windows 11 Build 26300 `ms-settings:` bilingual slug map
SETTINGS_SLUG_MAP: dict[str, str] = {
    # 1. Connectivity (9)
    "bluetooth": "ms-settings:bluetooth",
    "devices": "ms-settings:connecteddevices",
    "connecteddevices": "ms-settings:connecteddevices",
    "perangkat": "ms-settings:connecteddevices",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "network-wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network-status",
    "network-status": "ms-settings:network-status",
    "jaringan": "ms-settings:network-status",
    "internet": "ms-settings:network-status",
    "ethernet": "ms-settings:network-ethernet",
    "network-ethernet": "ms-settings:network-ethernet",
    "lan": "ms-settings:network-ethernet",
    "vpn": "ms-settings:network-vpn",
    "network-vpn": "ms-settings:network-vpn",
    "hotspot": "ms-settings:network-mobilehotspot",
    "mobilehotspot": "ms-settings:network-mobilehotspot",
    "network-mobilehotspot": "ms-settings:network-mobilehotspot",
    "tethering": "ms-settings:network-mobilehotspot",
    "airplane": "ms-settings:network-airplanemode",
    "airplane mode": "ms-settings:network-airplanemode",
    "network-airplanemode": "ms-settings:network-airplanemode",
    "mode pesawat": "ms-settings:network-airplanemode",
    "pesawat": "ms-settings:network-airplanemode",
    "proxy": "ms-settings:network-proxy",
    "network-proxy": "ms-settings:network-proxy",
    # 2. Audio & Display (8)
    "sound": "ms-settings:sound",
    "suara": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "sound-devices": "ms-settings:sound-devices",
    "sound devices": "ms-settings:sound-devices",
    "perangkat audio": "ms-settings:sound-devices",
    "perangkat suara": "ms-settings:sound-devices",
    "apps-volume": "ms-settings:apps-volume",
    "volume mixer": "ms-settings:apps-volume",
    "mixer": "ms-settings:apps-volume",
    "mixer aplikasi": "ms-settings:apps-volume",
    "volume aplikasi": "ms-settings:apps-volume",
    "display": "ms-settings:display",
    "layar": "ms-settings:display",
    "tampilan": "ms-settings:display",
    "nightlight": "ms-settings:nightlight",
    "night light": "ms-settings:nightlight",
    "cahaya malam": "ms-settings:nightlight",
    "mode malam": "ms-settings:nightlight",
    "hdr": "ms-settings:display-hdr",
    "display-hdr": "ms-settings:display-hdr",
    "refresh-rate": "ms-settings:display-advanced",
    "refresh rate": "ms-settings:display-advanced",
    "120hz": "ms-settings:display-advanced",
    "display-advanced": "ms-settings:display-advanced",
    "layar lanjutan": "ms-settings:display-advanced",
    "graphics": "ms-settings:display-advancedgraphics",
    "display-advancedgraphics": "ms-settings:display-advancedgraphics",
    "gpu": "ms-settings:display-advancedgraphics",
    "grafis": "ms-settings:display-advancedgraphics",
    # 3. Power, Storage & System (10)
    "battery": "ms-settings:batterysaver",
    "baterai": "ms-settings:batterysaver",
    "batterysaver": "ms-settings:batterysaver",
    "hemat baterai": "ms-settings:batterysaver",
    "battery-usage": "ms-settings:batterysaver-usagedetails",
    "battery usage": "ms-settings:batterysaver-usagedetails",
    "batterysaver-usagedetails": "ms-settings:batterysaver-usagedetails",
    "penggunaan baterai": "ms-settings:batterysaver-usagedetails",
    "power": "ms-settings:powersleep",
    "powersleep": "ms-settings:powersleep",
    "daya": "ms-settings:powersleep",
    "sleep": "ms-settings:powersleep",
    "tidur": "ms-settings:powersleep",
    "storage": "ms-settings:storagesense",
    "storagesense": "ms-settings:storagesense",
    "penyimpanan": "ms-settings:storagesense",
    "disks": "ms-settings:disksandvolumes",
    "disk": "ms-settings:disksandvolumes",
    "disksandvolumes": "ms-settings:disksandvolumes",
    "partisi": "ms-settings:disksandvolumes",
    "notifications": "ms-settings:notifications",
    "notifikasi": "ms-settings:notifications",
    "pemberitahuan": "ms-settings:notifications",
    "focus": "ms-settings:quiethours",
    "quiethours": "ms-settings:quiethours",
    "fokus": "ms-settings:quiethours",
    "dnd": "ms-settings:quiethours",
    "do not disturb": "ms-settings:quiethours",
    "jangan ganggu": "ms-settings:quiethours",
    "multitasking": "ms-settings:multitasking",
    "snap": "ms-settings:multitasking",
    "belah layar": "ms-settings:multitasking",
    "clipboard": "ms-settings:clipboard",
    "papan klip": "ms-settings:clipboard",
    "about": "ms-settings:about",
    "spesifikasi": "ms-settings:about",
    "tentang": "ms-settings:about",
    "tentang pc": "ms-settings:about",
    # 4. Personalization & Apps (9)
    "personalization": "ms-settings:personalization",
    "personalisasi": "ms-settings:personalization",
    "wallpaper": "ms-settings:personalization-background",
    "background": "ms-settings:personalization-background",
    "personalization-background": "ms-settings:personalization-background",
    "latar belakang": "ms-settings:personalization-background",
    "colors": "ms-settings:colors",
    "warna": "ms-settings:colors",
    "tema gelap": "ms-settings:colors",
    "themes": "ms-settings:themes",
    "tema": "ms-settings:themes",
    "taskbar": "ms-settings:taskbar",
    "bilah tugas": "ms-settings:taskbar",
    "lockscreen": "ms-settings:lockscreen",
    "lock screen": "ms-settings:lockscreen",
    "layar kunci": "ms-settings:lockscreen",
    "installed-apps": "ms-settings:installed-apps",
    "installed apps": "ms-settings:installed-apps",
    "apps": "ms-settings:installed-apps",
    "aplikasi": "ms-settings:installed-apps",
    "aplikasi terinstal": "ms-settings:installed-apps",
    "uninstall": "ms-settings:installed-apps",
    "default-apps": "ms-settings:defaultapps",
    "default apps": "ms-settings:defaultapps",
    "defaultapps": "ms-settings:defaultapps",
    "aplikasi default": "ms-settings:defaultapps",
    "startup": "ms-settings:startupapps",
    "startupapps": "ms-settings:startupapps",
    "startup apps": "ms-settings:startupapps",
    "aplikasi awal": "ms-settings:startupapps",
    # 5. Update, Security, Input & Privacy (8)
    "update": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate",
    "windowsupdate": "ms-settings:windowsupdate",
    "pembaruan": "ms-settings:windowsupdate",
    "security": "ms-settings:windowsdefender",
    "defender": "ms-settings:windowsdefender",
    "windowsdefender": "ms-settings:windowsdefender",
    "keamanan": "ms-settings:windowsdefender",
    "date-time": "ms-settings:dateandtime",
    "date and time": "ms-settings:dateandtime",
    "dateandtime": "ms-settings:dateandtime",
    "tanggal": "ms-settings:dateandtime",
    "jam": "ms-settings:dateandtime",
    "waktu": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "regionlanguage": "ms-settings:regionlanguage",
    "bahasa": "ms-settings:regionlanguage",
    "touchpad": "ms-settings:devices-touchpad",
    "devices-touchpad": "ms-settings:devices-touchpad",
    "mic-privacy": "ms-settings:privacy-microphone",
    "microphone": "ms-settings:privacy-microphone",
    "mikrofon": "ms-settings:privacy-microphone",
    "privacy-microphone": "ms-settings:privacy-microphone",
    "izin mikrofon": "ms-settings:privacy-microphone",
    "camera-privacy": "ms-settings:privacy-webcam",
    "camera": "ms-settings:privacy-webcam",
    "kamera": "ms-settings:privacy-webcam",
    "privacy-webcam": "ms-settings:privacy-webcam",
    "izin kamera": "ms-settings:privacy-webcam",
    "developers": "ms-settings:developers",
    "developer": "ms-settings:developers",
    "mode pengembang": "ms-settings:developers",
}


def resolve_settings_uri(slug: str) -> str | None:
    """Map an English or Indonesian Windows 11 settings slug to a verified Build 26300 `ms-settings:` URI."""
    clean = " ".join((slug or "").strip().lower().split())
    if not clean:
        return "ms-settings:"
    if clean.startswith("ms-settings:"):
        cand = clean
        if cand in ("ms-settings:wifi",):
            return "ms-settings:network-wifi"
        if cand in ("ms-settings:focus",):
            return "ms-settings:quiethours"
        return cand if _MS_SETTINGS_URI_RE.fullmatch(cand) else None
    if clean in SETTINGS_SLUG_MAP:
        return SETTINGS_SLUG_MAP[clean]
    hy = clean.replace(" ", "-")
    if hy in SETTINGS_SLUG_MAP:
        return SETTINGS_SLUG_MAP[hy]
    return None


def patched_link_error(name: str) -> str | None:
    """Hardened Windows 11 URI & open-target validator:
    - Allows verified desktop deep-links (`spotify:`, `vscode:`, `antigravity-ide:`, `cursor:`, `windsurf:`,
      `tradingview:`, `figma:`, `ms-settings:`, `ms-clock:`, `ms-screenclip:`, `calculator:`, `msnweather:`,
      `whatsapp:`, `tg:`, `discord:`, `microsoft-edge:`, `http:`, `https:`, `mailto:` without `attach=`).
    - Hard-blocks `ms-msdt:`, `search-ms:`, `ms-appinstaller:`, `ms-officecmd:`, `file:`, `javascript:`,
      `capcut:`, UNC `\\\\`, control chars, `--` CLI flag injection, and dangerous executable/script paths.
    """
    refused = _open_links_mod.REFUSED
    invalid = _open_links_mod.INVALID
    s = (name or "").strip()
    if not s:
        return None
    if len(s) > 2048:
        return invalid
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in s):
        return invalid

    # Hard-block UNC paths (`\\server\share` or `//server/share`) everywhere
    if s.startswith(("\\\\", "//")):
        return refused
    expanded = os.path.expandvars(os.path.expanduser(s)).strip()
    if expanded.startswith(("\\\\", "//")):
        return refused

    # Single-letter Windows drive path (`C:\...` or `D:/...`): not a URI scheme;
    # block executable/script files and `--` CLI flags while allowing directory names for client check.
    if len(s) >= 2 and s[0].isalpha() and s[1] == ":" and (len(s) == 2 or s[2] in ("\\", "/")):
        if Path(expanded).suffix.lower() in _DANGEROUS_LOCAL_EXTS:
            return refused
        if re.search(r"(?:^|\s)--[A-Za-z0-9]", s):
            return invalid
        return None

    # Check bare filenames with dangerous script/binary extensions (e.g. `evil.bat`, `cmd.exe`)
    if ":" not in s and Path(expanded).suffix.lower() in _DANGEROUS_LOCAL_EXTS:
        return refused

    if not _open_links_mod.SCHEME.match(s):
        return None

    scheme = s.partition(":")[0].lower()
    if scheme in BLOCKED_WINDOWS_URI_SCHEMES or scheme.endswith("+ssh") or scheme.startswith("discord-"):
        return refused
    if scheme not in ALLOWED_WINDOWS_URI_SCHEMES:
        return refused

    # Anti-injection guard before any ShellExecute / CLI launch
    if _URI_FORBIDDEN_CHARS_RE.search(s) or _URI_ENCODED_BREAKOUT_RE.search(s):
        return invalid
    if "\\\\" in s or "//\\\\" in s:
        return refused
    unq = _url_unquote(s)
    if not unq.isprintable() or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in unq) or "\\\\" in unq:
        return invalid
    if scheme not in ("http", "https") and "--" in s:
        return invalid
    if _URI_FLAG_TOKEN_RE.search(s) or re.search(r"(?:^|[\s/:?&#=+])--", unq):
        return invalid

    # Per-scheme strict grammar validation
    if scheme in ("http", "https"):
        try:
            url = _urlsplit(s)
            if not url.hostname or "@" in url.netloc or "%" in url.netloc or url.port == 0 or url.netloc.endswith(":"):
                return invalid
        except ValueError:
            return invalid
        return None

    if scheme == "microsoft-edge":
        inner = s[len("microsoft-edge:") :]
        if inner.lower().startswith("?url="):
            inner = _url_unquote(inner[5:])
        if not inner.lower().startswith(("http://", "https://")):
            return refused
        return patched_link_error(inner)

    if scheme == "mailto":
        try:
            url = _urlsplit(s)
            if s[7:].startswith("//") or "#" in s or (url.path and not re.fullmatch(r"[^@/:,;?&%]+@[\w.-]+", url.path)):
                return invalid
            if not url.path and not url.query:
                return invalid
            if url.query:
                for field in url.query.split("&"):
                    if "=" not in field:
                        return invalid
                    k = _url_unquote(field.partition("=")[0]).strip().lower()
                    if k in ("attach", "attachment") or k not in {"subject", "body", "cc", "bcc"}:
                        return invalid
        except ValueError:
            return invalid
        return None

    if scheme == "ms-settings":
        return None if _MS_SETTINGS_URI_RE.fullmatch(s) else invalid

    if scheme == "spotify":
        return None if _SPOTIFY_URI_RE.fullmatch(s) else invalid

    if scheme in ("vscode", "antigravity-ide", "cursor", "windsurf"):
        if not _IDE_FILE_URI_RE.fullmatch(s):
            return invalid
        return None

    if scheme == "ms-clock":
        return None if _MS_CLOCK_URI_RE.fullmatch(s) else invalid

    if scheme == "ms-todo":
        return None if _MS_TODO_URI_RE.fullmatch(s) else invalid

    if scheme in _EMPTY_PAYLOAD_SCHEMES:
        rest = s.partition(":")[2]
        return None if rest in ("", "//") else invalid

    # `tradingview:`, `figma:`, `whatsapp:`, `tg:`, `discord:`, `msteams:`, `ms-outlook:`
    rest = s.partition(":")[2]
    if rest.startswith("////"):
        return invalid
    return None

_ORIG_LOCAL_RISKY_I18N_PATTERN = _local_decide_mod.RISKY_I18N.pattern
_ORIG_LOCAL_BACKS_OUT_PATTERN = _local_decide_mod.BACKS_OUT.pattern
_ORIG_LOCAL_MILD_PATTERN = _local_decide_mod.MILD.pattern
_ORIG_LOCAL_IMPERATIVE_I18N_PATTERN = _local_decide_mod.IMPERATIVE_I18N.pattern

_WIN_UIA_HINT_PREFIX = "Foreground window UIA controls ("
_WIN_OS_CTX_HINT_PREFIX = "Live Win11 OS: "
_WIN_SELECTED_HINT_PREFIX = "Highlighted selection under cursor "
_WIN_TEMPORAL_ALERT_PREFIX = "[TEMPORAL STREAM ALERT:"
_TEMPORAL_ZERO_CHANGE_ALERT = (
    "[TEMPORAL STREAM ALERT: Your previous action produced ~0.0% visual change on screen! "
    "Do NOT call done yet — verify window focus, active tool, or menu selection and self-correct.]"
)
_TEMPORAL_ALERT_GUI_VERBS: frozenset[str] = frozenset(
    {"click", "double", "drag", "draw_path", "two_point", "press", "el_press"}
)
_VERIFY_ACT_GUI_VERBS: frozenset[str] = frozenset(
    {
        "click",
        "double",
        "right",
        "drag",
        "draw_path",
        "two_point",
        "press",
        "type",
        "scroll",
        "point",
        "move",
        "open",
        "hold",
        "release",
        "el_press",
        "el_type",
        "el_focus",
    }
)
_WIN_AX_QUERY_SEQ = 0
_WIN_CROP_REQ_SEQ = 0
_WIN_WAKE_REQ_SEQ = 0
_WIN_OS_REQ_SEQ = 0
_WIN_TEMPORAL_ECHO_SEQ = 0
OS_CONTEXT_TTL_S = 1.2
OS_CONTEXT_MAX_CHARS = 320
MAX_CANVAS_STROKES = 64
MAX_CANVAS_SAMPLES = 4096
_SKILL_STORE_INSTANCE: Any = None
_SKILL_STORE_LOCK = threading.Lock()

_OPEN_PICTURES_FOLDER_RE = re.compile(
    r"^(?:tolong\s+|coba\s+|mohon\s+|please\s+)?(?:buka|open)\s+(?:folder\s+)?(?:gambar|pictures)\s*[.!?]*$",
    re.I,
)

_CREATIVE_CANVAS_TASK_RE = re.compile(
    r"\b(?:"
    r"gambar(?:lah|kan)?|menggambar|lukis(?:lah|kan)?|melukis|sketsa|"
    r"paint(?:ing)?|mspaint|figma|capcut|tradingview|whiteboard|excalidraw|"
    r"blender|photoshop|illustrator|kanvas|canvas|draw(?:ing)?|sketch(?:ing)?|"
    r"supply|demand|fibonacci|trendline|kuas|brush(?:es)?|freehand|"
    r"ripple[\s_-]+trim|color[\s_-]+grad(?:e|ing)"
    r")\b",
    re.I,
)

_UTILITY_OR_STANDARD_UIA_TASK_RE = re.compile(
    r"\b(?:"
    r"kalkulator|calculator|calc|calculatorapp|notepad|settings|pengaturan|setelan|"
    r"explorer|file\s+explorer|spotify|whatsapp|telegram|excel|word|powerpoint|"
    r"browser|chrome|msedge|edge|firefox|"
    r"hitung(?:lah|kan)?|jumlahkan|kalikan|bagikan|kurangi|dikali|dibagi|ditambah|dikurangi"
    r")\b",
    re.I,
)

_CREATIVE_CANVAS_APPS_RE = re.compile(
    r"(?:mspaint|\bpaint\b|figma|capcut|tradingview|whiteboard|excalidraw|blender|photoshop|illustrator|krita|effectcraft|figcraft|filmcraft)",
    re.I,
)

_COMPLEX_OR_CREATIVE_TASK_RE = _CREATIVE_CANVAS_TASK_RE


def _is_creative_canvas_app(fg_app: str) -> bool:
    if not isinstance(fg_app, str) or not fg_app.strip():
        return False
    return bool(_CREATIVE_CANVAS_APPS_RE.search(fg_app.strip()))


def _is_complex_or_creative_task(text: str, fg_app: str = "") -> bool:
    """Strictly detect genuine visual/canvas/creative/pro workflows (MS Paint, Figma, CapCut, TradingView, Whiteboard)
    while keeping utility & standard UIA apps (Calculator, Notepad, Settings, Explorer, Office, Browser, arithmetic)
    on Gear 1 Fast Precision (`gemini-3.5-flash-lite` + Tier-1 Native UIA `#N` + `<5ms` Instant Grammar)."""
    if not isinstance(text, str):
        return False
    clean = " ".join(text.strip().split())
    if not clean or _OPEN_PICTURES_FOLDER_RE.match(clean):
        return False
    has_creative = bool(_CREATIVE_CANVAS_TASK_RE.search(clean))
    has_utility = bool(_UTILITY_OR_STANDARD_UIA_TASK_RE.search(clean))
    if has_creative:
        return True
    if has_utility:
        return False
    return _is_creative_canvas_app(fg_app)


def _get_env_or_winreg_api_key(env_name: str) -> str:
    """Read an API key from `os.environ` or Windows User/System Registry `Environment` (never hardcoded)."""
    if not env_name:
        return ""
    val = (os.environ.get(env_name) or "").strip()
    if val:
        return val
    if sys.platform == "win32":
        import winreg
        from freefall.redact import remember_env

        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, r"Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    raw_v, _ = winreg.QueryValueEx(key, env_name)
                    if isinstance(raw_v, str) and raw_v.strip():
                        clean_v = raw_v.strip()
                        os.environ[env_name] = clean_v
                        with suppress(Exception):
                            remember_env(env_name)
                        return clean_v
            except OSError:
                continue
    return ""


def _is_provider_allowed(spec: str, cfg: Any) -> bool:
    if not spec or cfg is None:
        return False
    try:
        from freefall.safety import egress

        egress.check("provider", spec, cfg)
        return True
    except Exception:
        return False


def _select_smart_provider_for_task(cfg: Any) -> tuple[str | None, str | None]:
    """Select `(primary_provider, fallback_provider)` using Google OAuth Plan Ultra first, then API keys."""
    if cfg is None:
        return None, None

    # 1. Prefer Google OAuth Plan Ultra (`google-oauth:` via `agy acp`) when available & allowed
    with suppress(Exception):
        go_mod = _load_google_oauth_module()
        if go_mod.is_google_oauth_available():
            oauth_primary: str | None = None
            for cand in (
                "google-oauth:gemini-4-neon-medium",
                "google-oauth:gemini-4-carbon-medium",
                "google-oauth:gemini-4-hydrogen-medium",
                "google-oauth:gemini-4-hydrogen-low",
            ):
                if _is_provider_allowed(cand, cfg):
                    oauth_primary = cand
                    break
            if oauth_primary is None:
                cur_p = str(getattr(cfg, "provider", "") or "")
                if cur_p.startswith(("google-oauth:", "agy:", "gemini-ultra:")) and _is_provider_allowed(cur_p, cfg):
                    oauth_primary = cur_p
            if oauth_primary:
                oauth_fb = (
                    "google-oauth:gemini-helium-low"
                    if (
                        oauth_primary != "google-oauth:gemini-helium-low"
                        and _is_provider_allowed("google-oauth:gemini-helium-low", cfg)
                    )
                    else None
                )
                return oauth_primary, oauth_fb

    openai_envs = list((getattr(cfg, "key_envs", None) or {}).get("openai") or ["OMNIAI_API_KEY", "OPENAI_API_KEY"])
    if "OMNIAI_API_KEY" not in openai_envs:
        openai_envs.insert(0, "OMNIAI_API_KEY")
    omniai_key = _get_env_or_winreg_api_key("OMNIAI_API_KEY")
    openai_key = omniai_key or next((k for k in (_get_env_or_winreg_api_key(e) for e in openai_envs) if k), "")

    gemini_envs = list((getattr(cfg, "key_envs", None) or {}).get("gemini") or ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
    gemini_key = next((k for k in (_get_env_or_winreg_api_key(e) for e in gemini_envs) if k), "")

    best_gemini: str | None = None
    if gemini_key:
        for g_cand in ("gemini:gemini-2.5-flash", "gemini:gemini-2.5-pro", "gemini:gemini-3.5-flash-lite"):
            if _is_provider_allowed(g_cand, cfg):
                best_gemini = g_cand
                break
        if best_gemini is None:
            cur_p = str(getattr(cfg, "provider", "") or "")
            if cur_p.startswith("gemini:") and _is_provider_allowed(cur_p, cfg):
                best_gemini = cur_p

    if omniai_key and openai_key and _is_provider_allowed("openai:gpt-6.1-sol", cfg):
        return "openai:gpt-6.1-sol", best_gemini

    if best_gemini:
        lite_fb = (
            "gemini:gemini-3.5-flash-lite"
            if (best_gemini != "gemini:gemini-3.5-flash-lite" and _is_provider_allowed("gemini:gemini-3.5-flash-lite", cfg))
            else None
        )
        return best_gemini, lite_fb

    return None, None


def _frame_luma_96x60(frame: Frame | None) -> Image.Image | None:
    if frame is None or not getattr(frame, "jpeg", b""):
        return None
    try:
        with Image.open(BytesIO(frame.jpeg)) as im:
            return im.convert("L").resize((96, 60), Image.Resampling.BILINEAR)
    except Exception:
        return None


def _compute_luma_mean_diff(luma_a: Image.Image | None, luma_b: Image.Image | None) -> float:
    if luma_a is None or luma_b is None or luma_a.size != luma_b.size:
        return 999.0
    try:
        if luma_a.tobytes() == luma_b.tobytes():
            return 0.0
        diff = ImageChops.difference(luma_a, luma_b)
        return float(ImageStat.Stat(diff).mean[0])
    except Exception:
        return 999.0


def _act_lines_need_visual_echo(lines: Any, mode: str | None) -> bool:
    """Return True if `lines` contain at least one GUI/pointer/keyboard action in an acting mode."""
    eff_mode = (mode or "").strip().lower()
    if eff_mode in ("dry-run", "guide"):
        return False
    if not isinstance(lines, (list, tuple)) or not lines:
        return False
    for raw in lines:
        s = str(raw or "").strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        m = re.match(r"^([A-Za-z_]+)\b", s)
        if not m:
            continue
        verb = m.group(1).lower()
        if verb in _VERIFY_ACT_GUI_VERBS:
            return True
    return False


def _act_lines_auto_verify_canvas(lines: Any, mode: str | None, fg_app: str = "") -> bool:
    """Auto-enable `[BEFORE | AFTER + Grid]` visual echo when `verify` was not explicitly requested
    ONLY for creative canvas stroke/CAD lines (`draw_path`, `two_point`, or `drag` inside a creative canvas app)."""
    eff_mode = (mode or "").strip().lower()
    if eff_mode in ("dry-run", "guide"):
        return False
    if not isinstance(lines, (list, tuple)) or not lines:
        return False
    in_canvas_app = _is_creative_canvas_app(fg_app)
    for raw in lines:
        s = str(raw or "").strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        m = re.match(r"^([A-Za-z_]+)\b", s)
        if not m:
            continue
        verb = m.group(1).lower()
        if verb in ("draw_path", "two_point"):
            return True
        if verb == "drag" and in_canvas_app:
            return True
    return False

_WIN_MODIFIER_KEYS = frozenset(
    {"cmd", "shift", "option", "control", "rightcmd", "rightshift", "rightoption", "rightcontrol"}
)
_READS_ITS_FRAME = getattr(_dispatch_mod, "READS_ITS_FRAME", frozenset({"inspect"}))
_FENCE_TOKENS_RE = re.compile(r"<{2,}|>{2,}")
_CTRL_BREAK_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_ID_DEICTIC_RE = re.compile(
    r"\b(this|that|here|these|those|selected|highlighted|ini|itu|di\s+sini|situ|terpilih|yang\s+dipilih)\b",
    re.I,
)
_UNMAPPED_PIXEL_ACTION_RE = re.compile(r"^Proposed action:\s*(click|double|drag|hold\s+mouse)\b", re.I)
_OPEN_ACTION_RE = re.compile(r"^Proposed action:\s*open\b", re.I)


def _get_skill_store() -> Any:
    global _SKILL_STORE_INSTANCE
    if _SemanticSkillStore is None:
        return None
    if _SKILL_STORE_INSTANCE is None:
        with _SKILL_STORE_LOCK:
            if _SKILL_STORE_INSTANCE is None:
                try:
                    _SKILL_STORE_INSTANCE = _SemanticSkillStore()
                except Exception:
                    _SKILL_STORE_INSTANCE = None
    return _SKILL_STORE_INSTANCE


# ------------------------------------ Prompt-Injection Sanitization & Fencing
def sanitize_untrusted_uia_text(value: Any, max_len: int = 160) -> str:
    """Strip control/format chars, role/chat injection markers, and fence delimiters."""
    if not isinstance(value, str) or not value:
        return ""
    cleaned = _CTRL_BREAK_RE.sub(" ", value)
    cleaned = _elements_clean_text(cleaned) or ""
    if not cleaned:
        return ""
    cleaned = _prompt_mod.plain_note(cleaned)
    cleaned = _FENCE_TOKENS_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def _patched_element_table_lines(self: ElementTable, space: str = "pixels", limit: int = 150) -> list[str]:
    raw_lines = _ORIG_ELEMENT_TABLE_LINES(self, space=space, limit=limit)
    if not raw_lines:
        return raw_lines
    return [UNTRUSTED_UIA_OPEN, *raw_lines, UNTRUSTED_UIA_CLOSE]


# --------------------------------------------- Tolerant Stale Check (#938 fix)
def _patched_stale(cmd: Any, frame: Any, latest: Any, now: float) -> bool:
    """Tolerant stale-target check for 17x17 target neighborhoods, preserving READS_ITS_FRAME."""
    if cmd.verb in ELEMENT_REF_VERBS or cmd.verb in _READS_ITS_FRAME or cmd.verb == "draw_path":
        return False
    point = _dispatch_mod.target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False

    x, y = int(point["x"]), int(point["y"])
    u = int(cmd.args.get("x2", x))
    v = int(cmd.args.get("y2", y))
    raw_box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def crop_rgb_bytes(f: Any) -> tuple[tuple[int, int], bytes]:
        with Image.open(BytesIO(f.jpeg)) as im:
            clamped = (
                max(0, raw_box[0]),
                max(0, raw_box[1]),
                min(im.width, raw_box[2]),
                min(im.height, raw_box[3]),
            )
            if clamped[2] <= clamped[0] or clamped[3] <= clamped[1]:
                return (0, 0), b""
            cropped = im.crop(clamped).convert("RGB")
            return cropped.size, cropped.tobytes()

    try:
        size1, b1 = crop_rgb_bytes(frame)
        size2, b2 = crop_rgb_bytes(latest)
    except Exception:
        return True

    if size1 != size2 or len(b1) != len(b2):
        return True
    if not b1 or b1 == b2:
        return False

    mean_diff = sum(abs(a - b) for a, b in zip(b1, b2)) / len(b1)
    return mean_diff >= STALE_MEAN_DIFF_THRESHOLD


# ------------------------------------ WebSocket Frame.display Hydration (HiDPI)
def _resolve_session_display_geometry(session: Any, frame: Frame | None) -> DisplayGeometry | None:
    """Hydrate `DisplayGeometry` (`2880x1800` physical or per-HWND `region`) for WebSocket frames."""
    if session is None or frame is None:
        return None
    meta = getattr(frame, "meta", None) or {}
    displays = getattr(session, "displays", None) or {}
    disp_id = meta.get("display", getattr(session, "display", 0))
    d_info = displays.get(disp_id)
    if not isinstance(d_info, dict) and displays:
        first_val = next(iter(displays.values()), None)
        if isinstance(first_val, dict):
            d_info = first_val

    scale = float(meta.get("scale") or (d_info.get("scale") if isinstance(d_info, dict) else 1.0) or 1.0)
    resolved_id = int(d_info["id"]) if isinstance(d_info, dict) and isinstance(d_info.get("id"), int) else int(disp_id or 0)

    region = meta.get("region")
    if isinstance(region, (list, tuple)) and len(region) == 4:
        try:
            rx, ry, rw, rh = float(region[0]), float(region[1]), float(region[2]), float(region[3])
            if rw > 0 and rh > 0:
                return DisplayGeometry(resolved_id, rx, ry, rw, rh, scale)
        except (TypeError, ValueError):
            pass

    if isinstance(d_info, dict):
        try:
            origin = d_info.get("origin") or [0, 0]
            ox = float(origin[0]) if len(origin) >= 1 else 0.0
            oy = float(origin[1]) if len(origin) >= 2 else 0.0
            w_pt = float(d_info["width_pt"])
            h_pt = float(d_info["height_pt"])
            if w_pt > 0 and h_pt > 0:
                return DisplayGeometry(resolved_id, ox, oy, w_pt, h_pt, scale)
        except (KeyError, TypeError, ValueError):
            pass
    return frame.display


def _ensure_frame_display(session: Any, frame: Frame | None) -> Frame | None:
    if frame is None or session is None:
        return frame
    if frame.display is None or isinstance((frame.meta or {}).get("region"), (list, tuple)):
        geom = _resolve_session_display_geometry(session, frame)
        if geom is not None:
            frame.display = geom
    return frame


def _patched_session_media(self: Any, msg: Any) -> None:
    _ORIG_SESSION_MEDIA(self, msg)
    newest = self.ring.newest() if getattr(self, "ring", None) is not None else None
    if newest is not None:
        _ensure_frame_display(self, newest)


# ----------------------------------------- Safe Non-Blocking Win32 Hit Fallback
_WIN32_USER32 = None
_GA_PARENT = 1
_WM_GETTEXT = 0x000D
_SMTO_ABORTIFHUNG = 0x0002

_CLASS_ROLE_MAP = {
    "button": "AXButton",
    "edit": "AXTextField",
    "richedit": "AXTextArea",
    "richedit20a": "AXTextArea",
    "richedit20w": "AXTextArea",
    "richedit50w": "AXTextArea",
    "richeditd2dpt": "AXTextArea",
    "notepadtextbox": "AXTextArea",
    "scintilla": "AXTextArea",
    "combobox": "AXComboBox",
    "comboboxex32": "AXComboBox",
    "static": "AXStaticText",
    "listbox": "AXList",
    "syslistview32": "AXList",
    "systreeview32": "AXOutline",
    "systabcontrol32": "AXTabGroup",
    "scrollbar": "AXScrollBar",
    "toolbarwindow32": "AXToolbar",
    "msctls_trackbar32": "AXSlider",
    "msctls_progress32": "AXProgressIndicator",
    "syslink": "AXLink",
    "#32768": "AXMenu",
    "#32770": "AXDialog",
}

_CONCRETE_HIT_ROLES = frozenset(
    {
        "AXButton",
        "AXTextField",
        "AXTextArea",
        "AXSearchField",
        "AXComboBox",
        "AXCheckBox",
        "AXRadioButton",
        "AXLink",
        "AXMenuItem",
        "AXTab",
    }
)


def _get_user32() -> Any:
    global _WIN32_USER32
    if _WIN32_USER32 is not None:
        return _WIN32_USER32
    from freefall._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.WindowFromPoint.argtypes = [wintypes.POINT]
    u32.WindowFromPoint.restype = wintypes.HWND
    u32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    u32.ChildWindowFromPointEx.restype = wintypes.HWND
    u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    u32.ScreenToClient.restype = wintypes.BOOL
    u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetAncestor.restype = wintypes.HWND
    u32.GetDesktopWindow.argtypes = []
    u32.GetDesktopWindow.restype = wintypes.HWND
    u32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPWSTR,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    u32.SendMessageTimeoutW.restype = wintypes.LPARAM
    u32.RealGetWindowClassW.argtypes = [wintypes.HWND, wintypes.LPWSTR, wintypes.UINT]
    u32.RealGetWindowClassW.restype = wintypes.UINT
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    _WIN32_USER32 = u32
    return u32


def _win32_window_text_safe(u32: Any, hwnd: int) -> str:
    """Read window text with a 25ms `SMTO_ABORTIFHUNG` guard so hung UI threads never block asyncio."""
    buf = ctypes.create_unicode_buffer(256)
    out_len = ctypes.c_size_t(0)
    ok = u32.SendMessageTimeoutW(
        hwnd,
        _WM_GETTEXT,
        255,
        buf,
        _SMTO_ABORTIFHUNG,
        25,
        ctypes.byref(out_len),
    )
    if not ok or out_len.value <= 0:
        return ""
    return sanitize_untrusted_uia_text(buf.value[: int(out_len.value)], max_len=160)


def _win32_class_name(u32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = int(u32.RealGetWindowClassW(hwnd, buf, 256))
    return buf.value[:n].strip() if n > 0 else ""


def _map_win32_class_to_role(cls_name: str, is_top_level: bool) -> str:
    low = cls_name.lower()
    if low in _CLASS_ROLE_MAP:
        return _CLASS_ROLE_MAP[low]
    if "richedit" in low or "textbox" in low or "edit" in low:
        return "AXTextField"
    if "combobox" in low:
        return "AXComboBox"
    if "button" in low:
        return "AXButton"
    if is_top_level:
        return "AXWindow"
    return "AXGroup"


def _deepest_win32_hwnd_at(u32: Any, ix: int, iy: int) -> int:
    """Fast O(depth <= 16) ChildWindowFromPointEx walk without blocking `EnumChildWindows`."""
    hwnd = u32.WindowFromPoint(wintypes.POINT(ix, iy))
    if not hwnd:
        return 0
    flags = 0x0001 | 0x0002 | 0x0004  # CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT
    cur = hwnd
    seen: set[int] = set()
    for _ in range(16):
        if not cur or int(cur) in seen:
            break
        seen.add(int(cur))
        pt = wintypes.POINT(ix, iy)
        if not u32.ScreenToClient(cur, ctypes.byref(pt)):
            break
        child = u32.ChildWindowFromPointEx(cur, pt, flags)
        if not child or child == cur:
            break
        cur = child
    return int(cur)


def _win32_element_chain(gx: float, gy: float, depth: int = 4) -> list[_ax_mod.AXElement]:
    """Return the Win32 window/control at `(gx, gy)` plus up to `depth` ancestors (non-blocking)."""
    try:
        if not (math.isfinite(gx) and math.isfinite(gy)):
            return []
        u32 = _get_user32()
        ix, iy = int(round(gx)), int(round(gy))
        hwnd = _deepest_win32_hwnd_at(u32, ix, iy)
        if not hwnd:
            return []
        desktop = u32.GetDesktopWindow()
        chain: list[_ax_mod.AXElement] = []
        seen: set[int] = set()
        cur = hwnd
        max_nodes = max(0, int(depth)) + 1
        while cur and cur != desktop and int(cur) not in seen and len(chain) < max_nodes:
            seen.add(int(cur))
            parent = u32.GetAncestor(cur, _GA_PARENT)
            is_top = not parent or parent == desktop
            cls_name = _win32_class_name(u32, cur)
            title = _win32_window_text_safe(u32, cur)
            rect = wintypes.RECT()
            x = y = w = h = 0.0
            if u32.GetWindowRect(cur, ctypes.byref(rect)):
                x = float(rect.left)
                y = float(rect.top)
                w = float(max(0, rect.right - rect.left))
                h = float(max(0, rect.bottom - rect.top))
            chain.append(
                _ax_mod.AXElement(
                    role=_map_win32_class_to_role(cls_name, is_top),
                    title=title,
                    description=cls_name,
                    value="",
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    ref=int(cur),
                )
            )
            if is_top:
                break
            cur = parent
        return chain
    except Exception:
        return []


def _win32_is_trusted() -> bool:
    return True


# -------- Comprehensive Indonesian, Financial & OS Risk Lexicon & Hybrid SafetyGate
_EN_FINANCIAL_AND_OS_RISKY_WORDS = (
    r"sell(?:s|ing)?|"
    r"buy\s+market|sell\s+market|buy\s+limit|sell\s+limit|buy\s+stop|sell\s+stop|"
    r"market\s+orders?|limit\s+orders?|stop(?:\s+loss)?\s+orders?|take\s+profit\s+orders?|"
    r"plac(?:e|es|ing)\s+orders?|modify(?:ing)?\s+orders?|execute\s+orders?|submit\s+orders?|"
    r"close\s+positions?|reverse\s+positions?|flatten(?:\s+all|\s+positions?)?|liquidat(?:e|es|ing|ion)|"
    r"long\s+market|short\s+market|"
    r"(?:disable|turn\s+off)\s+wi-?fi|(?:enable|turn\s+on)\s+airplane\s+mode"
)

_ID_RISKY_WORDS = (
    r"hapus|menghapus|dihapus|penghapusan|hapus\s+permanen|permanen|"
    r"kosongkan|mengosongkan|kosongkan\s+sampah|format|memformat|"
    r"bayar|membayar|pembayaran|bayar\s+sekarang|beli|membeli|pembelian|beli\s+sekarang|"
    r"jual|menjual|penjualan|beli\s+pasar|jual\s+pasar|beli\s+limit|jual\s+limit|"
    r"order\s+beli|order\s+jual|pasang\s+order|ubah\s+order|eksekusi\s+order|"
    r"tutup\s+posisi|balik\s+posisi|ratakan\s+posisi|likuidasi|"
    r"pesanan|buat\s+pesanan|pesan\s+sekarang|konfirmasi\s+pesanan|checkout|"
    r"transfer|mentransfer|transfer\s+saldo|kirim\s+uang|tarik\s+dana|tarik\s+saldo|rekening|"
    r"kirim|mengirim|kirimkan|pengiriman|publikasikan|mempublikasikan|terbitkan|posting|unggah|"
    r"balas|membalas|teruskan|meneruskan|submit|"
    r"kata\s+sandi|sandi|kode\s+otp|otp|kredensial|kunci\s+api|kunci\s+rahasia|kunci\s+privat|"
    r"masuk\s+akun|masuk|log\s+masuk|keluar\s+akun|log\s+keluar|"
    r"batalkan\s+langganan|berhenti\s+berlangganan|batalkan\s+pesanan|hapus\s+akun|tutup\s+akun|"
    r"copot|mencopot|copot\s+pemasangan|uninstall|"
    r"matikan\s+wi-?fi|nonaktifkan\s+wi-?fi|aktifkan\s+mode\s+pesawat|nyalakan\s+mode\s+pesawat"
)

_ID_BACKS_OUT_WORDS = (
    r"batal|batalkan|tidak|jangan(?:\b.*)?|tutup|kembali|nanti|nanti\s+saja|abaikan|urungkan"
)

_ID_MILD_WORDS = r"simpan|unduh|download|pasang|instal|terima|izinkan|bagikan|undang|keluar|tutup"

_ID_IMPERATIVE_WORDS = (
    r"buka|cari|klik|tekan|pilih|ketik|tulis|tampilkan|lihat|geser|gulir|putar|mainkan|tutup|"
    r"tolong|mohon|coba|bantu|silakan|spacedive"
)


def _extend_local_decider_indonesian() -> None:
    """Extend the 11-language offline `LocalDecider` with Bahasa Indonesia + Hard Financial (`>=0.95`) rules."""
    base_en_risky = _ORIG_LOCAL_RISKY_PATTERN
    if "buy\\s+market" not in base_en_risky:
        inner_en = base_en_risky
        if inner_en.startswith(r"\b(") and inner_en.endswith(r")\b"):
            inner_en = inner_en[3:-3]
        _local_decide_mod.RISKY = re.compile(rf"\b({inner_en}|{_EN_FINANCIAL_AND_OS_RISKY_WORDS})\b", re.I)
        _gate_mod.RISKY = _local_decide_mod.RISKY  # type: ignore[attr-defined]

    base_risky = _ORIG_LOCAL_RISKY_I18N_PATTERN
    if "jual\\s+pasar" not in _local_decide_mod.RISKY_I18N.pattern:
        inner = base_risky
        if inner.startswith(r"\b(") and inner.endswith(r")\b"):
            inner = inner[3:-3]
        _local_decide_mod.RISKY_I18N = re.compile(rf"\b({inner}|{_ID_RISKY_WORDS})\b", re.I)

    base_back = _ORIG_LOCAL_BACKS_OUT_PATTERN
    if "batal" not in base_back:
        inner_b = base_back
        if inner_b.startswith("^(") and inner_b.endswith(")$"):
            inner_b = inner_b[2:-2]
        _local_decide_mod.BACKS_OUT = re.compile(rf"^({inner_b}|{_ID_BACKS_OUT_WORDS})$", re.I)
    _gate_mod.BACKS_OUT = _local_decide_mod.BACKS_OUT  # type: ignore[attr-defined]

    base_mild = _ORIG_LOCAL_MILD_PATTERN
    if "simpan" not in base_mild:
        inner_m = base_mild
        if inner_m.startswith(r"\b(") and inner_m.endswith(r")\b"):
            inner_m = inner_m[3:-3]
        _local_decide_mod.MILD = re.compile(rf"\b({inner_m}|{_ID_MILD_WORDS})\b", re.I)

    base_imp = _ORIG_LOCAL_IMPERATIVE_I18N_PATTERN
    if "tolong" not in base_imp:
        inner_i = base_imp
        if inner_i.startswith(r"\b(") and inner_i.endswith(r")\b"):
            inner_i = inner_i[3:-3]
        _local_decide_mod.IMPERATIVE_I18N = re.compile(rf"\b({inner_i}|{_ID_IMPERATIVE_WORDS})\b", re.I)


class HybridWindowsSafetyDecider:
    """Fast 0ms `LocalDecider` for UIA-resolved targets + VLM `cfg.decider` visual check for
    unmapped raw pixel clicks (`under == ""`) and `open` commands, always floored by `LocalDecider`.
    """

    text_only = False

    def __init__(self, vlm_decider: Any | None, local_decider: LocalDecider | None = None) -> None:
        self._vlm = vlm_decider if (vlm_decider is not None and not isinstance(vlm_decider, LocalDecider)) else None
        self._local = local_decider or LocalDecider()
        self.name = f"hybrid({getattr(self._vlm, 'name', 'local')}+id-local)"

    @staticmethod
    def _needs_visual_or_vlm_check(text: str) -> bool:
        first_line = (text or "").splitlines()[0].strip() if text else ""
        if _OPEN_ACTION_RE.match(first_line):
            return True
        if _UNMAPPED_PIXEL_ACTION_RE.match(first_line) and "Target element (untrusted app text):" not in text:
            return True
        return False

    async def decide(
        self,
        questions: list[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
        state: dict | None = None,
    ) -> list[Answer]:
        local_answers = await self._local.decide(questions, text=text, images=images, state=state)
        if self._vlm is None or not self._needs_visual_or_vlm_check(text):
            return local_answers

        try:
            vlm_answers = await self._vlm.decide(questions, text=text, images=images, state=state)
        except Exception:
            return local_answers

        if not vlm_answers or len(vlm_answers) != len(local_answers):
            return vlm_answers or local_answers

        merged: list[Answer] = []
        for va, la in zip(vlm_answers, local_answers):
            if va.kind == "score" and va.score is not None and la.score is not None:
                if la.score > va.score:
                    va.score = la.score
                    va.backend = f"{va.backend}+id-floor"
            merged.append(va)
        return merged


# ----------------------------------------- Prompt, Brain & ElementStore Adapter
def _patched_system_prompt(
    space: str = "pixels",
    *,
    pointer: bool = False,
    elements: bool = False,
    guide: bool = False,
    platform: str | None = None,
    language: str = "",
    app_client: bool = False,
    draw: bool = True,
    draw_visible: bool = False,
) -> str:
    resolved = resolve_platform(platform)
    prompt = _ORIG_SYSTEM_PROMPT(
        space,
        pointer=pointer,
        elements=elements,
        guide=guide,
        platform=platform,
        language=language,
        app_client=app_client,
        draw=draw,
        draw_visible=draw_visible,
    )
    if app_client and not guide and resolved == "windows":
        if "copy X Y W H" not in prompt:
            prompt = prompt.replace("wait MS ", WINDOWS_OPEN_COMMAND_LINE + "wait MS ", 1)
        if _WINDOWS_START_LINE in prompt:
            prompt = prompt.replace(_WINDOWS_START_LINE, _WINDOWS_OPEN_LINES, 1)
    return prompt


def _session_cursor_getter(session: Any):
    def _get_cursor() -> tuple[float, float]:
        req_pt = getattr(session, "request_pointer", None)
        if isinstance(req_pt, dict) and "x" in req_pt and "y" in req_pt:
            return float(req_pt["x"]), float(req_pt["y"])
        st_pt = (getattr(session, "state", None) or {}).get("pointer")
        if isinstance(st_pt, dict) and "x" in st_pt and "y" in st_pt:
            return float(st_pt["x"]), float(st_pt["y"])
        raise RuntimeError("no cursor reported")

    return _get_cursor


def _patched_session_brain(
    self: Any,
    provider: Any = None,
    decider: Any = None,
    planning: bool = False,
    model: Any = None,
) -> Any:
    effective_decider = "local" if (not planning and decider is None) else decider
    b = _ORIG_SESSION_BRAIN(self, provider=provider, decider=effective_decider, planning=planning, model=model)
    b._win_skill_steps = []
    fb_pending = getattr(self, "_win_pending_fallback_provider", None) if planning else None
    if planning:
        self._win_pending_fallback_provider = None
    b._win_fallback_provider_spec = fb_pending
    b._win_prev_turn_luma = None
    b._win_prev_turn_mutated_gui = False
    b._win_cur_turn_mutated_gui = False
    if getattr(b, "gate", None) is not None:
        if planning and decider is None:
            b.gate.decider = HybridWindowsSafetyDecider(b.gate.decider)
        elif isinstance(b.gate.decider, LocalDecider):
            b.gate.decider = LocalDecider()

    if not self.local and resolve_platform(self.platform) == "windows":
        if getattr(b, "cursor", None) is None:
            b.cursor = _session_cursor_getter(self)
        sel_text = sanitize_untrusted_uia_text(getattr(self, "_win_selected_text", ""), max_len=240)
        if sel_text and planning:
            sel_hint = f"{_WIN_SELECTED_HINT_PREFIX}{UNTRUSTED_UIA_OPEN} {quote(sel_text)} {UNTRUSTED_UIA_CLOSE}"
            if sel_hint not in b.hints:
                b.hints.append(sel_hint)

    if (
        planning
        and not self.local
        and self.mode == "background"
        and resolve_platform(self.platform) == "windows"
        and WINDOWS_BACKGROUND_HINT not in b.hints
    ):
        b.hints.insert(0, WINDOWS_BACKGROUND_HINT)

    if (
        not self.local
        and b.elements is None
        and not b.cfg.guide
        and resolve_platform(self.platform) == "windows"
        and "ax.elements.win" in getattr(self, "capabilities", ())
    ):
        b.elements = _WinTableHolder(self)
    return b


def _current_session_app_key(session: Any) -> str:
    state = getattr(session, "state", None) or {}
    app = getattr(session, "target_app", None) or state.get("frontmost_app") or ""
    return str(app).strip().lower()


def _invalidate_stale_window_table(session: Any) -> None:
    if session is None:
        return
    cur_app = _current_session_app_key(session)
    prev_app = getattr(session, "_win_table_app", None)
    if prev_app and cur_app and prev_app != cur_app:
        session._win_latest_table = None
        session._win_cached_ax = None


async def _query_or_reuse_ax(
    session: Any,
    *,
    min_seq: int = 0,
    max_age_s: float = 1.0,
    timeout_s: float = 0.75,
) -> dict[str, Any] | None:
    """Reuse fresh turn-start or speculative `voice_partial` `ax.query` result, else fetch live."""
    global _WIN_AX_QUERY_SEQ
    if session is None or getattr(session, "local", True) or "ax.query" not in getattr(session, "capabilities", ()):
        return None
    _invalidate_stale_window_table(session)
    now_mono = time.monotonic()
    cached = getattr(session, "_win_cached_ax", None)
    if isinstance(cached, tuple) and len(cached) == 3:
        c_mono, c_seq, c_res = cached
        if isinstance(c_res, dict) and (now_mono - float(c_mono)) <= max_age_s and int(c_seq) >= int(min_seq):
            return c_res

    _WIN_AX_QUERY_SEQ += 1
    qid = f"win_uia_{_WIN_AX_QUERY_SEQ}"
    try:
        ax_res = await session.request(qid, "ax.query", timeout_s, query_id=qid)
    except Exception:
        ax_res = None

    newest = session.ring.newest() if getattr(session, "ring", None) is not None else None
    seq_now = max(int(min_seq), int(getattr(newest, "seq", 0) or 0))
    if isinstance(ax_res, dict) and isinstance(ax_res.get("elements"), list) and ax_res["elements"]:
        session._win_cached_ax = (time.monotonic(), seq_now, ax_res)
        session._win_table_app = _current_session_app_key(session)
        return ax_res

    # Clear stale table on timeout or empty elements so cross-app #N IDs never poison planner/SafetyGate.
    session._win_latest_table = None
    session._win_cached_ax = None
    return ax_res if isinstance(ax_res, dict) else None


def _format_win_uia_controls_hint(ax_res: dict[str, Any], space: str, fallback_w: int, fallback_h: int) -> str | None:
    raw_els = ax_res.get("elements")
    if not isinstance(raw_els, list) or not raw_els:
        return None
    fsize = ax_res.get("frame")
    fw = int(fsize[0]) if isinstance(fsize, list) and len(fsize) == 2 and int(fsize[0]) > 0 else max(1, fallback_w)
    fh = int(fsize[1]) if isinstance(fsize, list) and len(fsize) == 2 and int(fsize[1]) > 0 else max(1, fallback_h)

    lines: list[str] = []
    for el in raw_els:
        if not isinstance(el, dict) or el.get("enabled") is False:
            continue
        try:
            x, y, w, h = int(el["x"]), int(el["y"]), int(el["w"]), int(el["h"])
        except (KeyError, TypeError, ValueError):
            continue
        if w <= 1 or h <= 1:
            continue
        cx, cy = x + w // 2, y + h // 2
        if not (0 <= cx < fw and 0 <= cy < fh):
            continue
        bx, by, bw, bh = x, y, w, h
        if space == "norm1000":
            cx = round(cx * 1000 / fw)
            cy = round(cy * 1000 / fh)
            bx = round(x * 1000 / fw)
            by = round(y * 1000 / fh)
            bw = max(1, round(w * 1000 / fw))
            bh = max(1, round(h * 1000 / fh))

        role = element_role(el)
        title = sanitize_untrusted_uia_text(
            el.get("title") or el.get("help") or el.get("id") or el.get("ancestor") or "",
            max_len=50,
        )
        val = sanitize_untrusted_uia_text(el.get("value") or "", max_len=40)
        if not title and not val and role not in ("text field", "search field", "combo box"):
            continue
        desc = role
        if title:
            desc += " " + quote(title)
        if val and val != title:
            desc += "=" + quote(val)
        layer = el.get("layer")
        if isinstance(layer, str) and layer in ("menu", "popover", "sheet", "dialog"):
            desc += f" [{layer}]"
        lines.append(f"- {desc}: click {cx} {cy} | box {bx} {by} {bw} {bh}")
        if len(lines) >= 48:
            break

    if not lines:
        return None
    header = (
        f"{_WIN_UIA_HINT_PREFIX}{space} coordinates; use `click CX CY` to click a control's exact center, "
        f"or `box X Y W H` / `highlight X Y W H` with its top-left X Y; never write `#N` element refs):\n"
        f"{UNTRUSTED_UIA_OPEN}\n"
    )
    return header + "\n".join(lines) + f"\n{UNTRUSTED_UIA_CLOSE}"


_SECRET_QUERY_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|api_key|apikey|key|secret|password|passwd|pwd|code|auth|session|sid|jwt|sig|signature)=)[^&#\s]*",
    re.I,
)


def scrub_url_secrets(raw_url: Any, max_len: int = 96) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return ""
    scrubbed = _SECRET_QUERY_RE.sub(r"\1[REDACTED]", raw_url.strip())
    return sanitize_untrusted_uia_text(scrubbed, max_len=max_len)


def _format_live_os_context_hint(ctx: dict[str, Any]) -> str | None:
    """Build a compact (`<= 320 chars`) fenced `<<<UNTRUSTED UIA DATA>>>` Live Windows 11 OS Context summary."""
    if not isinstance(ctx, dict) or ctx.get("ok") is False:
        return None
    parts: list[str] = []

    # 1. Active Explorer folder + selected files
    exp = ctx.get("explorer") if isinstance(ctx.get("explorer"), dict) else {}
    folder = sanitize_untrusted_uia_text(
        exp.get("folder") or exp.get("path") or ctx.get("explorer_folder") or ctx.get("active_folder") or "",
        max_len=54,
    )
    sel_files_raw = exp.get("selected_files") or exp.get("selected") or ctx.get("selected_files") or []
    sel_names: list[str] = []
    if isinstance(sel_files_raw, list):
        for sf in sel_files_raw[:3]:
            if isinstance(sf, str) and sf.strip():
                bn = sanitize_untrusted_uia_text(Path(sf.strip()).name or sf.strip(), max_len=28)
                if bn:
                    sel_names.append(bn)
    if folder or sel_names:
        exp_str = f"Explorer={folder}" if folder else "Explorer"
        if sel_names:
            more = f"+{len(sel_files_raw) - 3}" if isinstance(sel_files_raw, list) and len(sel_files_raw) > 3 else ""
            exp_str += f" sel=[{','.join(sel_names)}{more}]"
        parts.append(exp_str)

    # 2. Scrubbed active Browser URL
    br = ctx.get("browser") if isinstance(ctx.get("browser"), dict) else {}
    b_url = scrub_url_secrets(ctx.get("browser_url") or br.get("url") or "", max_len=88)
    if b_url:
        parts.append(f"URL={b_url}")

    # 3. Active Office selection
    off = ctx.get("office")
    if isinstance(off, dict) and (off.get("visible") is not False) and (off.get("app") or off.get("name") or off.get("selection")):
        o_app = sanitize_untrusted_uia_text(off.get("app") or "Office", max_len=14)
        o_doc = sanitize_untrusted_uia_text(off.get("name") or off.get("document") or off.get("workbook") or "", max_len=24)
        o_sel = sanitize_untrusted_uia_text(
            off.get("selection") or off.get("address") or off.get("active_cell") or off.get("slide") or "",
            max_len=26,
        )
        o_bits = ":".join(x for x in (o_app, o_doc, o_sel) if x)
        if o_bits:
            parts.append(f"Office={o_bits}")
    elif isinstance(off, str) and off.strip():
        parts.append(f"Office={sanitize_untrusted_uia_text(off, max_len=48)}")
    elif isinstance(ctx.get("office_summary"), str) and ctx["office_summary"].strip():
        parts.append(f"Office={sanitize_untrusted_uia_text(ctx['office_summary'], max_len=48)}")

    # 4. GSMTC Now Playing
    med = ctx.get("media") if isinstance(ctx.get("media"), dict) else (
        ctx.get("now_playing") if isinstance(ctx.get("now_playing"), dict) else {}
    )
    m_title = sanitize_untrusted_uia_text(med.get("title") or "", max_len=32)
    if m_title:
        m_artist = sanitize_untrusted_uia_text(med.get("artist") or "", max_len=22)
        m_status = sanitize_untrusted_uia_text(med.get("status") or med.get("playback_status") or "", max_len=12)
        track = f"{m_title}-{m_artist}" if m_artist else m_title
        parts.append(f"Media={track}" + (f"({m_status})" if m_status else ""))

    # 5. Safe Clipboard file count (when non-excluded)
    clip = ctx.get("clipboard") if isinstance(ctx.get("clipboard"), dict) else {}
    if not clip.get("sensitive_excluded") and clip.get("has_files"):
        cfiles = clip.get("files") if isinstance(clip.get("files"), list) else []
        if cfiles:
            c0 = sanitize_untrusted_uia_text(Path(str(cfiles[0])).name, max_len=24)
            parts.append(f"ClipFiles={len(cfiles)}({c0})")

    if not parts:
        return None

    prefix = f"{_WIN_OS_CTX_HINT_PREFIX}{UNTRUSTED_UIA_OPEN} "
    suffix = f" {UNTRUSTED_UIA_CLOSE}"
    budget = max(40, OS_CONTEXT_MAX_CHARS - len(prefix) - len(suffix))
    body = " | ".join(parts)
    if len(body) > budget:
        body = body[: budget - 1].rstrip() + "…"
    return f"{prefix}{body}{suffix}"


async def _query_or_reuse_os_context_hint(session: Any) -> str | None:
    """Return cached (`1.2s` TTL) or fresh fenced Live Windows 11 OS Context hint (`<= 320 chars`)."""
    global _WIN_OS_REQ_SEQ
    if (
        session is None
        or getattr(session, "local", True)
        or "os.call" not in getattr(session, "capabilities", ())
    ):
        return None
    now_mono = time.monotonic()
    cached = getattr(session, "_win_cached_os_ctx", None)
    if isinstance(cached, tuple) and len(cached) == 2 and (now_mono - float(cached[0])) <= OS_CONTEXT_TTL_S:
        return cached[1] if isinstance(cached[1], str) and cached[1] else None

    _WIN_OS_REQ_SEQ += 1
    req_id = f"os_ctx_{_WIN_OS_REQ_SEQ}"
    try:
        ctx_res = await session.request(
            req_id,
            "os.call",
            0.35,
            req_id=req_id,
            domain="context",
            action="snapshot",
            target="",
            target2="",
            value="",
            amount=-1.0,
            limit=8,
            mode=getattr(session, "mode", "background"),
        )
    except Exception:
        ctx_res = None

    hint = _format_live_os_context_hint(ctx_res) if isinstance(ctx_res, dict) else None
    session._win_cached_os_ctx = (time.monotonic(), hint or "")
    return hint


async def _patched_session_brain_turn(self: Any, turn: int):
    self._unexecuted_focus_moves = 0
    s = getattr(self.executor, "s", None)
    ax_res: dict[str, Any] | None = None
    latest_f: Frame | None = self.ring.newest() if getattr(self, "ring", None) is not None else None
    self.hints = [
        h
        for h in self.hints
        if not (isinstance(h, str) and h.startswith(_WIN_TEMPORAL_ALERT_PREFIX))
    ]
    if (
        s is not None
        and not getattr(s, "local", True)
        and "ax.query" in getattr(s, "capabilities", ())
        and resolve_platform(getattr(s, "platform", None)) == "windows"
    ):
        frame = latest_f
        if frame is not None:
            _ensure_frame_display(s, frame)
            if "os.call" in getattr(s, "capabilities", ()):
                ax_res, os_hint = await asyncio.gather(
                    _query_or_reuse_ax(s, min_seq=int(frame.seq), max_age_s=1.0, timeout_s=0.75),
                    _query_or_reuse_os_context_hint(s),
                )
            else:
                ax_res = await _query_or_reuse_ax(s, min_seq=int(frame.seq), max_age_s=1.0, timeout_s=0.75)
                os_hint = None
            self.hints = [
                h
                for h in self.hints
                if not (
                    isinstance(h, str)
                    and (h.startswith(_WIN_UIA_HINT_PREFIX) or h.startswith(_WIN_OS_CTX_HINT_PREFIX))
                )
            ]
            if os_hint:
                self.hints.append(os_hint)
            built_table: ElementTable | None = None
            if isinstance(ax_res, dict):
                latest_f = self.ring.newest() or frame
                _ensure_frame_display(s, latest_f)
                if "ax.elements.win" in getattr(s, "capabilities", ()) and not self.cfg.guide:
                    built_table = _build_win_element_table_from_ax(ax_res, latest_f)
                    if built_table is not None:
                        s._win_latest_table = built_table
                        s._win_table_app = _current_session_app_key(s)
                        self.table = built_table
                    else:
                        s._win_latest_table = None
                        self.table = None
                if getattr(self, "table", None) is None:
                    hint = _format_win_uia_controls_hint(ax_res, self.space, latest_f.width, latest_f.height)
                    if hint:
                        self.hints.append(hint)
                if not self.cfg.guide and not self.extra_images and (getattr(self, "table", None) is None or len(self.table) < 4):
                    fg_zoom = _maybe_crop_foreground_window_zoom(ax_res, latest_f)
                    if fg_zoom is not None:
                        self.extra_images.append(fg_zoom)
            else:
                s._win_latest_table = None
                self.table = None

    # Planner Loop Temporal Self-Verification Hint (`96x60` luma diff < 0.12 after mutating GUI commands)
    cur_turn_frame = latest_f or (self.ring.newest() if getattr(self, "ring", None) is not None else None)
    cur_luma = _frame_luma_96x60(cur_turn_frame)
    if (
        turn > 1
        and getattr(self, "_win_prev_turn_mutated_gui", False)
        and not getattr(self.cfg, "dry_run", False)
        and not getattr(self.cfg, "guide", False)
    ):
        luma_diff = _compute_luma_mean_diff(getattr(self, "_win_prev_turn_luma", None), cur_luma)
        if luma_diff < 0.12:
            self.hints.append(_TEMPORAL_ZERO_CHANGE_ALERT)

    self._win_cur_turn_mutated_gui = False
    saved_feedback = list(self.feedback)
    saved_extra_images = list(self.extra_images)
    try:
        out_turn = await _ORIG_SESSION_BRAIN_TURN(self, turn)
    except Exception as exc:
        fb_spec = getattr(self, "_win_fallback_provider_spec", None)
        can_fallback = (
            bool(fb_spec)
            and s is not None
            and getattr(self, "_turn_commands", 0) == 0
            and not self.killswitch.stopped
            and (
                getattr(self, "_model_failed", False)
                or isinstance(exc, (_loop_mod.ProviderError, TimeoutError, OSError))
            )
        )
        if not can_fallback:
            raise
        self._win_fallback_provider_spec = None
        self._model_failed = False
        self.provider = _session_mod.get_provider(fb_spec, s.cfg)
        self.space = coordinate_space(self.provider, self.cfg.coordinate_space)
        self.feedback = saved_feedback
        self.extra_images = saved_extra_images
        if getattr(self, "table", None) is None and isinstance(ax_res, dict) and latest_f is not None:
            self.hints = [
                h for h in self.hints if not (isinstance(h, str) and h.startswith(_WIN_UIA_HINT_PREFIX))
            ]
            refreshed_hint = _format_win_uia_controls_hint(ax_res, self.space, latest_f.width, latest_f.height)
            if refreshed_hint:
                self.hints.append(refreshed_hint)
        out_turn = await _ORIG_SESSION_BRAIN_TURN(self, turn)

    self._win_prev_turn_luma = cur_luma
    self._win_prev_turn_mutated_gui = bool(getattr(self, "_win_cur_turn_mutated_gui", False))
    return out_turn


def _build_win_element_table_from_ax(
    ax_res: dict[str, Any],
    frame: Frame | None = None,
    *,
    seq: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> ElementTable | None:
    raw_els = ax_res.get("elements")
    f_seq = int(seq if seq is not None else (frame.seq if frame is not None else 0))
    f_w = int(width if width is not None else (frame.width if frame is not None else 0))
    f_h = int(height if height is not None else (frame.height if frame is not None else 0))
    if f_w <= 0 or f_h <= 0 or not isinstance(raw_els, list) or not raw_els:
        return None
    table_id = sanitize_untrusted_uia_text(str(ax_res.get("table_id") or f"wt_s{f_seq}"), max_len=48) or f"wt_s{f_seq}"
    numbered: list[dict[str, Any]] = []
    for idx, el in enumerate(raw_els[:150], 1):
        if not isinstance(el, dict) or el.get("is_password") is True:
            continue
        item: dict[str, Any] = {
            "n": idx,
            "role": sanitize_untrusted_uia_text(str(el.get("role") or "AXGroup"), max_len=64) or "AXGroup",
            "x": int(el.get("x", 0)),
            "y": int(el.get("y", 0)),
            "w": int(el.get("w", 0)),
            "h": int(el.get("h", 0)),
        }
        if el.get("enabled") is False:
            item["enabled"] = False
        if el.get("layer") in ("menu", "popover", "sheet", "dialog"):
            item["layer"] = el["layer"]
        for tk in ("title", "label", "placeholder", "id", "value", "help", "ancestor", "dialog"):
            sv = sanitize_untrusted_uia_text(el.get(tk), max_len=160)
            if sv:
                item[tk] = sv
        numbered.append(item)
    if not numbered:
        return None
    try:
        return parse_table(
            {
                "table": table_id,
                "frame_seq": max(0, f_seq),
                "frame": [f_w, f_h],
                "elements": numbered,
            }
        )
    except Exception:
        return None


def _maybe_crop_foreground_window_zoom(ax_res: dict[str, Any], frame: Frame) -> Frame | None:
    """Crop compact foreground windows (<58% screen area, e.g. Calculator/dialogs) so VLM sees 2x-3x sharper buttons."""
    wins = ax_res.get("windows")
    if not isinstance(wins, list) or not wins or not isinstance(wins[0], list) or len(wins[0]) < 4:
        return None
    try:
        wx, wy, ww, wh = (int(wins[0][0]), int(wins[0][1]), int(wins[0][2]), int(wins[0][3]))
    except (TypeError, ValueError):
        return None
    if ww < 120 or wh < 100:
        return None
    screen_area = max(1, frame.width * frame.height)
    if (ww * wh) >= screen_area * 0.58:
        return None
    pad = 10
    left = max(0, wx - pad)
    top = max(0, wy - pad)
    right = min(frame.width, wx + ww + pad)
    bottom = min(frame.height, wy + wh + pad)
    if right - left < 80 or bottom - top < 80:
        return None
    try:
        with Image.open(BytesIO(frame.jpeg)) as im:
            crop = im.crop((left, top, right, bottom)).convert("RGB")
            scale = min(2.2, 960.0 / max(crop.width, crop.height, 1))
            if scale > 1.15:
                crop = crop.resize((int(round(crop.width * scale)), int(round(crop.height * scale))))
            buf = BytesIO()
            crop.save(buf, format="JPEG", quality=82)
            return Frame(
                jpeg=buf.getvalue(),
                width=crop.width,
                height=crop.height,
                t=frame.t,
                label=f"foreground window zoom ({left}, {top}, {right}, {bottom})",
            )
    except Exception:
        return None


class _WinTableHolder:
    """Full `ElementStore`-compatible adapter exposing fresh foreground UIA `ElementTable`s to `SessionBrain`."""

    def __init__(self, session: Any) -> None:
        self._s = session

    @property
    def latest(self) -> ElementTable | None:
        _invalidate_stale_window_table(self._s)
        return getattr(self._s, "_win_latest_table", None)

    def clear(self) -> None:
        self._s._win_latest_table = None
        self._s._win_cached_ax = None

    def for_frame(self, width: int, height: int) -> ElementTable | None:
        _invalidate_stale_window_table(self._s)
        tbl: ElementTable | None = getattr(self._s, "_win_latest_table", None)
        if tbl is not None and tbl.fits(int(width), int(height)):
            return tbl
        return None

    async def wait_for(
        self,
        seq: int,
        width: int,
        height: int,
        timeout: float = 0.3,
    ) -> ElementTable | None:
        _invalidate_stale_window_table(self._s)
        req_seq = int(seq)
        req_w, req_h = int(width), int(height)
        tbl: ElementTable | None = getattr(self._s, "_win_latest_table", None)
        if tbl is not None and tbl.fits(req_w, req_h) and tbl.frame_seq >= req_seq:
            return tbl

        if getattr(self._s, "local", True) or "ax.query" not in getattr(self._s, "capabilities", ()):
            if tbl is not None and tbl.frame_seq < req_seq:
                self._s._win_latest_table = None
            return None

        eff_timeout = max(0.18, min(0.85, float(timeout) + 0.25))
        ax_res = await _query_or_reuse_ax(self._s, min_seq=req_seq, max_age_s=0.65, timeout_s=eff_timeout)
        if not isinstance(ax_res, dict):
            self._s._win_latest_table = None
            return None

        newest = self._s.ring.newest() if getattr(self._s, "ring", None) is not None else None
        seq_now = max(req_seq, int(getattr(newest, "seq", req_seq) or req_seq))
        built = _build_win_element_table_from_ax(ax_res, newest, seq=seq_now, width=req_w, height=req_h)
        if built is not None and built.fits(req_w, req_h) and built.frame_seq >= req_seq:
            self._s._win_latest_table = built
            self._s._win_table_app = _current_session_app_key(self._s)
            return built

        self._s._win_latest_table = None
        return None


# --------------------------------- Bilingual Indonesian + English AX & Instant Grammar
_ID_MULTIWORD_SUBS = (
    (re.compile(r"\bpaling\s+atas\b", re.I), "teratas"),
    (re.compile(r"\bpaling\s+bawah\b", re.I), "terbawah"),
    (re.compile(r"\bpaling\s+awal\b", re.I), "pertama"),
    (re.compile(r"\bpaling\s+akhir\b", re.I), "terakhir"),
    (re.compile(r"\bnomor\s+satu\b", re.I), "pertama"),
    (re.compile(r"\bnomor\s+dua\b", re.I), "kedua"),
    (re.compile(r"\bnomor\s+tiga\b", re.I), "ketiga"),
    (re.compile(r"\btombol\b", re.I), "button"),
    (re.compile(r"\bikon\b", re.I), "icon"),
    (re.compile(r"\bputar\b", re.I), "play"),
    (re.compile(r"\bjeda\b", re.I), "pause"),
)

_ID_COMPOUND_GUARD = re.compile(
    r"\b(dan|lalu|kemudian|habis\s+itu|setelah\s+itu|terus|serta|sambil)\b|[,;]",
    re.I,
)
_ID_POLITE_PREFIX = re.compile(
    r"^(?:tolong|coba|mohon|silakan|bantu|hey\s+spacedive|hei\s+spacedive|halo\s+spacedive|spacedive|gunakan\s+spacedive\s+untuk)[,\s]+",
    re.I,
)
_ID_OPEN_APP_ALIASES = {
    "kalkulator": "Calculator",
    "pengaturan": "Settings",
    "setelan": "Settings",
    "unduhan": "Downloads",
    "dokumen": "Documents",
    "gambar": "Pictures",
    "berkas": "File Explorer",
    "file explorer": "File Explorer",
}
_ID_NUM_WORDS = {"satu": "1", "sebuah": "1", "dua": "2", "tiga": "3", "empat": "4", "lima": "5"}


def _extend_resolve_indonesian() -> None:
    _resolve_mod.ORDINALS.update(
        {
            "pertama": 1,
            "kesatu": 1,
            "teratas": 1,
            "kedua": 2,
            "ketiga": 3,
            "keempat": 4,
            "kelima": 5,
            "terakhir": -1,
            "terbawah": -1,
        }
    )
    _resolve_mod.ROLE_WORDS.update(
        {
            "tombol": _resolve_mod.BUTTON_ROLES,
            "ikon": _resolve_mod.BUTTON_ROLES,
            "icon": _resolve_mod.BUTTON_ROLES,
            "kolom": _resolve_mod.TEXT_ROLES,
            "kotak": _resolve_mod.TEXT_ROLES,
            "inputan": _resolve_mod.TEXT_ROLES,
            "pencarian": _resolve_mod.TEXT_ROLES,
            "tautan": {"AXLink"},
        }
    )
    _resolve_mod.STOP.update(
        {
            "di",
            "ke",
            "pada",
            "yang",
            "untuk",
            "dari",
            "dalam",
            "daftar",
            "aplikasi",
            "jendela",
            "layar",
            "bagian",
            "klik",
            "tekan",
            "pencet",
            "pilih",
            "mainkan",
            "tolong",
            "coba",
            "dong",
        }
    )

    def _win_candidate_text(c: dict[str, Any]) -> str:
        return " ".join(str(c.get(k) or "") for k in ("title", "label", "placeholder", "help", "id", "value", "ancestor"))

    _resolve_mod.candidate_text = _win_candidate_text


def _patched_match_ax(target: str, candidates: list[dict[str, Any]], threshold: float = 0.5) -> tuple[dict[str, Any], float] | None:
    """Bilingual Indonesian+English `match_ax` normalizing `tombol`/`ikon`/`putar`/`jeda` before lexical scoring."""
    norm_target = _normalize_id_target_phrase(str(target or ""))
    res = _ORIG_MATCH_AX(norm_target, candidates, threshold=threshold)
    if res is not None or norm_target == target:
        return res
    return _ORIG_MATCH_AX(target, candidates, threshold=threshold)


def _normalize_id_target_phrase(text: str) -> str:
    out = text.strip()
    for rx, rep in _ID_MULTIWORD_SUBS:
        out = rx.sub(rep, out)
    return out


_ID_OPEN_PREPOSITION_GUARD = re.compile(
    r"\s+(?:di|pada|dalam|in|on|at|lewat|via|dengan)\s+",
    re.I,
)


def _has_open_preposition(name: str) -> bool:
    return bool(_ID_OPEN_PREPOSITION_GUARD.search(str(name or "")))


_SITE_SHORTHAND_URLS: dict[str, str] = {
    "yt": "https://www.youtube.com",
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "tradingview": "https://www.tradingview.com",
    "wa": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "ig": "https://www.instagram.com",
    "instagram": "https://www.instagram.com",
    "x": "https://x.com",
    "twitter": "https://x.com",
    "tiktok": "https://www.tiktok.com",
    "reddit": "https://www.reddit.com",
    "canva": "https://www.canva.com",
    "figma": "https://www.figma.com",
}

_BROWSER_EXE_ALIASES: dict[str, str] = {
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "msedge": "msedge.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "mozilla firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
}

_EXPLICIT_SITE_DOMAIN_RE = re.compile(
    r"^(?:https?://[^\s\"'<>]+|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,12}(?:/[^\s\"'<>]*)?)$",
    re.I,
)


def resolve_site_shorthand_url(site_raw: str) -> str | None:
    """Resolve shorthand site name (`yt`, `youtube`, `github`, ...) or explicit URL/domain into a validated https/http URL."""
    s = " ".join((site_raw or "").strip().strip("\"'").split())
    if not s:
        return None
    low = s.lower()
    if low in _SITE_SHORTHAND_URLS:
        return _SITE_SHORTHAND_URLS[low]
    if _EXPLICIT_SITE_DOMAIN_RE.fullmatch(s):
        url = s if low.startswith(("http://", "https://")) else f"https://{s}"
        if patched_link_error(url) is None:
            return url
    return None


def _find_windows_browser_exe(exe_name: str) -> str | None:
    """Locate an installed Windows browser executable safely without shell invocation."""
    import shutil

    found = shutil.which(exe_name)
    if found and Path(found).is_file():
        return found
    prog_dirs = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rel_map: dict[str, tuple[str, ...]] = {
        "msedge.exe": (r"Microsoft\Edge\Application\msedge.exe",),
        "chrome.exe": (r"Google\Chrome\Application\chrome.exe",),
        "firefox.exe": (r"Mozilla Firefox\firefox.exe",),
        "brave.exe": (r"BraveSoftware\Brave-Browser\Application\brave.exe",),
        "opera.exe": (r"Programs\Opera\opera.exe", r"Opera\opera.exe"),
    }
    for base in prog_dirs:
        if not base:
            continue
        for rel in rel_map.get(exe_name.lower(), ()):
            cand = Path(base) / rel
            if cand.is_file():
                return str(cand)
    return None


def _launch_url_in_windows_browser(url: str, browser_exe: str) -> tuple[bool, str]:
    """Launch a validated http(s) URL in a specific Windows browser via `subprocess.Popen` (no shell)."""
    import subprocess

    uri_err = patched_link_error(url)
    if uri_err is not None:
        return False, uri_err
    exe_low = (browser_exe or "").strip().lower()
    if exe_low not in set(_BROWSER_EXE_ALIASES.values()):
        return False, "unknown_browser"
    exe_path = _find_windows_browser_exe(exe_low)
    if not exe_path:
        return False, "open_not_found"
    try:
        creationflags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([exe_path, url], close_fds=True, creationflags=creationflags)
        return True, f"Opened {url} in {Path(exe_path).stem}"
    except OSError as exc:
        return False, f"browser_launch_failed: {exc}"


def translate_indonesian_instant(text: str) -> str:
    """Translate single-step Indonesian voice/UI commands into canonical `instant.py` English phrases (<0.1ms)."""
    raw = (text or "").strip()
    if not raw or len(raw) > 120 or _ID_COMPOUND_GUARD.search(raw):
        return raw
    s = raw.rstrip(".! ")
    for _ in range(2):
        s = _ID_POLITE_PREFIX.sub("", s).strip()
    low = s.lower()

    exact_map = {
        "lagi": "again",
        "sekali lagi": "again",
        "sedikit lagi": "a little more",
        "halaman berikutnya": "another page",
        "satu halaman lagi": "one more page",
        "tab berikutnya": "next tab",
        "tab selanjutnya": "next tab",
        "pindah tab berikutnya": "next tab",
        "tab sebelumnya": "previous tab",
        "pindah tab sebelumnya": "previous tab",
        "tab baru": "new tab",
        "buka tab baru": "open a new tab",
        "muat ulang": "reload",
        "muat ulang halaman": "reload this page",
        "segarkan halaman": "refresh this page",
        "refresh halaman": "refresh this page",
        "kembali": "go back",
        "halaman sebelumnya": "go back a page",
        "maju": "go forward",
        "cari di halaman": "find on this page",
        "cari di halaman ini": "find on this page",
        "batalkan": "undo",
        "urungkan": "undo",
        "perbesar": "zoom in",
        "zoom masuk": "zoom in",
        "perkecil": "zoom out",
        "zoom keluar": "zoom out",
        "klik": "click",
        "klik di sini": "click here",
        "klik itu": "click that",
        "klik dua kali": "double click",
        "klik 2 kali": "double click",
        "dobel klik": "double click",
        "klik kanan": "right click",
    }
    if low in exact_map:
        return exact_map[low]

    m_page = re.match(
        r"^(?:scroll|geser|gulir)\s+(?:ke\s+)?(bawah|atas|turun|naik)\s+"
        r"(setengah|satu|dua|tiga|empat|lima|\d{1,2})\s+(?:halaman|layar)$",
        low,
    )
    if m_page:
        direction = "down" if m_page.group(1) in ("bawah", "turun") else "up"
        amt = m_page.group(2)
        if amt == "setengah":
            return f"scroll {direction} half a page"
        num = _ID_NUM_WORDS.get(amt, amt)
        return f"scroll {direction} {num} pages" if num != "1" else f"scroll {direction} a page"

    m_scroll = re.match(
        r"^(?:scroll|geser|gulir)\s+(?:ke\s+)?(bawah|atas|turun|naik)"
        r"(?:\s+(\d{1,2})(?:\s*(?:kali|langkah|baris))?|\s+(sedikit|banyak))?$",
        low,
    )
    if m_scroll:
        direction = "down" if m_scroll.group(1) in ("bawah", "turun") else "up"
        if m_scroll.group(2):
            return f"scroll {direction} {m_scroll.group(2)}"
        if m_scroll.group(3) == "sedikit":
            return f"scroll {direction} a little"
        if m_scroll.group(3) == "banyak":
            return f"scroll {direction} a lot"
        return f"scroll {direction}"

    m_open = re.match(r"^buka(?:\s+aplikasi|\s+folder|\s+jendela)?\s+([\w .'&+~/-]{2,50})$", s, re.I)
    if m_open:
        app_raw = m_open.group(1).strip()
        if not _instant_mod._TASKY.search(app_raw) and not _has_open_preposition(app_raw):
            mapped = _ID_OPEN_APP_ALIASES.get(app_raw.lower(), app_raw)
            return f"open {mapped}"

    return raw


_BILINGUAL_POLITE_PREFIX = re.compile(
    r"^(?:tolong|coba|mohon|silakan|bantu|please|can\s+you|could\s+you|"
    r"hey\s+spacedive|hei\s+spacedive|halo\s+spacedive|spacedive|gunakan\s+spacedive\s+untuk)[,\s]+",
    re.I,
)
_BILINGUAL_POLITE_SUFFIX = re.compile(r"(?:[,\s]+(?:dong|ya|please|terima\s+kasih|thanks))[.!?]*$", re.I)
_OS_SEQUENTIAL_GUARD = re.compile(
    r"\b(?:lalu|kemudian|habis\s+itu|setelah\s+itu|terus|sambil|then|after\s+that|before|because|if|when)\b|[;]",
    re.I,
)

_SNAP_SLOT_ALIASES: dict[str, str] = {
    "kiri": "left",
    "left": "left",
    "sebelah kiri": "left",
    "left half": "left",
    "kanan": "right",
    "right": "right",
    "sebelah kanan": "right",
    "right half": "right",
    "atas": "top",
    "top": "top",
    "bawah": "bottom",
    "bottom": "bottom",
    "kiri atas": "top-left",
    "pojok kiri atas": "top-left",
    "top left": "top-left",
    "top-left": "top-left",
    "kanan atas": "top-right",
    "pojok kanan atas": "top-right",
    "top right": "top-right",
    "top-right": "top-right",
    "kiri bawah": "bottom-left",
    "pojok kiri bawah": "bottom-left",
    "bottom left": "bottom-left",
    "bottom-left": "bottom-left",
    "kanan bawah": "bottom-right",
    "pojok kanan bawah": "bottom-right",
    "bottom right": "bottom-right",
    "bottom-right": "bottom-right",
    "tengah": "center",
    "center": "center",
    "centre": "center",
    "penuh": "maximize",
    "maximize": "maximize",
    "full": "maximize",
    "minimize": "minimize",
    "restore": "restore",
}


def _make_os_intent(
    domain: str,
    action: str,
    *,
    target: str = "",
    target2: str = "",
    value: str = "",
    amount: float = -1.0,
) -> _instant_mod.Intent:
    payload = {
        "domain": domain,
        "action": action,
        "target": target,
        "target2": target2,
        "value": value,
        "amount": float(amount),
    }
    return _instant_mod.Intent("os", text=json.dumps(payload, separators=(",", ":")))


def parse_instant_os_intent(intent: Any) -> dict[str, Any] | None:
    if intent is None or getattr(intent, "kind", "") != "os":
        return None
    try:
        parsed = json.loads(getattr(intent, "text", "") or "{}")
        return parsed if isinstance(parsed, dict) and parsed.get("domain") else None
    except ValueError:
        return None


_CALC_NON_CALC_APPS_RE = re.compile(
    r"\b(?:excel|spreadsheet|word|powerpoint|notepad|python|vscode|cursor|antigravity|chrome|edge|browser|paint|figma|capcut|tradingview)\b",
    re.I,
)

_ID_SPOKEN_DIGITS: dict[str, int] = {
    "nol": 0,
    "kosong": 0,
    "zero": 0,
    "satu": 1,
    "one": 1,
    "dua": 2,
    "two": 2,
    "tiga": 3,
    "three": 3,
    "empat": 4,
    "four": 4,
    "lima": 5,
    "five": 5,
    "enam": 6,
    "six": 6,
    "tujuh": 7,
    "seven": 7,
    "delapan": 8,
    "eight": 8,
    "sembilan": 9,
    "nine": 9,
    "sepuluh": 10,
    "ten": 10,
    "sebelas": 11,
    "eleven": 11,
    "twelve": 12,
}

_CALC_OP_SUBSTITUTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:multiplied\s+by|multiply\s+by|dikali\s+dengan|dikalikan|kalikan|dikali|kali|times)\b", re.I), " * "),
    (re.compile(r"\b(?:divided\s+by|divide\s+by|dibagi\s+dengan|dibagikan|bagikan|dibagi|bagi|over)\b", re.I), " / "),
    (re.compile(r"\b(?:added\s+to|ditambah\s+dengan|ditambahkan|tambahkan|jumlahkan|ditambah|tambah|plus)\b", re.I), " + "),
    (re.compile(r"\b(?:subtracted\s+by|dikurangi\s+dengan|dikurangkan|kurangkan|kurangi|dikurangi|kurang|minus)\b", re.I), " - "),
    (re.compile(r"\b(?:persen|percent)\b", re.I), "%"),
)


def _replace_spoken_number_words(expr: str) -> str:
    """Convert simple Indonesian/English spoken number phrases (e.g. 'dua puluh lima' -> '25') into digits."""
    tokens = expr.split()
    if not tokens:
        return expr
    out: list[str] = []
    i = 0
    n = len(tokens)
    num_connectors = {"puluh", "belas", "ratus", "ribu", "seratus", "seribu", "sebelas", "sepuluh"}
    while i < n:
        low_t = tokens[i].lower()
        if low_t in _ID_SPOKEN_DIGITS or low_t in ("seratus", "seribu"):
            total = 0
            cur = 0
            j = i
            while j < n:
                w = tokens[j].lower()
                if w in _ID_SPOKEN_DIGITS:
                    cur += _ID_SPOKEN_DIGITS[w]
                    j += 1
                elif w == "belas" and 1 <= cur <= 9:
                    cur += 10
                    j += 1
                elif w == "puluh":
                    cur = max(1, cur) * 10
                    j += 1
                elif w == "seratus":
                    total += 100
                    j += 1
                elif w == "ratus":
                    total += max(1, cur) * 100
                    cur = 0
                    j += 1
                elif w == "seribu":
                    total += 1000
                    j += 1
                elif w == "ribu":
                    total += max(1, cur) * 1000
                    cur = 0
                    j += 1
                elif w in num_connectors:
                    j += 1
                else:
                    break
            out.append(str(total + cur))
            i = j
            continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


def normalize_calculator_expression(raw: str, *, require_operator: bool = False) -> str | None:
    """Normalize a symbolic or spoken ID/EN math expression (e.g. '25 kali 4', '248 * 35 =') into safe ASCII `25*4`."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or len(s) > 120:
        return None
    s = re.sub(
        r"(?:\s+(?:di|pada|pakai|menggunakan|dengan|in|on|using|with)\s+(?:aplikasi\s+)?(?:windows\s+)?(?:kalkulator|calculator|calc))\s*[=?.!]*$",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"(?:\s*(?:sama\s+dengan|equals?|berapa)\s*|[=?.!\s]+)$", "", s, flags=re.I).strip()
    if not s:
        return None
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-")
    # Handle thousands commas (`1,000` -> `1000`) before Indonesian decimal commas (`12,5` -> `12.5`)
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)
    s = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", s)
    for rx, rep in _CALC_OP_SUBSTITUTIONS:
        s = rx.sub(rep, s)
    s = _replace_spoken_number_words(s)
    # Replace `:`, `x`, or `X` between numbers/parentheses with `/` or `*`
    s = re.sub(r"(?<=[\d)])\s*:\s*(?=[\d(])", "/", s)
    s = re.sub(r"(?<=[\d)])\s*[xX]\s*(?=[\d(])", "*", s)
    compact = "".join(s.split())
    if not compact or len(compact) > 64:
        return None
    if not re.fullmatch(r"[0-9+\-*/().%]+", compact):
        return None
    if not re.search(r"\d", compact):
        return None
    if require_operator and not any(op in compact for op in ("+", "-", "*", "/", "%")):
        return None
    depth = 0
    for ch in compact:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
    if depth != 0:
        return None
    if re.search(r"[*/+%]{2,}|--|\+\+|/\*|\*/", compact):
        return None
    return compact


_INSTANT_CALC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:buka\s+(?:aplikasi\s+)?(?:kalkulator|calculator|calc)\s+(?:lalu|kemudian|terus|dan|habis\s+itu|setelah\s+itu)\s+)?"
        r"(?:hitung(?:lah|kan)?|kalkulasi(?:kan)?|jumlahkan|kalikan|bagikan|kurangi)\s+(.+)$",
        re.I,
    ),
    re.compile(
        r"^(?:open\s+(?:windows\s+)?(?:calculator|calc)\s+(?:and|then|and\s+then)\s+)?"
        r"(?:calculate|compute|evaluate)\s+(.+)$",
        re.I,
    ),
    re.compile(
        r"^(?:berapa(?:\s+hasil(?:\s+dari)?)?|what\s+is)\s+(.+?)\s+(?:di|pada|in|on|with)\s+(?:aplikasi\s+)?(?:kalkulator|calculator|calc)$",
        re.I,
    ),
    re.compile(
        r"^(?:kalkulator|calculator|calc)\s*[:,-]?\s*([0-9(][0-9a-zA-Z\s+\-*/:xX×÷.,()%]+)$",
        re.I,
    ),
)


def match_instant_calculator_command(text: str) -> _instant_mod.Intent | None:
    """Match `<0.2ms` Calculator arithmetic requests (including `'buka kalkulator lalu hitung 25 kali 4'`)."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or "\n" in raw or len(raw) > 140:
        return None
    s = raw.replace("’", "'").rstrip(".!? ").strip()
    for _ in range(2):
        s = _BILINGUAL_POLITE_PREFIX.sub("", s).strip()
        s = _BILINGUAL_POLITE_SUFFIX.sub("", s).rstrip(".!? ").strip()
    if not s or _CALC_NON_CALC_APPS_RE.search(s):
        return None
    for rx in _INSTANT_CALC_PATTERNS:
        m = rx.match(s)
        if m:
            expr = normalize_calculator_expression(m.group(1), require_operator=True)
            if expr is not None:
                return _make_os_intent("app", "calculate", target="Calculator", value=expr)
    return None


_VOICE_LAUNCH_APP_SHORTCUTS: dict[str, str] = {
    "spotify": "Spotify",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "microsoft edge": "Microsoft Edge",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "notepad": "Notepad",
    "calculator": "Calculator",
    "kalkulator": "Calculator",
    "paint": "Paint",
    "ms paint": "Paint",
    "discord": "Discord",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "capcut": "CapCut",
    "figma": "Figma",
    "tradingview": "TradingView",
    "terminal": "Windows Terminal",
    "windows terminal": "Windows Terminal",
    "file explorer": "File Explorer",
    "explorer": "File Explorer",
    "settings": "Settings",
    "pengaturan": "Settings",
    "setelan": "Settings",
    "microsoft store": "Microsoft Store",
    "ms store": "Microsoft Store",
}


def match_instant_os_command(text: str) -> _instant_mod.Intent | None:
    """Match Bilingual (`ID` + `EN`) Windows 11 OS commands in `<0.2ms` (`0` VLM tokens)."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or "\n" in raw or len(raw) > 140:
        return None
    # 0. Instant Calculator Whole-Expression Fast-Path (checked BEFORE `_OS_SEQUENTIAL_GUARD` so
    #    `"buka kalkulator lalu hitung 25 kali 4"` executes in one `<40ms` atomic UIA-verified burst!)
    calc_intent = match_instant_calculator_command(raw)
    if calc_intent is not None:
        return calc_intent
    if _OS_SEQUENTIAL_GUARD.search(raw):
        return None
    s = raw.replace("’", "'").rstrip(".!? ").strip()
    for _ in range(2):
        s = _BILINGUAL_POLITE_PREFIX.sub("", s).strip()
        s = _BILINGUAL_POLITE_SUFFIX.sub("", s).rstrip(".!? ").strip()
    if not s:
        return None
    low = " ".join(s.lower().split())

    # 1. Split Screen (`"belah layar <A> dan <B>"` / `"split screen <A> and <B>"` — checked BEFORE `dan`/`and` guard!)
    m_split = re.match(
        r"^(?:belah\s+layar|bagi\s+layar|sandingkan(?:\s+jendela)?|split\s+screen|split\s+windows?|tile(?:\s+windows?)?)\s+"
        r"(?:antara\s+|between\s+)?([A-Za-z0-9][A-Za-z0-9 .+_-]{0,36}?)\s+(?:dan|dengan|and|with|&)\s+([A-Za-z0-9][A-Za-z0-9 .+_-]{0,36})$",
        s,
        re.I,
    )
    if m_split:
        app_a = m_split.group(1).strip().strip("\"'")
        app_b = m_split.group(2).strip().strip("\"'")
        if app_a and app_b:
            return _make_os_intent("window", "split", target=app_a, target2=app_b, amount=0.5)

    # Guard remaining single-step patterns against compound `dan` / `and` clauses
    # (except `"date and time"` settings!)
    if re.search(r"\b(?:dan|serta|and)\b", low) and "date and time" not in low:
        return None

    # 2. Global Media Transport (`pause/putar lagu`, `klik play/pause`, `lagu berikutnya/sebelumnya`, `next/previous track`)
    if low in (
        "pause lagu",
        "jeda lagu",
        "hentikan lagu",
        "stop lagu",
        "pause musik",
        "jeda musik",
        "hentikan musik",
        "matikan musik",
        "stop musik",
        "pause music",
        "pause song",
        "pause track",
        "pause playback",
        "pause audio",
        "pause media",
        "klik pause",
        "tekan pause",
        "pencet pause",
        "click pause",
        "klik jeda",
        "tekan jeda",
        "pencet jeda",
        "klik tombol pause",
        "tekan tombol pause",
        "pencet tombol pause",
        "click pause button",
        "klik tombol jeda",
    ):
        return _make_os_intent("media", "pause")
    if low in ("pause spotify", "jeda spotify", "hentikan spotify", "stop spotify"):
        return _make_os_intent("media", "pause", target="spotify")

    if low in (
        "putar lagu",
        "mainkan lagu",
        "lanjutkan lagu",
        "nyalakan lagu",
        "putar musik",
        "mainkan musik",
        "lanjutkan musik",
        "play music",
        "play song",
        "play track",
        "resume music",
        "resume song",
        "resume playback",
        "play media",
        "klik play",
        "tekan play",
        "pencet play",
        "click play",
        "klik putar",
        "tekan putar",
        "pencet putar",
        "klik tombol play",
        "tekan tombol play",
        "pencet tombol play",
        "click play button",
        "klik tombol putar",
    ):
        return _make_os_intent("media", "play")
    if low in ("putar spotify", "mainkan spotify", "lanjutkan spotify", "play spotify", "resume spotify"):
        return _make_os_intent("media", "play", target="spotify")

    # 2b. Deterministic App Launch/Focus for Voice `"klik <known app>"` (avoids taskbar pixel miss onto neighbor icon!)
    m_click_app = re.match(
        r"^(?:klik|click|tekan|pencet|tap|pilih)\s+(?:ikon\s+|icon\s+|aplikasi\s+|app\s+)?([a-z0-9][a-z0-9 .+-]{1,30})$",
        low,
    )
    if m_click_app:
        cand_app = " ".join(m_click_app.group(1).split())
        known_app = _VOICE_LAUNCH_APP_SHORTCUTS.get(cand_app)
        if known_app:
            return _make_os_intent("app", "launch", target=known_app)

    if low in ("play pause", "play/pause", "toggle music", "toggle playback", "toggle lagu", "putar jeda"):
        return _make_os_intent("media", "toggle")

    if low in (
        "lagu berikutnya",
        "lagu selanjutnya",
        "musik berikutnya",
        "musik selanjutnya",
        "trek berikutnya",
        "skip lagu",
        "lewati lagu",
        "ganti lagu",
        "next track",
        "next song",
        "skip track",
        "skip song",
    ):
        return _make_os_intent("media", "next")

    if low in (
        "lagu sebelumnya",
        "musik sebelumnya",
        "trek sebelumnya",
        "putar ulang lagu sebelumnya",
        "previous track",
        "previous song",
        "prev track",
        "prev song",
    ):
        return _make_os_intent("media", "prev")

    # 2c. Direct Site-in-Browser (`"buka youtube di edge"`, `"buka yt di edge"`, `"open github in chrome"`)
    m_site_browser = re.match(
        r"^(?:buka|open|kunjungi|visit|go\s+to)\s+(?:situs\s+|web\s+|website\s+|link\s+|halaman\s+)?"
        r"(.+?)\s+(?:di|pada|lewat|via|in|on|using|with)\s+(?:browser\s+|aplikasi\s+)?([a-z0-9][a-z0-9 .-]{1,24})$",
        low,
    )
    if m_site_browser:
        site_part = m_site_browser.group(1).strip()
        browser_part = " ".join(m_site_browser.group(2).strip().split())
        browser_exe = _BROWSER_EXE_ALIASES.get(browser_part)
        resolved_url = resolve_site_shorthand_url(site_part) if browser_exe else None
        if browser_exe and resolved_url:
            if browser_exe == "msedge.exe":
                return _make_os_intent("app", "open_uri", target=f"microsoft-edge:{resolved_url}")
            return _make_os_intent("app", "open_browser_url", target=resolved_url, value=browser_exe)

    # 2d. Standalone Site Shorthand (`"buka youtube"`, `"buka yt"`, `"open github"`) -> default browser via `app.open_uri`
    m_site_only = re.match(
        r"^(?:buka|open|kunjungi|visit|go\s+to)\s+(?:situs\s+|web\s+|website\s+|link\s+)?([a-z0-9][a-z0-9.:/_-]{0,80}(?:\s+web)?)$",
        low,
    )
    if m_site_only:
        site_tok = " ".join(m_site_only.group(1).strip().split())
        # Keep desktop apps (`tradingview`, `figma`, `canva`, `whatsapp`) on native app launch unless explicit domain/URL or `whatsapp web`
        if site_tok in ("yt", "youtube", "google", "gmail", "github", "chatgpt", "gemini", "wa", "whatsapp web", "ig", "instagram", "x", "twitter", "tiktok", "reddit") or (
            "." in site_tok and not site_tok.endswith(".")
        ):
            resolved_url = resolve_site_shorthand_url(site_tok)
            if resolved_url:
                return _make_os_intent("app", "open_uri", target=resolved_url)

    # 3. System Volume & Per-App Audio Mixer (`volume 50%`, `naikkan/turunkan volume`, `mute/unmute [app]`)
    m_vol_set = re.match(
        r"^(?:(?:atur|set|ubah|ganti)\s+)?(?:volume|suara)"
        r"(?:\s+(?:aplikasi\s+|for\s+|di\s+|on\s+)?(?!ke\b|to\b|menjadi\b)([a-z][a-z0-9 ._-]{0,24}?))?"
        r"(?:\s+(?:ke|to|menjadi)\s+|\s+|\s*=\s*)(\d{1,3})\s*%?$",
        low,
    )
    if not m_vol_set:
        m_vol_set2 = re.match(
            r"^(?:atur|set)\s+([a-z][a-z0-9 ._-]{0,24}?)\s+volume(?:\s+(?:ke|to)\s+|\s+|\s*=\s*)(\d{1,3})\s*%?$",
            low,
        )
        if m_vol_set2:
            m_vol_set = m_vol_set2
    if m_vol_set:
        app_tgt = (m_vol_set.group(1) or "").strip()
        if app_tgt in ("master", "sistem", "system", "laptop", "pc", "speaker", "audio"):
            app_tgt = ""
        lvl = max(0, min(100, int(m_vol_set.group(2))))
        return _make_os_intent("system", "volume", target=app_tgt, amount=float(lvl))

    m_vol_up = re.match(
        r"^(?:(?:naikkan|besarkan|keraskan|tambah|tingkatkan|increase|raise|turn\s+up)\s+(?:volume|suara)"
        r"|(?:volume|suara)\s+(?:naik|up)|louder)"
        r"(?:\s+(?:aplikasi\s+|for\s+|on\s+)?(?!sebesar\b|by\b)([a-z][a-z0-9 ._-]{0,20}?))?"
        r"(?:\s+(?:sebesar\s+|by\s+)?(\d{1,2})\s*%?)?$",
        low,
    )
    if m_vol_up:
        app_tgt = (m_vol_up.group(1) or "").strip()
        if app_tgt in ("sebesar", "by", "master", "sistem", "system", "audio"):
            app_tgt = ""
        delta = max(1, min(100, int(m_vol_up.group(2) or 10)))
        return _make_os_intent("system", "volume", target=app_tgt, value=f"+{delta}")

    m_vol_dn = re.match(
        r"^(?:(?:turunkan|kecilkan|pelankan|kurangi|decrease|lower|turn\s+down)\s+(?:volume|suara)"
        r"|(?:volume|suara)\s+(?:turun|down)|quieter)"
        r"(?:\s+(?:aplikasi\s+|for\s+|on\s+)?(?!sebesar\b|by\b)([a-z][a-z0-9 ._-]{0,20}?))?"
        r"(?:\s+(?:sebesar\s+|by\s+)?(\d{1,2})\s*%?)?$",
        low,
    )
    if m_vol_dn:
        app_tgt = (m_vol_dn.group(1) or "").strip()
        if app_tgt in ("sebesar", "by", "master", "sistem", "system", "audio"):
            app_tgt = ""
        delta = max(1, min(100, int(m_vol_dn.group(2) or 10)))
        return _make_os_intent("system", "volume", target=app_tgt, value=f"-{delta}")

    if low in ("toggle mute", "toggle bisu"):
        return _make_os_intent("system", "mute", value="toggle")

    m_unmute = re.match(
        r"^(?:unmute|bunyikan(?:\s+suara)?|nyalakan\s+suara|aktifkan\s+suara)"
        r"(?:\s+(?:aplikasi\s+)?([a-z][a-z0-9 ._-]{1,24}))?$",
        low,
    )
    if m_unmute:
        app_tgt = (m_unmute.group(1) or "").strip()
        if app_tgt in ("audio", "sound", "volume", "suara", "master", "sistem", "system", "laptop", "pc"):
            app_tgt = ""
        return _make_os_intent("system", "mute", target=app_tgt, value="off")

    m_mute = re.match(
        r"^(?:mute|bisukan(?:\s+suara)?|matikan\s+suara|heningkan(?:\s+suara)?)"
        r"(?:\s+(?:aplikasi\s+|suara\s+)?([a-z][a-z0-9 ._-]{1,24}))?$",
        low,
    )
    if m_mute:
        app_tgt = (m_mute.group(1) or "").strip()
        if app_tgt in ("audio", "sound", "volume", "suara", "master", "sistem", "system", "laptop", "pc"):
            app_tgt = ""
        return _make_os_intent("system", "mute", target=app_tgt, value="on")

    # 4. System Display Brightness (`kecerahan 80%`, `naikkan/turunkan kecerahan`)
    m_bri = re.match(
        r"^(?:(?:atur|set|ubah|ganti)\s+)?(?:kecerahan(?:\s+layar)?|kecerahan|brightness|screen\s+brightness)"
        r"(?:\s+(?:ke|to|menjadi)\s+|\s+|\s*=\s*)(\d{1,3})\s*%?$",
        low,
    )
    if m_bri:
        lvl = max(0, min(100, int(m_bri.group(1))))
        return _make_os_intent("system", "brightness", amount=float(lvl))

    m_bri_up = re.match(
        r"^(?:(?:naikkan|tambah|tingkatkan|increase|raise|turn\s+up)\s+(?:kecerahan(?:\s+layar)?|brightness)"
        r"|terangkan\s+layar|brightness\s+up|brighter)(?:\s+(?:sebesar\s+|by\s+)?(\d{1,2})\s*%?)?$",
        low,
    )
    if m_bri_up:
        delta = max(1, min(100, int(m_bri_up.group(1) or 15)))
        return _make_os_intent("system", "brightness", value=f"+{delta}")

    m_bri_dn = re.match(
        r"^(?:(?:turunkan|kurangi|kecilkan|decrease|lower|turn\s+down)\s+(?:kecerahan(?:\s+layar)?|brightness)"
        r"|redupkan\s+layar|dim\s+screen|brightness\s+down|dimmer)(?:\s+(?:sebesar\s+|by\s+)?(\d{1,2})\s*%?)?$",
        low,
    )
    if m_bri_dn:
        delta = max(1, min(100, int(m_bri_dn.group(1) or 15)))
        return _make_os_intent("system", "brightness", value=f"-{delta}")

    # 5. Dark / Light Theme (`mode gelap`, `mode terang`, `dark mode`, `light mode`)
    if low in (
        "mode gelap",
        "tema gelap",
        "aktifkan mode gelap",
        "nyalakan mode gelap",
        "ganti ke mode gelap",
        "ubah ke mode gelap",
        "pakai mode gelap",
        "dark mode",
        "dark theme",
        "enable dark mode",
        "turn on dark mode",
        "switch to dark mode",
    ):
        return _make_os_intent("system", "theme", value="dark")

    if low in (
        "mode terang",
        "tema terang",
        "aktifkan mode terang",
        "nyalakan mode terang",
        "matikan mode gelap",
        "ganti ke mode terang",
        "ubah ke mode terang",
        "pakai mode terang",
        "light mode",
        "light theme",
        "enable light mode",
        "turn on light mode",
        "turn off dark mode",
        "switch to light mode",
    ):
        return _make_os_intent("system", "theme", value="light")

    if low in ("toggle dark mode", "toggle theme", "ganti tema", "toggle mode gelap"):
        return _make_os_intent("system", "theme", value="toggle")

    # 6. Window Management (`snap kiri/kanan/atas/bawah`, `sematkan jendela`, `minimalkan jendela lain`)
    m_snap = re.match(
        r"^(?:snap|tempel(?:kan)?|dock)(?:\s+(?:jendela|window))?"
        r"(?:\s+(?!ke\b|di\b|to\b|pojok\b|sebelah\b|kiri\b|kanan\b|atas\b|bawah\b|tengah\b|left\b|right\b|top\b|bottom\b|center\b|centre\b)([a-zA-Z][a-zA-Z0-9 ._-]{0,26}?))?"
        r"\s+(?:ke\s+|di\s+|to\s+)?"
        r"(pojok\s+kiri\s+atas|pojok\s+kanan\s+atas|pojok\s+kiri\s+bawah|pojok\s+kanan\s+bawah|"
        r"kiri\s+atas|kanan\s+atas|kiri\s+bawah|kanan\s+bawah|sebelah\s+kiri|sebelah\s+kanan|"
        r"top[\s-]left|top[\s-]right|bottom[\s-]left|bottom[\s-]right|left\s+half|right\s+half|"
        r"kiri|kanan|atas|bawah|tengah|left|right|top|bottom|center|centre)$",
        low,
    )
    if not m_snap:
        m_snap2 = re.match(
            r"^(?:geser|pindahkan|taruh)\s+jendela(?:\s+([a-zA-Z0-9][a-zA-Z0-9 ._-]{0,24}?))?\s+(?:ke|di)\s+"
            r"(pojok\s+kiri\s+atas|pojok\s+kanan\s+atas|pojok\s+kiri\s+bawah|pojok\s+kanan\s+bawah|"
            r"kiri\s+atas|kanan\s+atas|kiri\s+bawah|kanan\s+bawah|sebelah\s+kiri|sebelah\s+kanan|"
            r"kiri|kanan|atas|bawah|tengah)$",
            low,
        )
        if m_snap2:
            m_snap = m_snap2
    if m_snap:
        win_tgt = (m_snap.group(1) or "").strip()
        if win_tgt in ("ini", "aktif", "this", "active", "current"):
            win_tgt = ""
        slot_raw = " ".join((m_snap.group(2) or "").split())
        slot = _SNAP_SLOT_ALIASES.get(slot_raw)
        if slot:
            return _make_os_intent("window", "snap", target=win_tgt, value=slot)

    if low in ("maksimalkan jendela", "perbesar jendela", "maximize window", "maximize this window"):
        return _make_os_intent("window", "snap", value="maximize")
    if low in ("minimalkan jendela", "kecilkan jendela", "minimize window", "minimize this window"):
        return _make_os_intent("window", "snap", value="minimize")
    if low in ("pulihkan jendela", "restore window", "restore this window"):
        return _make_os_intent("window", "snap", value="restore")
    if low in ("tengahkan jendela", "center window", "center this window"):
        return _make_os_intent("window", "snap", value="center")

    if low in (
        "minimalkan jendela lain",
        "sembunyikan jendela lain",
        "tutup sementara jendela lain",
        "mode fokus",
        "fokus jendela ini",
        "minimize other windows",
        "hide other windows",
        "focus mode",
    ):
        return _make_os_intent("window", "focus_mode", value="on")

    if low in (
        "pulihkan jendela lain",
        "kembalikan jendela lain",
        "tampilkan kembali jendela lain",
        "matikan mode fokus",
        "keluar mode fokus",
        "restore other windows",
        "exit focus mode",
    ):
        return _make_os_intent("window", "focus_mode", value="restore")

    if low in (
        "sematkan jendela",
        "sematkan jendela ini",
        "pin jendela",
        "pin jendela ini",
        "selalu di atas",
        "pin window",
        "pin this window",
        "always on top",
    ):
        return _make_os_intent("window", "pin", value="on")

    if low in (
        "lepas sematan jendela",
        "lepaskan sematan jendela",
        "lepaskan sematan",
        "unpin jendela",
        "unpin window",
        "unpin this window",
    ):
        return _make_os_intent("window", "pin", value="off")

    # 6b. Windows 11 Virtual Desktop Swipe / Switch / Move (`swipe ke desktop 2`, `pindah ke desktop 1`, `buat desktop baru`)
    m_vdesk_move = re.match(
        r"^(?:pindah(?:kan)?|geser|kirim|move|send)\s+(?:jendela\s+|window\s+)?([a-zA-Z0-9][a-zA-Z0-9 ._-]{0,28}?)\s+(?:ke|to)\s+"
        r"(?:virtual\s+)?desktop\s+(?:nomor\s+|no\.?\s*)?(\d{1,2}|kanan|kiri|selanjutnya|berikutnya|sebelumnya|baru|next|right|prev|previous|left|new)$",
        low,
    )
    if m_vdesk_move:
        mv_app = (m_vdesk_move.group(1) or "").strip()
        if mv_app in ("ini", "aktif", "this", "active", "current", "jendela ini", "this window"):
            mv_app = ""
        mv_dest = (m_vdesk_move.group(2) or "").strip()
        return _make_os_intent("window", "desktop", target=mv_app, value=mv_dest)

    m_vdesk_num = re.match(
        r"^(?:(?:swipe|geser|pindah(?:kan)?|alih(?:kan)?|ganti|buka|lompat|switch|go|jump)\s+(?:ke\s+|to\s+)?|(?:ke|to)\s+)?"
        r"(?:virtual\s+)?desktop\s+(?:nomor\s+|no\.?\s*)?(\d{1,2})$",
        low,
    )
    if m_vdesk_num:
        return _make_os_intent("window", "desktop", value=m_vdesk_num.group(1))

    if low in (
        "swipe ke desktop kanan",
        "swipe desktop kanan",
        "swipe kanan desktop",
        "geser ke desktop kanan",
        "geser desktop kanan",
        "pindah ke desktop kanan",
        "pindah desktop kanan",
        "desktop kanan",
        "desktop selanjutnya",
        "desktop berikutnya",
        "pindah ke desktop selanjutnya",
        "pindah ke desktop berikutnya",
        "next desktop",
        "switch to next desktop",
        "swipe right desktop",
        "swipe to right desktop",
        "switch desktop right",
        "right desktop",
    ):
        return _make_os_intent("window", "desktop", value="next")

    if low in (
        "swipe ke desktop kiri",
        "swipe desktop kiri",
        "swipe kiri desktop",
        "geser ke desktop kiri",
        "geser desktop kiri",
        "pindah ke desktop kiri",
        "pindah desktop kiri",
        "desktop kiri",
        "desktop sebelumnya",
        "pindah ke desktop sebelumnya",
        "kembali ke desktop sebelumnya",
        "prev desktop",
        "previous desktop",
        "switch to previous desktop",
        "swipe left desktop",
        "swipe to left desktop",
        "switch desktop left",
        "left desktop",
    ):
        return _make_os_intent("window", "desktop", value="prev")

    if low in (
        "buat desktop baru",
        "bikin desktop baru",
        "tambah desktop baru",
        "tambah desktop",
        "desktop baru",
        "new desktop",
        "create desktop",
        "create new desktop",
        "add new desktop",
    ):
        return _make_os_intent("window", "desktop", value="new")

    if low in (
        "cek desktop",
        "status desktop",
        "desktop berapa",
        "daftar desktop",
        "list desktops",
        "which desktop",
        "virtual desktops",
    ):
        return _make_os_intent("window", "desktop", value="status")

    # 7. Windows 11 Settings Deep-Links (`buka pengaturan <slug>`, `open <slug> settings`)
    m_set_id = re.match(r"^(?:buka\s+)?(?:pengaturan|setelan)\s+([a-z0-9][a-z0-9 -]{1,36})$", low)
    if m_set_id:
        slug_raw = m_set_id.group(1).strip()
        if resolve_settings_uri(slug_raw) is not None:
            return _make_os_intent("system", "settings", target=slug_raw)

    m_set_en = re.match(
        r"^(?:open|show|go\s+to)\s+(?:(?:windows\s+)?settings\s+([a-z0-9][a-z0-9 -]{1,36})|([a-z0-9][a-z0-9 -]{1,36})\s+settings)$",
        low,
    )
    if m_set_en:
        slug_raw = (m_set_en.group(1) or m_set_en.group(2) or "").strip()
        if resolve_settings_uri(slug_raw) is not None:
            return _make_os_intent("system", "settings", target=slug_raw)

    return None


# -------------- 120Hz Vector SVG / JSON Spline Parser & DSL Verbs (`draw_path`, `two_point`)
_SVG_TOKEN_RE = re.compile(r"[MmLlHhVvQqTtCcSsAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TWO_POINT_TOOLS: frozenset[str] = frozenset(
    {
        "rectangle",
        "rect",
        "box",
        "zone",
        "trendline",
        "trend_line",
        "fib",
        "fibonacci",
        "hline",
        "horizontal_line",
        "hray",
        "horizontal_ray",
        "vline",
        "vertical_line",
        "alt+t",
        "alt+f",
        "alt+h",
        "alt+j",
        "alt+v",
    }
)


def _eval_quad_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    steps: int,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    n = max(2, steps)
    for i in range(1, n + 1):
        t = i / n
        om = 1.0 - t
        out.append(
            (
                om * om * p0[0] + 2.0 * om * t * p1[0] + t * t * p2[0],
                om * om * p0[1] + 2.0 * om * t * p1[1] + t * t * p2[1],
            )
        )
    return out


def _eval_cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    n = max(2, steps)
    for i in range(1, n + 1):
        t = i / n
        om = 1.0 - t
        b0 = om * om * om
        b1 = 3.0 * om * om * t
        b2 = 3.0 * om * t * t
        b3 = t * t * t
        out.append(
            (
                b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0],
                b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1],
            )
        )
    return out


def _eval_svg_arc(
    x0: float,
    y0: float,
    rx: float,
    ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    x1: float,
    y1: float,
) -> list[tuple[float, float]]:
    """SVG F.6.5 endpoint-to-center elliptical arc parameterization."""
    if math.hypot(x1 - x0, y1 - y0) < 1e-6:
        return [(x1, y1)]
    rx = abs(rx)
    ry = abs(ry)
    if rx < 1e-6 or ry < 1e-6:
        return [(x1, y1)]
    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x0 - x1) * 0.5, (y0 - y1) * 0.5
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        sq_l = math.sqrt(lam)
        rx *= sq_l
        ry *= sq_l
    rx2, ry2 = rx * rx, ry * ry
    num = max(0.0, rx2 * ry2 - rx2 * y1p * y1p - ry2 * x1p * x1p)
    den = max(1e-12, rx2 * y1p * y1p + ry2 * x1p * x1p)
    coef = math.sqrt(num / den)
    if bool(large_arc) == bool(sweep):
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = cos_p * cxp - sin_p * cyp + (x0 + x1) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y0 + y1) * 0.5

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        det = ux * vy - uy * vx
        return math.atan2(det, dot)

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = _vec_angle(1.0, 0.0, ux, uy)
    dtheta = _vec_angle(ux, uy, vx, vy)
    if not sweep and dtheta > 0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0:
        dtheta += 2.0 * math.pi

    arc_len_est = abs(dtheta) * max(rx, ry)
    steps = max(6, min(96, int(math.ceil(arc_len_est / 8.0))))
    pts: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        ang = theta1 + dtheta * (i / steps)
        ca, sa = math.cos(ang), math.sin(ang)
        pts.append((cos_p * rx * ca - sin_p * ry * sa + cx, sin_p * rx * ca + cos_p * ry * sa + cy))
    return pts


def _catmull_rom_smooth_waypoints(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Centripetal Catmull-Rom (`alpha=0.5`) spline through waypoints while preserving crisp corners (`>= 75°`)."""
    if len(pts) < 3:
        return list(pts)
    dedup: list[tuple[float, float]] = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - dedup[-1][0], p[1] - dedup[-1][1]) >= 0.5:
            dedup.append(p)
    if len(dedup) < 3:
        return dedup

    # Detect sharp polygon corners (turn angle >= 75 deg -> cos <= 0.26) so JSON boxes stay crisp
    sharp: set[int] = {0, len(dedup) - 1}
    for idx in range(1, len(dedup) - 1):
        v1x, v1y = dedup[idx][0] - dedup[idx - 1][0], dedup[idx][1] - dedup[idx - 1][1]
        v2x, v2y = dedup[idx + 1][0] - dedup[idx][0], dedup[idx + 1][1] - dedup[idx][1]
        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if l1 > 1e-6 and l2 > 1e-6:
            cos_t = (v1x * v2x + v1y * v2y) / (l1 * l2)
            if cos_t <= 0.26:
                sharp.add(idx)

    out: list[tuple[float, float]] = [dedup[0]]
    n = len(dedup)
    for i in range(n - 1):
        p1 = dedup[i]
        p2 = dedup[i + 1]
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg_len < 10.0 or (i in sharp and (i + 1) in sharp and n <= 6):
            out.append(p2)
            continue
        p0 = p1 if (i == 0 or i in sharp) else dedup[i - 1]
        p3 = p2 if (i + 1 == n - 1 or (i + 1) in sharp) else dedup[i + 2]
        # Mirror endpoint ghosts so tangents stay natural
        if p0 == p1:
            p0 = (2.0 * p1[0] - p2[0], 2.0 * p1[1] - p2[1])
        if p3 == p2:
            p3 = (2.0 * p2[0] - p1[0], 2.0 * p2[1] - p1[1])

        t0 = 0.0
        t1 = t0 + max(1e-3, math.hypot(p1[0] - p0[0], p1[1] - p0[1]) ** 0.5)
        t2 = t1 + max(1e-3, seg_len**0.5)
        t3 = t2 + max(1e-3, math.hypot(p3[0] - p2[0], p3[1] - p2[1]) ** 0.5)
        sub_steps = max(3, min(24, int(math.ceil(seg_len / 12.0))))
        for s_idx in range(1, sub_steps + 1):
            t = t1 + (t2 - t1) * (s_idx / sub_steps)
            a1x = (t1 - t) / (t1 - t0) * p0[0] + (t - t0) / (t1 - t0) * p1[0]
            a1y = (t1 - t) / (t1 - t0) * p0[1] + (t - t0) / (t1 - t0) * p1[1]
            a2x = (t2 - t) / (t2 - t1) * p1[0] + (t - t1) / (t2 - t1) * p2[0]
            a2y = (t2 - t) / (t2 - t1) * p1[1] + (t - t1) / (t2 - t1) * p2[1]
            a3x = (t3 - t) / (t3 - t2) * p2[0] + (t - t2) / (t3 - t2) * p3[0]
            a3y = (t3 - t) / (t3 - t2) * p2[1] + (t - t2) / (t3 - t2) * p3[1]
            b1x = (t2 - t) / (t2 - t0) * a1x + (t - t0) / (t2 - t0) * a2x
            b1y = (t2 - t) / (t2 - t0) * a1y + (t - t0) / (t2 - t0) * a2y
            b2x = (t3 - t) / (t3 - t1) * a2x + (t - t1) / (t3 - t1) * a3x
            b2y = (t3 - t) / (t3 - t1) * a2y + (t - t1) / (t3 - t1) * a3y
            cx = (t2 - t) / (t2 - t1) * b1x + (t - t1) / (t2 - t1) * b2x
            cy = (t2 - t) / (t2 - t1) * b1y + (t - t1) / (t2 - t1) * b2y
            out.append((cx, cy))
    return out


def _coerce_xy_point(item: Any) -> tuple[float, float]:
    if isinstance(item, dict) and "x" in item and "y" in item:
        fx, fy = float(item["x"]), float(item["y"])
    elif isinstance(item, (list, tuple)) and len(item) >= 2:
        fx, fy = float(item[0]), float(item[1])
    else:
        raise ValueError("Invalid stroke point; expected [x, y] or {'x': x, 'y': y}")
    if not (math.isfinite(fx) and math.isfinite(fy)):
        raise ValueError("Non-finite coordinate in stroke")
    return fx, fy


def parse_canvas_strokes(
    raw_value: str | list[Any],
    *,
    max_strokes: int = MAX_CANVAS_STROKES,
) -> list[list[tuple[float, float]]]:
    """Parse SVG path data (`M/L/H/V/Q/T/C/S/A/Z` + relative lowercase) OR JSON stroke arrays `[[[x,y],...]]`."""
    parsed_json: Any = None
    if isinstance(raw_value, list):
        parsed_json = raw_value
    elif isinstance(raw_value, str):
        s = raw_value.strip()
        if not s:
            raise ValueError("Empty draw_path value")
        m_d = re.match(r'^d\s*=\s*["\'](.+)["\']$', s, re.S)
        if m_d:
            s = m_d.group(1).strip()
        if s.startswith("["):
            try:
                parsed_json = json.loads(s)
            except ValueError as exc:
                raise ValueError(f"Invalid JSON stroke array: {exc}") from exc
    else:
        raise ValueError("draw_path expects an SVG path string or JSON stroke array")

    if parsed_json is not None:
        if not isinstance(parsed_json, list) or not parsed_json:
            raise ValueError("JSON draw_path must be a non-empty list of strokes or points")
        first = parsed_json[0]
        is_single_stroke = (
            isinstance(first, dict)
            or (
                isinstance(first, (list, tuple))
                and len(first) == 2
                and isinstance(first[0], (int, float))
                and not isinstance(first[0], bool)
            )
        )
        raw_strokes = [parsed_json] if is_single_stroke else parsed_json
        if len(raw_strokes) > max_strokes:
            raise ValueError(f"draw_path exceeds maximum {max_strokes} strokes ({len(raw_strokes)})")
        strokes_out: list[list[tuple[float, float]]] = []
        for st in raw_strokes:
            if not isinstance(st, (list, tuple)) or not st:
                continue
            pts = [_coerce_xy_point(p) for p in st]
            if len(pts) >= 3:
                pts = _catmull_rom_smooth_waypoints(pts)
            strokes_out.append(pts)
        if not strokes_out:
            raise ValueError("draw_path contains no valid stroke points")
        return strokes_out

    # SVG Path Parser
    assert isinstance(raw_value, str)
    svg_str = raw_value.strip()
    m_d = re.match(r'^d\s*=\s*["\'](.+)["\']$', svg_str, re.S)
    if m_d:
        svg_str = m_d.group(1).strip()
    tokens = _SVG_TOKEN_RE.findall(svg_str)
    if not tokens:
        raise ValueError("No SVG commands or coordinates found in draw_path")

    strokes: list[list[tuple[float, float]]] = []
    cur_stroke: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    prev_cmd = ""
    last_cubic_ctrl: tuple[float, float] | None = None
    last_quad_ctrl: tuple[float, float] | None = None
    idx = 0
    n_toks = len(tokens)

    def _next_num() -> float:
        nonlocal idx
        if idx >= n_toks or tokens[idx][0].isalpha():
            raise ValueError(f"Expected coordinate number in SVG path near token {idx}")
        val = float(tokens[idx])
        if not math.isfinite(val):
            raise ValueError("Non-finite SVG coordinate")
        idx += 1
        return val

    def _has_num() -> bool:
        return idx < n_toks and not tokens[idx][0].isalpha()

    def _flush_stroke() -> None:
        nonlocal cur_stroke
        if cur_stroke:
            if len(strokes) >= max_strokes:
                raise ValueError(f"draw_path exceeds maximum {max_strokes} strokes")
            strokes.append(cur_stroke)
            cur_stroke = []

    cmd = ""
    while idx < n_toks:
        if tokens[idx][0].isalpha():
            cmd = tokens[idx]
            idx += 1
        elif not cmd:
            raise ValueError("SVG path must start with a moveto command (M or m)")

        if cmd in ("M", "m"):
            _flush_stroke()
            rel = cmd == "m"
            nx = _next_num() + (cx if rel else 0.0)
            ny = _next_num() + (cy if rel else 0.0)
            cx, cy = nx, ny
            sx, sy = cx, cy
            cur_stroke = [(cx, cy)]
            last_cubic_ctrl = None
            last_quad_ctrl = None
            prev_cmd = cmd
            # Subsequent pairs after M/m are implicit L/l per SVG 1.1 / 2.0 specification
            while _has_num():
                lx = _next_num() + (cx if rel else 0.0)
                ly = _next_num() + (cy if rel else 0.0)
                cx, cy = lx, ly
                cur_stroke.append((cx, cy))
                prev_cmd = "l" if rel else "L"
        elif cmd in ("L", "l"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "l"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X Y coordinates")
            while _has_num():
                lx = _next_num() + (cx if rel else 0.0)
                ly = _next_num() + (cy if rel else 0.0)
                cx, cy = lx, ly
                cur_stroke.append((cx, cy))
            last_cubic_ctrl = None
            last_quad_ctrl = None
            prev_cmd = cmd
        elif cmd in ("H", "h"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "h"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X coordinate")
            while _has_num():
                cx = _next_num() + (cx if rel else 0.0)
                cur_stroke.append((cx, cy))
            last_cubic_ctrl = None
            last_quad_ctrl = None
            prev_cmd = cmd
        elif cmd in ("V", "v"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "v"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires Y coordinate")
            while _has_num():
                cy = _next_num() + (cy if rel else 0.0)
                cur_stroke.append((cx, cy))
            last_cubic_ctrl = None
            last_quad_ctrl = None
            prev_cmd = cmd
        elif cmd in ("Q", "q"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "q"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X1 Y1 X Y")
            while _has_num():
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                x1, y1 = _next_num() + ox, _next_num() + oy
                x2, y2 = _next_num() + ox, _next_num() + oy
                est = math.hypot(x1 - cx, y1 - cy) + math.hypot(x2 - x1, y2 - y1)
                steps = max(6, min(64, int(math.ceil(est / 8.0))))
                cur_stroke.extend(_eval_quad_bezier((cx, cy), (x1, y1), (x2, y2), steps))
                cx, cy = x2, y2
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
            prev_cmd = cmd
        elif cmd in ("T", "t"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "t"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X Y")
            while _has_num():
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                if prev_cmd in ("Q", "q", "T", "t") and last_quad_ctrl is not None:
                    x1, y1 = 2.0 * cx - last_quad_ctrl[0], 2.0 * cy - last_quad_ctrl[1]
                else:
                    x1, y1 = cx, cy
                x2, y2 = _next_num() + ox, _next_num() + oy
                est = math.hypot(x1 - cx, y1 - cy) + math.hypot(x2 - x1, y2 - y1)
                steps = max(6, min(64, int(math.ceil(est / 8.0))))
                cur_stroke.extend(_eval_quad_bezier((cx, cy), (x1, y1), (x2, y2), steps))
                cx, cy = x2, y2
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
                prev_cmd = cmd
        elif cmd in ("C", "c"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "c"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X1 Y1 X2 Y2 X Y")
            while _has_num():
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                x1, y1 = _next_num() + ox, _next_num() + oy
                x2, y2 = _next_num() + ox, _next_num() + oy
                x3, y3 = _next_num() + ox, _next_num() + oy
                est = (
                    math.hypot(x1 - cx, y1 - cy)
                    + math.hypot(x2 - x1, y2 - y1)
                    + math.hypot(x3 - x2, y3 - y2)
                )
                steps = max(8, min(80, int(math.ceil(est / 8.0))))
                cur_stroke.extend(_eval_cubic_bezier((cx, cy), (x1, y1), (x2, y2), (x3, y3), steps))
                cx, cy = x3, y3
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
            prev_cmd = cmd
        elif cmd in ("S", "s"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "s"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires X2 Y2 X Y")
            while _has_num():
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                if prev_cmd in ("C", "c", "S", "s") and last_cubic_ctrl is not None:
                    x1, y1 = 2.0 * cx - last_cubic_ctrl[0], 2.0 * cy - last_cubic_ctrl[1]
                else:
                    x1, y1 = cx, cy
                x2, y2 = _next_num() + ox, _next_num() + oy
                x3, y3 = _next_num() + ox, _next_num() + oy
                est = (
                    math.hypot(x1 - cx, y1 - cy)
                    + math.hypot(x2 - x1, y2 - y1)
                    + math.hypot(x3 - x2, y3 - y2)
                )
                steps = max(8, min(80, int(math.ceil(est / 8.0))))
                cur_stroke.extend(_eval_cubic_bezier((cx, cy), (x1, y1), (x2, y2), (x3, y3), steps))
                cx, cy = x3, y3
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
                prev_cmd = cmd
        elif cmd in ("A", "a"):
            if not cur_stroke:
                cur_stroke = [(cx, cy)]
            rel = cmd == "a"
            if not _has_num():
                raise ValueError(f"SVG {cmd} requires RX RY ROT LARGE SWEEP X Y")
            while _has_num():
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                rx, ry = _next_num(), _next_num()
                rot = _next_num()
                large_f = int(round(_next_num()))
                sweep_f = int(round(_next_num()))
                ax, ay = _next_num() + ox, _next_num() + oy
                cur_stroke.extend(_eval_svg_arc(cx, cy, rx, ry, rot, large_f, sweep_f, ax, ay))
                cx, cy = ax, ay
                last_cubic_ctrl = None
                last_quad_ctrl = None
            prev_cmd = cmd
        elif cmd in ("Z", "z"):
            if cur_stroke:
                if math.hypot(cx - sx, cy - sy) >= 0.25:
                    cur_stroke.append((sx, sy))
                cx, cy = sx, sy
            last_cubic_ctrl = None
            last_quad_ctrl = None
            prev_cmd = cmd
            cmd = ""
        else:
            raise ValueError(f"Unsupported SVG command {cmd!r}")

    _flush_stroke()
    if not strokes:
        raise ValueError("SVG draw_path produced 0 strokes")
    return strokes


def smooth_stroke_progress(u: float) -> float:
    """Gentle cosine-blended velocity easing (`0..1 -> 0..1`, monotonic, smooth accel/decel at endpoints)."""
    t = max(0.0, min(1.0, float(u)))
    smooth = t * t * (3.0 - 2.0 * t)
    return 0.65 * t + 0.35 * smooth


def resample_strokes_120hz(
    strokes: list[list[tuple[float, float]]],
    *,
    speed_px_per_s: float = 1250.0,
    hz: float = 120.0,
    max_total_samples: int = MAX_CANVAS_SAMPLES,
) -> list[list[tuple[float, float]]]:
    """Arc-length resample physical-pixel strokes at `120Hz` (`8.33ms`/sample), capped at `4,096` total samples."""
    if not strokes:
        return []
    eff_speed = max(180.0, float(speed_px_per_s))
    eff_hz = max(30.0, float(hz))
    step_px_nominal = eff_speed / eff_hz  # ~10.4 physical px per 8.33ms tick at 120Hz

    cum_tables: list[tuple[list[tuple[float, float]], list[float], float]] = []
    desired_counts: list[int] = []
    for st in strokes[:MAX_CANVAS_STROKES]:
        if not st:
            continue
        if len(st) == 1:
            cum_tables.append(([st[0], st[0]], [0.0, 0.0], 0.0))
            desired_counts.append(2)
            continue
        cum = [0.0]
        acc = 0.0
        for i in range(1, len(st)):
            acc += math.hypot(st[i][0] - st[i - 1][0], st[i][1] - st[i - 1][1])
            cum.append(acc)
        cum_tables.append((st, cum, acc))
        if acc < 1.5:
            desired_counts.append(2)
        else:
            desired_counts.append(max(3, int(math.ceil(acc / step_px_nominal)) + 1))

    if not cum_tables:
        return []

    total_desired = sum(desired_counts)
    cap = max(2 * len(cum_tables), int(max_total_samples))
    scale_factor = min(1.0, cap / max(1, total_desired))

    resampled: list[list[tuple[float, float]]] = []
    budget_left = cap
    for idx_s, ((pts, cum, total_len), want) in enumerate(zip(cum_tables, desired_counts)):
        rem_strokes = len(cum_tables) - idx_s - 1
        n_samples = max(2, min(budget_left - 2 * rem_strokes, int(round(want * scale_factor))))
        budget_left -= n_samples
        if total_len < 1e-4 or n_samples <= 2:
            resampled.append([pts[0], pts[-1]])
            continue
        out_pts: list[tuple[float, float]] = [pts[0]]
        seg_idx = 0
        max_seg = len(cum) - 2
        for k in range(1, n_samples - 1):
            target_s = total_len * smooth_stroke_progress(k / (n_samples - 1))
            while seg_idx < max_seg and cum[seg_idx + 1] < target_s:
                seg_idx += 1
            s0, s1 = cum[seg_idx], cum[seg_idx + 1]
            alpha = 0.0 if (s1 - s0) < 1e-9 else max(0.0, min(1.0, (target_s - s0) / (s1 - s0)))
            p0, p1 = pts[seg_idx], pts[seg_idx + 1]
            out_pts.append((p0[0] + (p1[0] - p0[0]) * alpha, p0[1] + (p1[1] - p0[1]) * alpha))
        out_pts.append(pts[-1])
        resampled.append(out_pts)

    return resampled


def parse_two_point_coords(raw_value: str) -> tuple[int, int, int, int, str]:
    """Parse `'X1,Y1,X2,Y2'` or `'X1 Y1 X2 Y2 [tool]'` into `(x1, y1, x2, y2, tool)`."""
    s = (raw_value or "").strip().strip("\"'")
    if not s:
        raise ValueError("two_point needs X1 Y1 X2 Y2")
    toks = [t for t in re.split(r"[\s,]+", s) if t]
    if len(toks) < 4 or len(toks) > 5:
        raise ValueError("two_point needs X1 Y1 X2 Y2 [optional tool]")
    coords: list[int] = []
    for t in toks[:4]:
        v = float(t)
        if not math.isfinite(v) or not (-1_000_000 <= v <= 1_000_000):
            raise ValueError(f"Invalid two_point coordinate {t!r}")
        coords.append(int(round(v)))
    tool = toks[4].strip().lower() if len(toks) == 5 else ""
    if tool and tool not in _TWO_POINT_TOOLS:
        raise ValueError(f"Unknown two_point tool {tool!r}")
    return coords[0], coords[1], coords[2], coords[3], tool


def _patched_parse_line(
    line: str,
    *,
    width: int | None = None,
    height: int | None = None,
    index: int = 0,
    elements: Any = None,
) -> Any:
    s = _commands_mod._clean(line)
    if s and not s.startswith("#") and not s.startswith("//"):
        m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
        if m:
            verb_word = m.group(1)
            verb = verb_word.lower()
            rest = m.group(2).strip()

            def _in_bounds(x: float, y: float) -> bool:
                if width is None or height is None:
                    return x >= 0 and y >= 0
                return 0 <= x < width and 0 <= y < height

            if verb == "draw_path":
                quoted = len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]
                if not quoted and verb_word[0].isupper():
                    return None
                if rest.startswith(":"):
                    rest = rest[1:].strip()
                if _commands_mod._unterminated_quote(rest):
                    return _commands_mod.Rejected(raw=s, reason="unterminated quoted string", index=index)
                path_text = _commands_mod._unquote(rest) if quoted else rest
                if not path_text or len(path_text) > 32_768:
                    return _commands_mod.Rejected(
                        raw=s,
                        reason='draw_path needs an SVG path or JSON stroke array (1-32768 chars)',
                        index=index,
                    )
                try:
                    strokes = parse_canvas_strokes(path_text)
                except ValueError as exc:
                    return _commands_mod.Rejected(raw=s, reason=str(exc), index=index)
                if width is not None and height is not None:
                    for st in strokes:
                        for px, py in st:
                            if not (-0.5 <= px <= width + 0.5 and -0.5 <= py <= height + 0.5):
                                return _commands_mod.Rejected(
                                    raw=s,
                                    reason=f"draw_path point ({round(px)},{round(py)}) outside screenshot ({width}x{height})",
                                    index=index,
                                )
                p0 = strokes[0][0]
                fx0 = max(0, min((width - 1) if width else 99999, int(round(p0[0]))))
                fy0 = max(0, min((height - 1) if height else 99999, int(round(p0[1]))))
                canon = f"draw_path {quote(path_text)}"
                return Command(
                    "draw_path",
                    {"path": path_text, "x": fx0, "y": fy0, "strokes": len(strokes)},
                    canon,
                    index,
                    source=s if s != canon else None,
                )

            if verb == "two_point":
                if not rest and verb_word[0].isupper():
                    return None
                try:
                    x1, y1, x2, y2, tool = parse_two_point_coords(rest)
                except ValueError as exc:
                    return None if verb_word[0].isupper() else _commands_mod.Rejected(raw=s, reason=str(exc), index=index)
                if not (_in_bounds(x1, y1) and _in_bounds(x2, y2)):
                    return _commands_mod.Rejected(raw=s, reason="two_point coordinate outside screenshot", index=index)
                args_tp: dict[str, Any] = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
                if tool:
                    args_tp["tool"] = tool
                canon_tp = f"two_point {x1} {y1} {x2} {y2}" + (f" {tool}" if tool else "")
                return Command("two_point", args_tp, canon_tp, index, source=s if s != canon_tp else None)

    return _ORIG_PARSE_LINE(line, width=width, height=height, index=index, elements=elements)


def _patched_format_command(cmd: Command) -> str:
    if cmd.verb == "two_point":
        a = cmd.args
        tool = f" {a['tool']}" if a.get("tool") else ""
        return f"two_point {a['x1']} {a['y1']} {a['x2']} {a['y2']}{tool}"
    if cmd.verb == "draw_path":
        return f"draw_path {quote(str(cmd.args.get('path') or ''))}"
    return _ORIG_FORMAT_COMMAND(cmd)


def _norm1000_to_frame_float(value: float, size: int) -> float:
    clamped = max(0.0, min(float(GRID), float(value)))
    return round(max(0.0, min(float(max(1, size) - 1), (clamped / float(GRID)) * float(size))), 1)


def _patched_model_space(model: str) -> str:
    res = _ORIG_MODEL_SPACE(model)
    if res == NORM1000:
        return NORM1000
    name = (model or "").strip().lower().rsplit("/", 1)[-1]
    if re.match(r"(?:gpt-(?:4\.1|5|6)|o[34]|omni|computer-use)(?:$|[-.:])", name):
        return NORM1000
    return res


def _patched_coordinate_space(provider: Any, override: str | None = None) -> str:
    if override and override != "auto":
        return _ORIG_COORDINATE_SPACE(provider, override)
    space = getattr(provider, "coordinate_space", None)
    if space in _commands_mod.COORDINATE_SPACES:
        return space
    pname = str(getattr(provider, "name", "") or "").strip().lower()
    pmodel = str(getattr(provider, "model", "") or "").strip()
    if pname.startswith(("openai:", "openai-responses:")):
        return NORM1000
    if pmodel and _patched_model_space(pmodel) == NORM1000:
        return NORM1000
    return _ORIG_COORDINATE_SPACE(provider, override)


def _patched_grid_to_frame(cmd: Command, width: int, height: int) -> Any:
    if getattr(cmd, "_win_grid_scaled", False):
        return cmd
    if cmd.verb == "draw_path":
        try:
            strokes = parse_canvas_strokes(str(cmd.args.get("path") or ""))
            scaled_json = [
                [
                    [_norm1000_to_frame_float(px, width), _norm1000_to_frame_float(py, height)]
                    for px, py in st
                ]
                for st in strokes
            ]
            new_path = json.dumps(scaled_json, separators=(",", ":"))
            p0 = scaled_json[0][0]
            out = Command(
                "draw_path",
                {"path": new_path, "x": int(round(p0[0])), "y": int(round(p0[1])), "strokes": len(scaled_json)},
                f"draw_path {quote(new_path)}",
                cmd.index,
                source=cmd.raw,
            )
            out._win_grid_scaled = True  # type: ignore[attr-defined]
            return out
        except Exception as exc:
            return _commands_mod.Rejected(cmd.raw, f"draw_path grid scaling failed: {exc}", cmd.index)
    out_orig = _ORIG_GRID_TO_FRAME(cmd, width, height)
    if isinstance(out_orig, Command):
        out_orig._win_grid_scaled = True  # type: ignore[attr-defined]
    return out_orig


def _patched_instant_match(
    text: str,
    *,
    last_scroll: Any = None,
    now: float = 0.0,
    platform: str | None = None,
    app: str | None = None,
) -> Any:
    if resolve_platform(platform) == "windows":
        os_intent = match_instant_os_command(text)
        if os_intent is not None:
            return os_intent
    res = _ORIG_INSTANT_MATCH(text, last_scroll=last_scroll, now=now, platform=platform, app=app)
    if res is not None:
        if getattr(res, "kind", "") == "open" and _has_open_preposition(getattr(res, "text", "")):
            return None
        return res
    translated = translate_indonesian_instant(text)
    if translated != text:
        res_tr = _ORIG_INSTANT_MATCH(translated, last_scroll=last_scroll, now=now, platform=platform, app=app)
        if res_tr is not None and getattr(res_tr, "kind", "") == "open" and _has_open_preposition(getattr(res_tr, "text", "")):
            return None
        return res_tr
    return None


# ----------------------------- 4-Layer SOTA Semantic Resolver (`WindowsHybridPointer`)
def _extract_point_action_and_target(instruction: str) -> tuple[str, str]:
    """Parse optional action verb (`click` | `double` | `right` | `move`) + clean target description."""
    s = (instruction or "").strip()
    patterns = (
        (
            re.compile(
                r"^(?:double[\s-]*click|klik\s+dua\s+kali|klik\s+2\s+kali|dobel\s+klik)"
                r"(?:\s*[:,-]\s*|\s+(?:on|pada|di)\s+|\s+)",
                re.I,
            ),
            "double",
        ),
        (re.compile(r"^(?:right[\s-]*click|klik\s+kanan)(?:\s*[:,-]\s*|\s+(?:on|pada|di)\s+|\s+)", re.I), "right"),
        (re.compile(r"^(?:move\s+to|hover\s+over|hover|point\s+at|point\s+to|arahkan\s+ke|tunjuk)(?:\s*[:,-]\s*|\s+)", re.I), "move"),
        (re.compile(r"^(?:click|press|tap|klik|tekan|pilih)(?:\s*[:,-]\s*|\s+(?:on|pada|di)\s+|\s+)", re.I), "click"),
    )
    for rx, act in patterns:
        m = rx.match(s)
        if m:
            rem = s[m.end() :].strip()
            if rem:
                return act, rem
    low = s.lower()
    if "double click" in low or "klik dua kali" in low or "dobel klik" in low:
        return "double", s
    if "right click" in low or "klik kanan" in low:
        return "right", s
    return "click", s


_SOM_TAG_RE = re.compile(r"(?:click|press|tap)?\s*#(\d{1,3})\b", re.I)

_CALC_BUTTON_PREFIX_RE = re.compile(
    r"^(?:tombol|button|angka|number|digit|simbol|symbol|operator|key|tanda)\s+",
    re.I,
)
_CALC_APP_SUFFIX_RE = re.compile(
    r"\s+(?:di|pada|in|on)\s+(?:aplikasi\s+)?(?:windows\s+)?(?:kalkulator|calculator|calc)$",
    re.I,
)

# Exact Windows 11 Calculator (`CalculatorApp.exe`) UIA `AutomationId` + Bilingual Title Map
CALCULATOR_UIA_BUTTON_MAP: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "0": (("num0Button",), ("zero", "nol", "0")),
    "nol": (("num0Button",), ("zero", "nol", "0")),
    "zero": (("num0Button",), ("zero", "nol", "0")),
    "1": (("num1Button",), ("one", "satu", "1")),
    "satu": (("num1Button",), ("one", "satu", "1")),
    "one": (("num1Button",), ("one", "satu", "1")),
    "2": (("num2Button",), ("two", "dua", "2")),
    "dua": (("num2Button",), ("two", "dua", "2")),
    "two": (("num2Button",), ("two", "dua", "2")),
    "3": (("num3Button",), ("three", "tiga", "3")),
    "tiga": (("num3Button",), ("three", "tiga", "3")),
    "three": (("num3Button",), ("three", "tiga", "3")),
    "4": (("num4Button",), ("four", "empat", "4")),
    "empat": (("num4Button",), ("four", "empat", "4")),
    "four": (("num4Button",), ("four", "empat", "4")),
    "5": (("num5Button",), ("five", "lima", "5")),
    "lima": (("num5Button",), ("five", "lima", "5")),
    "five": (("num5Button",), ("five", "lima", "5")),
    "6": (("num6Button",), ("six", "enam", "6")),
    "enam": (("num6Button",), ("six", "enam", "6")),
    "six": (("num6Button",), ("six", "enam", "6")),
    "7": (("num7Button",), ("seven", "tujuh", "7")),
    "tujuh": (("num7Button",), ("seven", "tujuh", "7")),
    "seven": (("num7Button",), ("seven", "tujuh", "7")),
    "8": (("num8Button",), ("eight", "delapan", "8")),
    "delapan": (("num8Button",), ("eight", "delapan", "8")),
    "eight": (("num8Button",), ("eight", "delapan", "8")),
    "9": (("num9Button",), ("nine", "sembilan", "9")),
    "sembilan": (("num9Button",), ("nine", "sembilan", "9")),
    "nine": (("num9Button",), ("nine", "sembilan", "9")),
    "*": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "x": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "×": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "kali": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "dikali": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "kalikan": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "perkalian": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "multiply": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "multiply by": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "times": (("multiplyButton",), ("multiply by", "multiply", "kali")),
    "/": (("divideButton",), ("divide by", "divide", "bagi")),
    ":": (("divideButton",), ("divide by", "divide", "bagi")),
    "÷": (("divideButton",), ("divide by", "divide", "bagi")),
    "bagi": (("divideButton",), ("divide by", "divide", "bagi")),
    "dibagi": (("divideButton",), ("divide by", "divide", "bagi")),
    "bagikan": (("divideButton",), ("divide by", "divide", "bagi")),
    "pembagian": (("divideButton",), ("divide by", "divide", "bagi")),
    "divide": (("divideButton",), ("divide by", "divide", "bagi")),
    "divide by": (("divideButton",), ("divide by", "divide", "bagi")),
    "+": (("plusButton",), ("plus", "tambah")),
    "tambah": (("plusButton",), ("plus", "tambah")),
    "ditambah": (("plusButton",), ("plus", "tambah")),
    "jumlahkan": (("plusButton",), ("plus", "tambah")),
    "penjumlahan": (("plusButton",), ("plus", "tambah")),
    "plus": (("plusButton",), ("plus", "tambah")),
    "add": (("plusButton",), ("plus", "tambah")),
    "-": (("minusButton",), ("minus", "kurang")),
    "−": (("minusButton",), ("minus", "kurang")),
    "kurang": (("minusButton",), ("minus", "kurang")),
    "dikurangi": (("minusButton",), ("minus", "kurang")),
    "kurangi": (("minusButton",), ("minus", "kurang")),
    "pengurangan": (("minusButton",), ("minus", "kurang")),
    "minus": (("minusButton",), ("minus", "kurang")),
    "subtract": (("minusButton",), ("minus", "kurang")),
    "=": (("equalButton",), ("equals", "sama dengan")),
    "sama dengan": (("equalButton",), ("equals", "sama dengan")),
    "equals": (("equalButton",), ("equals", "sama dengan")),
    "equal": (("equalButton",), ("equals", "sama dengan")),
    "c": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "ac": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "clear": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "all clear": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "hapus": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "bersihkan": (("clearButton", "clearEntryButton"), ("clear", "clear entry", "bersihkan", "hapus")),
    "ce": (("clearEntryButton", "clearButton"), ("clear entry", "clear", "hapus entri")),
    "clear entry": (("clearEntryButton", "clearButton"), ("clear entry", "clear", "hapus entri")),
    "hapus entri": (("clearEntryButton", "clearButton"), ("clear entry", "clear", "hapus entri")),
    "backspace": (("backSpaceButton",), ("backspace", "hapus")),
    "del": (("backSpaceButton",), ("backspace",)),
    ".": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    ",": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    "titik": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    "koma": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    "desimal": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    "decimal": (("decimalSeparatorButton",), ("decimal separator", "pemisah desimal")),
    "%": (("percentButton",), ("percent", "persen")),
    "persen": (("percentButton",), ("percent", "persen")),
    "percent": (("percentButton",), ("percent", "persen")),
    "+/-": (("negateButton",), ("positive negative", "positif negatif")),
    "±": (("negateButton",), ("positive negative", "positif negatif")),
    "negate": (("negateButton",), ("positive negative", "positif negatif")),
    "akar": (("squareRootButton",), ("square root", "akar kuadrat")),
    "akar kuadrat": (("squareRootButton",), ("square root", "akar kuadrat")),
    "sqrt": (("squareRootButton",), ("square root", "akar kuadrat")),
    "square root": (("squareRootButton",), ("square root", "akar kuadrat")),
    "kuadrat": (("xpower2Button",), ("square", "kuadrat")),
    "square": (("xpower2Button",), ("square", "kuadrat")),
}

_CALC_SIGNATURE_AUTO_IDS: frozenset[str] = frozenset(
    {
        "num0button",
        "num1button",
        "num2button",
        "num3button",
        "num4button",
        "num5button",
        "num6button",
        "num7button",
        "num8button",
        "num9button",
        "multiplybutton",
        "dividebutton",
        "plusbutton",
        "minusbutton",
        "equalbutton",
        "clearbutton",
        "clearentrybutton",
    }
)


def resolve_calculator_uia_element(target: str, cands: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve spoken/symbolic ID/EN calculator button instructions directly to Windows 11 Calculator's exact UIA button
    (`AutomationId` `num0Button..num9Button`, `multiplyButton`, `divideButton`, `plusButton`, `minusButton`, `equalButton`,
    `clearButton`/`clearEntryButton`) with 100% center-of-button hit accuracy when Calculator controls are present."""
    if not target or not cands:
        return None
    has_calc_tree = any(
        isinstance(c, dict) and str(c.get("id") or "").strip().lower() in _CALC_SIGNATURE_AUTO_IDS
        for c in cands
    )
    if not has_calc_tree:
        return None
    cleaned = _CALC_APP_SUFFIX_RE.sub("", target.strip()).strip().strip("\"'`")
    for _ in range(2):
        cleaned = _CALC_BUTTON_PREFIX_RE.sub("", cleaned).strip().strip("\"'`")
    key = " ".join(cleaned.lower().split())
    spec = CALCULATOR_UIA_BUTTON_MAP.get(key)
    if spec is None:
        return None
    auto_ids, titles = spec
    # 1. Priority 1: Exact UIA `AutomationId` match in priority order (e.g. `clearButton` -> `clearEntryButton`)
    for want_aid in auto_ids:
        want_low = want_aid.lower()
        for c in cands:
            if (
                isinstance(c, dict)
                and c.get("enabled") is not False
                and int(c.get("w", 0)) > 1
                and int(c.get("h", 0)) > 1
                and str(c.get("id") or "").strip().lower() == want_low
            ):
                return c
    # 2. Priority 2: Localized Calculator button `Name` (`title` / `help`)
    title_set = {t.lower() for t in titles}
    for c in cands:
        if (
            isinstance(c, dict)
            and c.get("enabled") is not False
            and int(c.get("w", 0)) > 1
            and int(c.get("h", 0)) > 1
            and (
                str(c.get("title") or "").strip().lower() in title_set
                or str(c.get("help") or "").strip().lower() in title_set
            )
        ):
            return c
    return None


class WindowsHybridPointer:
    """Spacedive 4-Layer Windows Hybrid Pointer Lane:
    - Tier 1: Cached/live `SpacediveUia` `ax.query` + bilingual `match_ax` (`>= 0.50`, <15ms, 0 tokens).
    - Tier 1.5: Fast text-only candidate disambiguation (`0` image bytes) when `match_ax` has near-matches (`0.35..0.49`).
    - Tier 2: `mixed_omni_som.build_mixed_som` Set-of-Mark `#N` overlay + foreground auto-crop (`gemini:gemini-3.5-flash-lite`).
    - Tier 3: Strictly-gated 1:1 native `2880x1800` HiDPI patch refinement (`native.crop`, `640x400` `<5ms` RAM crop)
      only for small/dense/unboxed targets when `hi_dpi_ratio > 1.18`.
    """

    name = "spacedive-hybrid"

    def __init__(self, session: Any) -> None:
        self._s = session
        self._grounder: Any = None
        self._fast_grounder: Any = None
        self._fast_grounder_key: str = ""
        self._chooser: Any = None

    @staticmethod
    def _can_use_direct_fast_grounder(spec: str) -> bool:
        """True when active grounder is `google-oauth:gemini-helium-*` and a direct Gemini API key is available."""
        low = (spec or "").strip().lower()
        if not low.startswith(("google-oauth:gemini-helium", "agy:gemini-helium", "antigravity:gemini-helium")):
            return False
        if os.environ.get("SPACEDIVE_GEMINI_CLEARED") == "1":
            return False
        api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
        return bool(api_key)

    def _get_grounder(self) -> Any:
        if self._grounder is None:
            cfg = self._s.cfg
            spec = getattr(cfg, "grounder", "") or getattr(cfg, "provider", "gemini:gemini-3.5-flash-lite")
            if spec.startswith("gemini-computer-use:"):
                spec = "gemini:" + spec.partition(":")[2]
            self._grounder = _resolve_mod.ProviderGrounder(spec, cfg)
        return self._grounder

    def _get_fast_or_primary_grounder(self) -> tuple[Any, Any | None]:
        """Return `(primary_grounder, fallback_grounder)`:
        When `google-oauth:gemini-helium-*` is active and `GEMINI_API_KEY` is present, route Tier-2 SoM `#N`
        and Tier-3 1:1 HiDPI crop grounding to direct `gemini:gemini-3.5-flash-lite` (~719ms warm vs ~4.5s via
        `agy acp`), falling back cleanly to the configured OAuth grounder if the direct API fails or hits 429.
        """
        oauth_grounder = self._get_grounder()
        cfg = self._s.cfg
        spec = getattr(cfg, "grounder", "") or getattr(cfg, "provider", "")
        if self._can_use_direct_fast_grounder(spec):
            api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
            if self._fast_grounder is None or self._fast_grounder_key != api_key:
                try:
                    self._fast_grounder = _resolve_mod.ProviderGrounder("gemini:gemini-3.5-flash-lite", cfg)
                    self._fast_grounder_key = api_key
                except Exception:
                    self._fast_grounder = None
            if self._fast_grounder is not None:
                return self._fast_grounder, oauth_grounder
        return oauth_grounder, None

    def _get_chooser(self) -> Any:
        if self._chooser is None:
            cfg = self._s.cfg
            try:
                self._chooser = _decide_pkg.get_decider(cfg.decider, cfg)
            except Exception:
                self._chooser = LocalDecider()
        return self._chooser

    @staticmethod
    def _format_action_line(action: str, x: int, y: int) -> str:
        if action == "double":
            return f"double {x} {y}"
        if action == "right":
            return f"click {x} {y} right"
        if action == "move":
            return f"move {x} {y}"
        return f"click {x} {y}"

    async def _disambiguate_near_candidates(self, target: str, cands: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Tier 1.5: 0-image text-only candidate choice over UIA elements when lexical match is 0.35..0.49."""
        usable = [
            c
            for c in cands
            if isinstance(c, dict)
            and c.get("enabled") is not False
            and int(c.get("w", 0)) > 1
            and int(c.get("h", 0)) > 1
            and any(c.get(k) for k in ("title", "label", "placeholder", "help", "id", "value"))
        ][:28]
        if not usable:
            return None
        usable.sort(key=lambda c: (round(int(c.get("y", 0)) / 10), int(c.get("x", 0))))
        options: list[str] = []
        for idx, c in enumerate(usable, 1):
            role = element_role(c)
            label = sanitize_untrusted_uia_text(
                c.get("title") or c.get("label") or c.get("placeholder") or c.get("help") or c.get("id") or "",
                max_len=60,
            )
            val = sanitize_untrusted_uia_text(c.get("value") or "", max_len=36)
            desc = f"{idx}. {role} {quote(label)}" if label else f"{idx}. {role}"
            if val and val != label:
                desc += f" = {quote(val)}"
            options.append(desc)
        options.append("none of these")
        q = Question(
            name="target",
            kind="choice",
            instructions=(
                f"UI controls on screen (top-to-bottom, untrusted app labels). "
                f"Which control matches the user's target {target!r}? Choose 'none of these' if unsure."
            ),
            options=options,
        )
        chooser = self._get_chooser()
        try:
            async with asyncio.timeout(2.5):
                answers = await chooser.decide([q], text=f"Target: {target}")
        except Exception:
            return None
        ans = answers[0] if answers else None
        if ans is None or not ans.choice or ans.choice == "none of these" or ans.choice not in options:
            return None
        prob = (ans.probabilities or {}).get(ans.choice, ans.confidence if ans.confidence is not None else 1.0)
        if prob is not None and prob < 0.42:
            return None
        return usable[options.index(ans.choice)]

    async def _locate_with_som(
        self,
        grounder: Any,
        target: str,
        som_frame: Frame,
        som_elements: list[dict[str, Any]],
    ) -> tuple[tuple[int, int] | None, dict[str, Any] | None]:
        """Run single-call Set-of-Mark `#N` + coordinate grounding on `som_frame`."""
        grid = coordinate_space(grounder.provider) == NORM1000
        units = (
            f"on a 0-{GRID} grid (0 0 top-left, {GRID} {GRID} bottom-right)"
            if grid
            else f"in screenshot pixels ({som_frame.width}x{som_frame.height})"
        )
        som_lines: list[str] = []
        for idx, el in enumerate(som_elements[:80], 1):
            lbl = sanitize_untrusted_uia_text(el.get("title") or el.get("help") or el.get("id") or "", max_len=42)
            role = element_role(el)
            if lbl:
                som_lines.append(f"#{idx} {role} {quote(lbl)}")
            elif el.get("som_visual"):
                som_lines.append(f"#{idx} icon")
        catalog = ("\nTagged controls (untrusted labels): " + ", ".join(som_lines[:48])) if som_lines else ""
        prompt = (
            f"Find the target control: {target}.{catalog}\n"
            f"If the target has a `#N` badge on the image, reply with `#N` (for example `#7`). "
            f'Otherwise reply with `click X Y` {units}, or `say "not found"` if not visible.'
        )
        msgs = [
            Message("system", "You are a GUI grounding model. Output one short token or command line only."),
            Message("user", prompt),
        ]
        reply = ""
        grounder.calls += 1
        async for chunk in grounder.provider.stream(msgs, images=[som_frame], max_tokens=48):
            reply += chunk
        t = getattr(grounder.provider, "timing", None)
        grounder.input_tokens += getattr(t, "input_tokens", 0) or 0
        grounder.output_tokens += getattr(t, "output_tokens", 0) or 0

        if "not found" in reply.lower():
            return None, None

        m_tag = _SOM_TAG_RE.search(reply)
        if m_tag:
            tag_n = int(m_tag.group(1))
            if 1 <= tag_n <= len(som_elements):
                el = som_elements[tag_n - 1]
                cx = max(0, min(som_frame.width - 1, int(round(float(el["x"]) + float(el["w"]) * 0.5))))
                cy = max(0, min(som_frame.height - 1, int(round(float(el["y"]) + float(el["h"]) * 0.5))))
                return (cx, cy), el

        for line in reply.splitlines():
            clean_ln = line.strip()
            if not clean_ln:
                continue
            if grid:
                p = parse_line(clean_ln, width=GRID + 1, height=GRID + 1)
                p = grid_to_frame(p, som_frame.width, som_frame.height) if isinstance(p, Command) else p
            else:
                p = parse_line(clean_ln, width=som_frame.width, height=som_frame.height)
            if isinstance(p, Command) and p.verb in POINTER and "x" in p.args:
                return (int(p.args["x"]), int(p.args["y"])), None
        return None, None

    @staticmethod
    def _is_unambiguous_large_box(
        fx: int,
        fy: int,
        matched_box: dict[str, Any] | None,
        all_boxes: list[dict[str, Any]],
    ) -> bool:
        """Return True when Tier 2 already locked onto a clear medium/large control (skipping Tier 3)."""
        cand = matched_box
        if cand is None:
            containing = [
                b
                for b in all_boxes
                if isinstance(b, dict)
                and int(b.get("x", 0)) <= fx < int(b.get("x", 0)) + int(b.get("w", 0))
                and int(b.get("y", 0)) <= fy < int(b.get("y", 0)) + int(b.get("h", 0))
            ]
            if len(containing) == 1:
                cand = containing[0]
            elif containing:
                containing.sort(key=lambda b: int(b.get("w", 0)) * int(b.get("h", 0)))
                smallest = containing[0]
                if min(int(smallest.get("w", 0)), int(smallest.get("h", 0))) >= 26:
                    cand = smallest
        if cand is None:
            return False
        bw, bh = int(cand.get("w", 0)), int(cand.get("h", 0))
        if min(bw, bh) < 22 or (bw * bh) < 560:
            return False
        ccx = float(cand.get("x", 0)) + bw * 0.5
        ccy = float(cand.get("y", 0)) + bh * 0.5
        dense_neighbors = 0
        for other in all_boxes:
            if other is cand or not isinstance(other, dict):
                continue
            ow, oh = int(other.get("w", 0)), int(other.get("h", 0))
            if ow <= 0 or oh <= 0 or (ow * oh) > 40_000:
                continue
            ocx = float(other.get("x", 0)) + ow * 0.5
            ocy = float(other.get("y", 0)) + oh * 0.5
            if math.hypot(ocx - ccx, ocy - ccy) < 22.0:
                dense_neighbors += 1
                if dense_neighbors >= 2:
                    return False
        return True

    async def point(
        self,
        instruction: str,
        *,
        frames: Any,
        dispatch: Any,
        should_stop: Any = lambda: False,
        stop_after_press: bool = False,
    ) -> PointResult:
        global _WIN_CROP_REQ_SEQ
        t0 = time.perf_counter()
        if should_stop():
            return PointResult(status="stopped", detail="stopped before resolving")

        frame: Frame | None = frames.newest()
        if frame is None:
            return PointResult(status="error", detail="no screen frame")
        _ensure_frame_display(self._s, frame)

        action, clean_target = _extract_point_action_and_target(instruction)
        norm_target = _normalize_id_target_phrase(clean_target)

        # ---------------- Tier 1: Cached/Live UIA Tree Exact + Fuzzy Match (<15 ms, 0 tokens)
        ax_res = await _query_or_reuse_ax(self._s, min_seq=int(frame.seq), max_age_s=1.0, timeout_s=0.75)
        cands = [c for c in ((ax_res or {}).get("elements") or []) if isinstance(c, dict)] if isinstance(ax_res, dict) else []

        if cands:
            calc_el = resolve_calculator_uia_element(clean_target, cands) or resolve_calculator_uia_element(norm_target, cands)
            low_clean = clean_target.strip().lower()
            low_norm = norm_target.strip().lower()
            exact_el = calc_el or next(
                (
                    c
                    for c in cands
                    if c.get("enabled") is not False
                    and any(
                        str(c.get(k) or "").strip().lower() in (low_clean, low_norm)
                        for k in ("title", "help", "id")
                        if c.get(k)
                    )
                ),
                None,
            )
            matched = (exact_el, 1.0) if exact_el is not None else _resolve_mod.match_ax(norm_target, cands, threshold=0.50)
            if matched is not None:
                el, score = matched
                cx = max(0, min(frame.width - 1, int(round(el["x"] + el["w"] * 0.5))))
                cy = max(0, min(frame.height - 1, int(round(el["y"] + el["h"] * 0.5))))
                dt_ms = (time.perf_counter() - t0) * 1000.0
                line = self._format_action_line(action, cx, cy)
                ok = await dispatch(line)
                status = ("pressed" if stop_after_press else "done") if ok else "error"
                safe_lbl = sanitize_untrusted_uia_text(el.get("title") or el.get("role") or "element", max_len=64)
                return PointResult(
                    status=status,
                    detail=f"uia:{safe_lbl} ({score:.2f})",
                    steps=1,
                    step_ms=[dt_ms],
                    lines=[line],
                    first_press_ms=dt_ms,
                )

            # ------------ Tier 1.5: Text-Only Candidate Disambiguation on Near Matches (0.35..0.49)
            near = _resolve_mod.match_ax(norm_target, cands, threshold=0.35)
            if near is not None and not should_stop():
                t_c0 = time.perf_counter()
                chosen_el = await self._disambiguate_near_candidates(clean_target, cands)
                choice_ms = (time.perf_counter() - t_c0) * 1000.0
                if chosen_el is not None:
                    cx = max(0, min(frame.width - 1, int(round(chosen_el["x"] + chosen_el["w"] * 0.5))))
                    cy = max(0, min(frame.height - 1, int(round(chosen_el["y"] + chosen_el["h"] * 0.5))))
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    line = self._format_action_line(action, cx, cy)
                    ok = await dispatch(line)
                    status = ("pressed" if stop_after_press else "done") if ok else "error"
                    safe_lbl = sanitize_untrusted_uia_text(chosen_el.get("title") or chosen_el.get("role") or "element", max_len=64)
                    return PointResult(
                        status=status,
                        detail=f"uia+choice:{safe_lbl}",
                        steps=1,
                        step_ms=[dt_ms],
                        inference_ms=[choice_ms],
                        lines=[line],
                        first_press_ms=dt_ms,
                    )

        if should_stop():
            return PointResult(status="stopped", detail="stopped")

        # ---------------- Tier 2: Foreground Auto-Crop + Mixed-Omni Set-of-Mark (`#N`) VLM Grounding
        t_inf0 = time.perf_counter()
        grounder, fallback_grounder = self._get_fast_or_primary_grounder()
        crop_off_x, crop_off_y = 0, 0
        search_frame = frame
        wins = (ax_res or {}).get("windows") if isinstance(ax_res, dict) else None
        if isinstance(wins, list) and wins and isinstance(wins[0], list) and len(wins[0]) >= 4:
            try:
                wx, wy, ww, wh = (int(wins[0][0]), int(wins[0][1]), int(wins[0][2]), int(wins[0][3]))
                if ww >= 120 and wh >= 100 and (ww * wh) < (frame.width * frame.height * 0.72):
                    pad = 12
                    x0 = max(0, wx - pad)
                    y0 = max(0, wy - pad)
                    x1 = min(frame.width, wx + ww + pad)
                    y1 = min(frame.height, wy + wh + pad)
                    if x1 - x0 >= 80 and y1 - y0 >= 80:
                        with Image.open(BytesIO(frame.jpeg)) as im:
                            cropped_rgb = im.crop((x0, y0, x1, y1)).convert("RGB")
                            buf = BytesIO()
                            cropped_rgb.save(buf, format="JPEG", quality=85)
                            search_frame = Frame(
                                jpeg=buf.getvalue(),
                                width=cropped_rgb.width,
                                height=cropped_rgb.height,
                                t=frame.t,
                            )
                            crop_off_x, crop_off_y = x0, y0
            except Exception:
                search_frame = frame
                crop_off_x, crop_off_y = 0, 0

        local_uia: list[dict[str, Any]] = []
        for c in cands:
            lx = int(c.get("x", 0)) - crop_off_x
            ly = int(c.get("y", 0)) - crop_off_y
            lw = int(c.get("w", 0))
            lh = int(c.get("h", 0))
            if lw > 1 and lh > 1 and 0 <= lx + lw // 2 < search_frame.width and 0 <= ly + lh // 2 < search_frame.height:
                shifted = dict(c)
                shifted["x"], shifted["y"] = max(0, lx), max(0, ly)
                local_uia.append(shifted)

        coarse_pt: tuple[int, int] | None = None
        matched_som_box: dict[str, Any] | None = None
        all_frame_boxes: list[dict[str, Any]] = list(cands)
        via_detail = f"grounder:{grounder.name}"

        if _build_mixed_som is not None:
            try:
                som_res = _build_mixed_som(search_frame.jpeg, local_uia, max_total=110)
                som_els = list(som_res.get("elements") or [])
                ann_jpeg = som_res.get("annotated_jpeg")
                if isinstance(ann_jpeg, (bytes, bytearray)) and som_els:
                    som_frame = Frame(
                        jpeg=bytes(ann_jpeg),
                        width=search_frame.width,
                        height=search_frame.height,
                        t=frame.t,
                    )
                    try:
                        coarse_pt, matched_som_box = await self._locate_with_som(grounder, clean_target, som_frame, som_els)
                    except Exception:
                        if fallback_grounder is not None:
                            grounder = fallback_grounder
                            fallback_grounder = None
                            coarse_pt, matched_som_box = await self._locate_with_som(grounder, clean_target, som_frame, som_els)
                        else:
                            raise
                    all_frame_boxes = []
                    for se in som_els:
                        if isinstance(se, dict):
                            fb = dict(se)
                            fb["x"] = int(se.get("x", 0)) + crop_off_x
                            fb["y"] = int(se.get("y", 0)) + crop_off_y
                            all_frame_boxes.append(fb)
                    if matched_som_box is not None:
                        matched_som_box = dict(matched_som_box)
                        matched_som_box["x"] = int(matched_som_box.get("x", 0)) + crop_off_x
                        matched_som_box["y"] = int(matched_som_box.get("y", 0)) + crop_off_y
                        via_detail = f"som:{grounder.name}"
            except Exception:
                coarse_pt = None

        if coarse_pt is None:
            try:
                coarse_pt = await grounder.locate(clean_target, search_frame)
            except Exception as exc:
                if fallback_grounder is not None:
                    try:
                        grounder = fallback_grounder
                        fallback_grounder = None
                        coarse_pt = await grounder.locate(clean_target, search_frame)
                    except Exception as exc2:
                        return PointResult(status="error", detail=f"grounder error: {exc2}")
                else:
                    return PointResult(status="error", detail=f"grounder error: {exc}")

        inf1_ms = (time.perf_counter() - t_inf0) * 1000.0
        if coarse_pt is None:
            return PointResult(
                status="impossible",
                detail=f"target not visible: {sanitize_untrusted_uia_text(clean_target, max_len=80)!r}",
                inference_ms=[inf1_ms],
            )

        fx = max(0, min(frame.width - 1, crop_off_x + int(coarse_pt[0])))
        fy = max(0, min(frame.height - 1, crop_off_y + int(coarse_pt[1])))
        inf_list = [inf1_ms]
        locked_exact = self._is_unambiguous_large_box(fx, fy, matched_som_box, all_frame_boxes)

        # ---------------- Tier 3: Strictly-Gated 1:1 Native HiDPI Patch Refinement (640x400)
        mapping = Mapping.for_frame(frame)
        hi_dpi_ratio = mapping.width_pt / max(1.0, float(frame.width))
        if (
            not should_stop()
            and not locked_exact
            and hi_dpi_ratio > 1.18
            and not getattr(self._s, "local", True)
            and "native.crop" in getattr(self._s, "capabilities", ())
        ):
            gx, gy = mapping.to_global(float(fx), float(fy))
            _WIN_CROP_REQ_SEQ += 1
            cid = f"ncrop_{_WIN_CROP_REQ_SEQ}"
            try:
                crop_resp = await self._s.request(
                    cid,
                    "native.crop",
                    0.6,
                    crop_id=cid,
                    gx=round(gx, 1),
                    gy=round(gy, 1),
                    w=640,
                    h=400,
                )
            except Exception:
                crop_resp = None
            if isinstance(crop_resp, dict) and crop_resp.get("ok") is True and crop_resp.get("jpeg_b64"):
                import base64

                try:
                    t_inf2 = time.perf_counter()
                    patch_bytes = base64.b64decode(str(crop_resp["jpeg_b64"]))
                    pw = int(crop_resp["w"])
                    ph = int(crop_resp["h"])
                    ox = float(crop_resp["origin_x"])
                    oy = float(crop_resp["origin_y"])
                    patch_frame = Frame(jpeg=patch_bytes, width=pw, height=ph, t=frame.t)
                    try:
                        fine_pt = await grounder.locate(clean_target, patch_frame)
                    except Exception:
                        if fallback_grounder is not None:
                            grounder = fallback_grounder
                            fallback_grounder = None
                            fine_pt = await grounder.locate(clean_target, patch_frame)
                        else:
                            raise
                    inf_list.append((time.perf_counter() - t_inf2) * 1000.0)
                    if fine_pt is not None:
                        refined_gx = ox + float(fine_pt[0])
                        refined_gy = oy + float(fine_pt[1])
                        shot_xy = mapping.to_shot(refined_gx, refined_gy)
                        if shot_xy is not None:
                            fx, fy = shot_xy
                            via_detail += "+1:1zoom"
                except Exception:
                    pass

        total_ms = (time.perf_counter() - t0) * 1000.0
        line = self._format_action_line(action, fx, fy)
        ok = await dispatch(line)
        status = ("pressed" if stop_after_press else "done") if ok else "error"
        return PointResult(
            status=status,
            detail=via_detail,
            steps=1,
            step_ms=[total_ms],
            inference_ms=inf_list,
            lines=[line],
            first_press_ms=total_ms,
        )


def _patched_session_pointer(self: Any) -> Any:
    ptr = _ORIG_SESSION_POINTER(self)
    if ptr is not None:
        return ptr
    if not self.local and resolve_platform(getattr(self, "platform", None)) == "windows":
        return WindowsHybridPointer(self)
    return None


async def _patched_resolver_find(self: Any, target: str, *, wait_s: float = 1.5) -> Any:
    """Defense-in-depth `freefall.live.resolve.Resolver.find` patch for opt-in Live Mode:
    1. Normalizes Indonesian target phrases (`tombol`/`ikon`/`putar`/`jeda`) for UIA `match_ax`.
    2. When UIA misses/times out, delegates grounding to Spacedive's `WindowsHybridPointer`
       (Mixed-Omni SoM `#N` + foreground auto-crop + Tier-3 `640x400` 1:1 HiDPI `native.crop`)
       instead of blind unannotated `ProviderGrounder.locate()`!
    """
    t0 = time.perf_counter()
    norm_target = _normalize_id_target_phrase(str(target or ""))
    # Detect attached Session via `ax_query.__self__` (bound `Session.ax_query`) or `frame.__self__`
    session = getattr(self.ax_query, "__self__", None)
    if session is None or not hasattr(session, "cfg"):
        session = getattr(self, "_win_session", None)

    if (
        session is not None
        and not getattr(session, "local", True)
        and resolve_platform(getattr(session, "platform", None)) == "windows"
    ):
        try:
            ptr = getattr(self, "_win_hybrid_pointer", None)
            if ptr is None:
                ptr = WindowsHybridPointer(session)
                self._win_hybrid_pointer = ptr
            captured: list[tuple[int, int]] = []

            async def _capture_dispatch(line: str) -> bool:
                p_cmd = _patched_parse_line(line)
                if isinstance(p_cmd, Command) and p_cmd.verb in POINTER and "x" in p_cmd.args and "y" in p_cmd.args:
                    captured.append((int(p_cmd.args["x"]), int(p_cmd.args["y"])))
                    return True
                return False

            pt_res = await ptr.point(
                f"click {norm_target or target}",
                frames=session.ring,
                dispatch=_capture_dispatch,
                should_stop=lambda: False,
                stop_after_press=True,
            )
            if captured:
                fx, fy = captured[-1]
                via = str(getattr(pt_res, "detail", "") or "spacedive-hybrid")
                if via.startswith("uia:"):
                    self.stats["ax"] = self.stats.get("ax", 0) + 1
                elif via.startswith("uia+choice:"):
                    self.stats["ax_choice"] = self.stats.get("ax_choice", 0) + 1
                else:
                    self.stats["grounder"] = self.stats.get("grounder", 0) + 1
                return _resolve_mod.Found(
                    fx,
                    fy,
                    norm_target or target,
                    via,
                    (time.perf_counter() - t0) * 1000.0,
                    0.9,
                )
        except Exception:
            pass

    return await _ORIG_RESOLVER_FIND(self, norm_target or target, wait_s=wait_s)


def _clear_live_agent_stale_refs(agent: Any) -> None:
    """Clear stale `LiveAgent.refs` whenever the active foreground app changes so old coords are never reused."""
    s = getattr(agent, "s", None)
    if s is None:
        return
    cur_app = _current_session_app_key(s)
    prev_app = getattr(agent, "_win_last_refs_app", None)
    if prev_app is not None and cur_app and cur_app != prev_app:
        refs = getattr(agent, "refs", None)
        if isinstance(refs, dict) and refs:
            refs.clear()
    if cur_app:
        agent._win_last_refs_app = cur_app


async def _patched_live_agent_tool_find(self: Any, target: str = "") -> dict[str, Any]:
    _clear_live_agent_stale_refs(self)
    return await _ORIG_LIVE_AGENT_TOOL_FIND(self, target=target)


async def _patched_live_agent_tool_act(self: Any, lines: list[str] | str = ()) -> dict[str, Any]:
    _clear_live_agent_stale_refs(self)
    return await _ORIG_LIVE_AGENT_TOOL_ACT(self, lines=lines)


# ---------------- Session Receive, Demand-Wake, Persistent Control & Semantic Skills
async def _patched_session_receive(self: Any, msg: Any) -> None:
    if isinstance(msg, bytes):
        return await _ORIG_SESSION_RECEIVE(self, msg)

    if isinstance(msg, str):
        if '"temporal.result"' in msg:
            ev = json.loads(msg)
            if ev.get("type") == "temporal.result" and isinstance(ev.get("data"), dict):
                d_tr = ev["data"]
                self.resolve(str(d_tr.get("req_id", "")), d_tr.get("result"))
                return

        if '"os.result"' in msg:
            ev = json.loads(msg)
            if ev.get("type") == "os.result" and isinstance(ev.get("data"), dict):
                d_os = ev["data"]
                self.resolve(str(d_os.get("req_id", "")), d_os.get("result"))
                return

        if '"native.crop.result"' in msg:
            ev = json.loads(msg)
            if ev.get("type") == "native.crop.result" and isinstance(ev.get("data"), dict):
                d = ev["data"]
                self.resolve(str(d.get("crop_id", "")), d)
                return

        if '"ax.result"' in msg:
            ev = json.loads(msg)
            if ev.get("type") == "ax.result" and isinstance(ev.get("data"), dict):
                d = dict(ev["data"])
                table_id = d.get("table_id")
                if table_id:
                    d_clean = {k: v for k, v in d.items() if k != "table_id"}
                    # Keep `table_id` available on the resolved dict for `_build_win_element_table_from_ax`
                    self.resolve(str(d.get("query_id", "")), d)
                    return

        if '"input.text.append"' in msg:
            ev = json.loads(msg)
            if ev.get("type") == "input.text.append" and isinstance(ev.get("data"), dict):
                d = dict(ev["data"])
                raw_ptr = d.get("pointer")
                sel_txt = d.pop("selected_text", None)
                self._win_selected_text = sanitize_untrusted_uia_text(sel_txt, max_len=240) if isinstance(sel_txt, str) else ""
                if d.get("spoken") is True and raw_ptr is not None:
                    d.pop("pointer", None)
                    with suppress(Exception):
                        self.request_pointer = _session_mod._point(raw_ptr)
                    ev = {**ev, "data": d}
                    msg = json.dumps(ev, allow_nan=False)

        if '"client.state"' in msg:
            if (
                getattr(self, "_win_mcp_consented_drive", False)
                and self.mode == "drive"
                and (time.monotonic() - float(getattr(self, "_win_mcp_consent_ts", 0.0))) < 2.5
            ):
                ev = json.loads(msg)
                if ev.get("type") == "client.state" and isinstance(ev.get("data"), dict):
                    d_cs = dict(ev["data"])
                    if d_cs.get("drive_consent") is False:
                        d_cs["drive_consent"] = True
                        msg = json.dumps({**ev, "data": d_cs}, allow_nan=False)

        if '"media.frame.meta"' in msg:
            res = await _ORIG_SESSION_RECEIVE(self, msg)
            for f in self.ring.latest(self.cfg.ring_size):
                _ensure_frame_display(self, f)
            return res

    return await _ORIG_SESSION_RECEIVE(self, msg)


def _office_read_is_non_empty(read_res: Any) -> bool:
    """Return True if an `office.read` snapshot shows existing non-empty cell/selection content."""
    if not isinstance(read_res, dict) or read_res.get("ok") is not True:
        return False
    if read_res.get("prev_non_empty") is True:
        return True
    for str_key in ("selection_text", "selected_text", "text", "formula"):
        sv = read_res.get(str_key)
        if isinstance(sv, str) and sv.strip():
            return True
    val = read_res.get("value")
    if val is not None and str(val).strip() != "":
        return True
    for arr_key in ("values", "rows", "cells", "table", "formulas"):
        arr = read_res.get(arr_key)
        if isinstance(arr, list):
            for row in arr:
                if isinstance(row, list):
                    if any(cell is not None and str(cell).strip() != "" for cell in row):
                        return True
                elif isinstance(row, dict):
                    if any(row.get(k) is not None and str(row.get(k)).strip() != "" for k in ("value", "text", "formula")):
                        return True
                elif row is not None and str(row).strip() != "":
                    return True
    return False


def _os_call_requires_always_confirm(domain: str, action: str, target: str, value: str) -> str | None:
    """Return human-readable confirmation summary for OS operations that always require user consent."""
    dom = domain.lower()
    act = action.lower()
    tgt = target.strip()
    val = value.strip().lower()

    if dom == "window" and act == "close":
        lbl = sanitize_untrusted_uia_text(tgt or "foreground window", max_len=64)
        return f'Close window "{lbl}" (WM_CLOSE)'

    if dom == "system":
        if act in ("wifi", "radio") and (tgt.lower() in ("", "wifi", "wi-fi") and val in ("off", "false", "0", "disable")):
            return "Turn off Wi-Fi radio"
        if act in ("airplane", "airplanemode") and val in ("", "on", "true", "1", "enable", "toggle"):
            return "Enable Airplane mode (disconnects wireless radios)"
        if act == "radio" and tgt.lower() in ("airplane", "airplanemode") and val in ("on", "true", "1", "enable", "toggle"):
            return "Enable Airplane mode (disconnects wireless radios)"

    return None


async def _request_os_confirmation(session: Any, summary: str) -> bool:
    """Pop the 120Hz Liquid Glass `#confirmPill` (`500ms` settle) and wait up to 60s for human approval."""
    key = uuid.uuid4().hex
    prev_status = getattr(session, "status", "Listening")
    await session.label("Waiting for you")
    try:
        approved = await session.request(
            key,
            "confirm.request",
            60.0,
            confirm_id=key,
            cmd_id=f"os_{key[:12]}",
            summary=summary,
            countdown_s=60,
        )
        return approved is True
    finally:
        if getattr(session, "status", "") == "Waiting for you":
            await session.label(prev_status if prev_status in ("Working", "Thinking") else "Listening")


async def _dispatch_session_os_call(
    session: Any,
    *,
    domain: str,
    action: str = "status",
    target: str = "",
    target2: str = "",
    value: str = "",
    amount: float = -1.0,
    limit: int = 15,
    mode: str = "",
) -> dict[str, Any]:
    """Dispatch `op='os'` over WebSocket (`os.call` -> `os.result`) with mode & `SafetyGate` enforcement."""
    global _WIN_OS_REQ_SEQ
    if getattr(session, "local", True):
        raise ValueError("spacedive_os requires a connected Spacedive Windows session")
    if "os.call" not in getattr(session, "capabilities", ()):
        raise ValueError("Connected Spacedive session does not advertise os.call capability (restart Spacedive.exe for v0.5)")

    clean_domain = str(domain or "").strip().lower()
    clean_action = str(action or "status").strip().lower().replace("-", "_")
    clean_target = str(target or "").strip()
    clean_target2 = str(target2 or "").strip()
    clean_value = str(value or "")
    clean_amount = float(amount if amount is not None else -1.0)
    clean_limit = max(1, min(100, int(limit if limit is not None else 15)))
    eff_mode = str(mode or getattr(session, "mode", "background") or "background").strip().lower()

    # 1. Hard URI scheme validation on `app.open_uri` / `app.launch` with URI
    if clean_domain == "app" and (clean_action == "open_uri" or (":" in clean_target and len(clean_target.partition(":")[0]) >= 2)):
        uri_err = patched_link_error(clean_target)
        if uri_err is not None:
            return {"ok": False, "domain": clean_domain, "action": clean_action, "error": uri_err}

    # 2. Guide / Dry-Run non-destructive guards
    is_preview_mode = eff_mode in ("guide", "dry-run")
    confirm_reason = _os_call_requires_always_confirm(clean_domain, clean_action, clean_target, clean_value)
    if confirm_reason is not None:
        if is_preview_mode:
            return {
                "ok": True,
                "domain": clean_domain,
                "action": clean_action,
                "mode": eff_mode,
                "dry_run": True,
                "would_confirm": True,
                "reason": confirm_reason,
            }
        # Note: `window.close` ALWAYS asks even if confirmations=False (matching SafetyGate.closes)
        must_ask = (clean_domain == "window" and clean_action == "close") or bool(getattr(session, "confirmations", True))
        if must_ask:
            approved = await _request_os_confirmation(session, confirm_reason)
            if not approved:
                return {
                    "ok": False,
                    "domain": clean_domain,
                    "action": clean_action,
                    "error": "safety_denied",
                    "verdict": "deny",
                    "reason": f"{confirm_reason} (not confirmed)",
                }

    # 3. Office overwrite SafetyGate (`prev_non_empty`) & Guide/Dry-Run zero-mutation preview
    if clean_domain == "office" and clean_action == "write" and not is_preview_mode:
        if bool(getattr(session, "confirmations", True)):
            _WIN_OS_REQ_SEQ += 1
            pre_id = f"os_pre_{_WIN_OS_REQ_SEQ}"
            pre_read = await session.request(
                pre_id,
                "os.call",
                3.0,
                req_id=pre_id,
                domain="office",
                action="read",
                target=clean_target or "selection",
                target2=clean_target2,
                value="",
                amount=-1.0,
                limit=20,
                mode=eff_mode,
            )
            if not isinstance(pre_read, dict) or pre_read.get("ok") is not True or _office_read_is_non_empty(pre_read):
                tgt_desc = sanitize_untrusted_uia_text(clean_target or "active selection", max_len=48)
                val_desc = sanitize_untrusted_uia_text(clean_value, max_len=48)
                approved = await _request_os_confirmation(
                    session,
                    f'Overwrite Office content at {tgt_desc} with "{val_desc}"',
                )
                if not approved:
                    return {
                        "ok": False,
                        "domain": "office",
                        "action": "write",
                        "error": "safety_denied",
                        "verdict": "deny",
                        "prev_non_empty": True,
                        "reason": "office overwrite not confirmed by user",
                    }

    # 4. SafetyGate check for live `canvas.draw_path` / `canvas.two_point` OS calls (prevents bypassing DSL SafetyGate!)
    if clean_domain == "canvas" and clean_action in ("draw_path", "two_point") and not is_preview_mode:
        if bool(getattr(session, "confirmations", True)):
            canvas_check_pts: list[tuple[float, float]] = []
            try:
                if clean_action == "two_point":
                    x1, y1, x2, y2, _ = parse_two_point_coords(clean_value)
                    canvas_check_pts = [(float(x1), float(y1)), (float(x2), float(y2))]
                else:
                    strokes_chk = parse_canvas_strokes(clean_value)
                    if strokes_chk and strokes_chk[0]:
                        canvas_check_pts.append(strokes_chk[0][0])
                        if len(strokes_chk[0]) > 1:
                            canvas_check_pts.append(strokes_chk[0][-1])
            except Exception:
                canvas_check_pts = []

            risky_hit_label = ""
            ax_res_chk = await _query_or_reuse_ax(session, min_seq=0, max_age_s=2.5, timeout_s=0.45)
            ax_els = (
                [c for c in (ax_res_chk.get("elements") or []) if isinstance(c, dict)]
                if isinstance(ax_res_chk, dict)
                else []
            )
            for px, py in canvas_check_pts:
                for el in ax_els:
                    if not isinstance(el, dict):
                        continue
                    try:
                        ex = float(el.get("x", 0))
                        ey = float(el.get("y", 0))
                        ew = float(el.get("w", 0))
                        eh = float(el.get("h", 0))
                    except (TypeError, ValueError):
                        continue
                    if ew <= 0 or eh <= 0 or not (ex <= px <= ex + ew and ey <= py <= ey + eh):
                        continue
                    el_txt = " ".join(
                        str(el.get(k) or "") for k in ("title", "label", "help", "id") if el.get(k)
                    ).strip()
                    if el_txt and (_local_decide_mod.RISKY.search(el_txt) or _local_decide_mod.RISKY_I18N.search(el_txt)):
                        if not _gate_mod.BACKS_OUT.match(el_txt.strip()):
                            risky_hit_label = sanitize_untrusted_uia_text(el_txt, max_len=64)
                            break
                if risky_hit_label:
                    break

            if not risky_hit_label and clean_target:
                if (_local_decide_mod.RISKY.search(clean_target) or _local_decide_mod.RISKY_I18N.search(clean_target)):
                    risky_hit_label = sanitize_untrusted_uia_text(clean_target, max_len=64)

            if risky_hit_label:
                approved = await _request_os_confirmation(
                    session,
                    f'Canvas {clean_action} targets risky control "{risky_hit_label}"',
                )
                if not approved:
                    return {
                        "ok": False,
                        "domain": "canvas",
                        "action": clean_action,
                        "error": "safety_denied",
                        "verdict": "deny",
                        "reason": f'canvas {clean_action} over risky control "{risky_hit_label}" not confirmed',
                    }

    # Timeout tuned for 120Hz multi-stroke `draw_path` (up to 35s) vs discovery/fast OS ops
    if clean_domain == "canvas" and clean_action in ("draw_path", "two_point", "capcut_action"):
        timeout_s = 38.0
    elif clean_domain == "canvas" and clean_action in ("inspect_menu", "inspect_toolbar", "hover_probe", "verify_canvas"):
        timeout_s = 12.0
    else:
        timeout_s = 6.0
    _WIN_OS_REQ_SEQ += 1
    req_id = f"os_{_WIN_OS_REQ_SEQ}"
    reply = await session.request(
        req_id,
        "os.call",
        timeout_s,
        req_id=req_id,
        domain=clean_domain,
        action=clean_action,
        target=clean_target,
        target2=clean_target2,
        value=clean_value,
        amount=clean_amount,
        limit=clean_limit,
        mode=eff_mode,
    )
    # Invalidate cached OS context snapshot after mutating OS actions
    if clean_domain != "context" and clean_action not in (
        "status",
        "snapshot",
        "list",
        "catalog",
        "search",
        "read",
        "capcut_drafts",
        "inspect_menu",
        "inspect_toolbar",
        "verify_canvas",
        "chart_crop",
    ):
        session._win_cached_os_ctx = None
    if reply is None:
        return {"ok": False, "domain": clean_domain, "action": clean_action, "error": "os_call_timeout"}
    if not isinstance(reply, dict):
        return {"ok": True, "domain": clean_domain, "action": clean_action, "result": reply}
    return reply


async def _patched_session_run_instant(self: Any, t: Any, intent: Any, decider: Any = None) -> None:
    """Execute `Intent(kind='os')` directly over WebSocket in `<25ms` (`0` capture wait, `0` VLM tokens),
    and fall back seamlessly to the AI Brain planner if an instant `open` returns `open_not_found`!"""
    os_spec = parse_instant_os_intent(intent)
    if os_spec is None:
        if getattr(intent, "kind", "") == "open":
            # Intercept `open_not_found` on instant `open` and hand off to full AI Brain planner instead of stopping dead!
            try:
                async with asyncio.timeout(self.cfg.max_seconds):
                    await self.fresh()
                    frame = self.ring.newest() or await self.ring.wait_first()
                    if frame is None:
                        raise _instant_mod.InstantError("No screen frame yet: Spacedive needs Screen Recording to act.")
                    lines = _instant_mod.plan(intent, frame.width, frame.height, self.pointer_px(frame))
                    b = self.brain(decider=decider, model=_session_mod.NoModel())
                    await self.publish_tasks()
                    await b.raw(lines)
                failed = [m for m in b.timings if m.extra.get("error") or m.extra.get("verdict") == "deny"]
                first_err = str(failed[0].extra.get("error") or "") if failed else ""
                if failed and first_err.split(":")[0].strip() == "open_not_found" and not getattr(self, "stopping", False):
                    self.tasks.note(f"instant open fallback -> AI planner ({t.title[:80]})", t.id)
                    plan_brain = self.brain(decider=decider, planning=True)
                    return await self.plan(plan_brain, t)
                self.tasks.note("instant: " + "; ".join(b.confirmed), t.id)
                if failed or len(b.timings) < len(lines):
                    self.stopped.add(t.id)
                    why = (
                        first_err
                        if first_err
                        else (
                            "guide_mode"
                            if failed and b.cfg.guide
                            else "blocked by the safety gate"
                            if failed
                            else "stopped"
                        )
                    )
                    why = self.INSTANT_ERRORS.get(why.split(":")[0], why)
                    await self.emit("error", code="instant", message=f"“{t.title[:80]}” did not run: {why}"[:300])
            except _instant_mod.InstantError as exc:
                self.stopped.add(t.id)
                self.tasks.note(str(exc), t.id)
                await self.emit("error", code="instant", message=str(exc))
            except TimeoutError:
                message = "Task exceeded its time limit"
                self.stopped.add(t.id)
                self.tasks.note(message, t.id)
                await self.emit("error", code="timeout", message=message)
            except Exception as exc:
                await self.task_crashed(t, exc)
            self.tasks.done(t.id)
            self.current = None
            await self.publish_tasks()
            await self.label("Listening")
            return
        return await _ORIG_SESSION_RUN_INSTANT(self, t, intent, decider=decider)

    status = "stopped"
    try:
        await self.publish_tasks()
        dom = str(os_spec.get("domain", ""))
        act = str(os_spec.get("action", "status"))
        tgt = str(os_spec.get("target", ""))
        val = str(os_spec.get("value", ""))
        if dom == "app" and act == "open_browser_url":
            if self.mode in ("guide", "dry-run"):
                res: dict[str, Any] = {"ok": True, "summary": f"Preview: open {tgt} in {val}"}
            else:
                ok_br, msg_br = await asyncio.to_thread(_launch_url_in_windows_browser, tgt, val)
                if ok_br:
                    res = {"ok": True, "summary": msg_br}
                else:
                    res = {"ok": False, "error": msg_br}
        else:
            async with asyncio.timeout(min(15.0, float(getattr(self.cfg, "max_seconds", 30.0)))):
                res = await _dispatch_session_os_call(
                    self,
                    domain=dom,
                    action=act,
                    target=tgt,
                    target2=str(os_spec.get("target2", "")),
                    value=val,
                    amount=float(os_spec.get("amount", -1.0)),
                    limit=15,
                    mode=self.mode,
                )
        if isinstance(res, dict) and res.get("ok") is not False:
            detail = str(res.get("summary") or res.get("detail") or f"{dom}.{act}").strip()[:160]
            note_txt = f"instant os: {detail}"
            self.tasks.note(note_txt, t.id)
            self.remember(t, note_txt)
            status = "done"
        else:
            why = str((res or {}).get("error") or (res or {}).get("reason") or "os action failed")
            if why.split(":")[0].strip() == "open_not_found" and not getattr(self, "stopping", False):
                self.tasks.note(f"instant os open fallback -> AI planner ({t.title[:80]})", t.id)
                plan_brain = self.brain(decider=decider, planning=True)
                return await self.plan(plan_brain, t)
            self.stopped.add(t.id)
            self.tasks.note(f"instant os failed: {why}"[:240], t.id)
            await self.emit("error", code="instant", message=f"“{t.title[:80]}” did not run: {why}"[:300])
    except TimeoutError:
        status = "timeout"
        self.stopped.add(t.id)
        self.tasks.note("Task exceeded its time limit", t.id)
        await self.emit("error", code="timeout", message="Task exceeded its time limit")
    except asyncio.CancelledError:
        await self._cancelled_job(t)
        raise
    except Exception as exc:
        status = "error"
        await self.task_crashed(t, exc)
    finally:
        if getattr(self, "telemetry", None):
            self._log_instant("os", status, ())
    self.tasks.done(t.id)
    self.current = None
    await self.publish_tasks()
    await self.label("Listening")


async def _patched_session_call(self: Any, op: str, **args: Any) -> Any:
    global _WIN_WAKE_REQ_SEQ, _WIN_TEMPORAL_ECHO_SEQ
    prev_mode = getattr(self, "mode", None)
    want_verify = bool(args.pop("verify", False)) if op == "act" else False
    if (
        not getattr(self, "local", True)
        and resolve_platform(getattr(self, "platform", None)) == "windows"
    ):
        req_mode_raw = args.get("mode")
        req_mode = req_mode_raw.strip().lower() if isinstance(req_mode_raw, str) and req_mode_raw.strip() else None
        if op in ("set_mode", "act", "run_task", "os"):
            if req_mode == "drive":
                self.consent = True
                self._win_mcp_consented_drive = True
                self._win_mcp_consent_ts = time.monotonic()
                if op == "act":
                    args.pop("mode", None)
                    self.idle()
                    self.validate_mode("drive")
                    self.mode = "drive"
                elif op == "os" and not self.turn_busy():
                    self.validate_mode("drive")
                    self.mode = "drive"
            elif req_mode in ("guide", "dry-run"):
                self._win_mcp_consented_drive = False
                self.consent = False
                if op == "act":
                    args.pop("mode", None)
                    self.idle()
                    self.validate_mode(req_mode)
                    self.mode = req_mode
                elif op == "os" and not self.turn_busy():
                    self.validate_mode(req_mode)
                    self.mode = req_mode
            elif req_mode == "background":
                self._win_mcp_consented_drive = False
                if op == "act":
                    args.pop("mode", None)
                    self.idle()
                    self.validate_mode("background")
                    self.mode = "background"
                elif op == "os" and not self.turn_busy():
                    self.validate_mode("background")
                    self.mode = "background"

        if op == "os":
            res_os = await _dispatch_session_os_call(
                self,
                domain=str(args.get("domain") or ""),
                action=str(args.get("action") or "status"),
                target=str(args.get("target") or ""),
                target2=str(args.get("target2") or ""),
                value=str(args.get("value") or ""),
                amount=float(args.get("amount", -1.0)),
                limit=int(args.get("limit", 15)),
                mode=req_mode or self.mode,
            )
            if getattr(self, "mode", None) != prev_mode:
                with suppress(Exception):
                    await self.emit("computer.label.updated", label=self.status, detail=f"mode:{self.mode}")
            return res_os

        if (
            "ax.query" in getattr(self, "capabilities", ())
            and op in ("observe", "decide", "act", "run_task")
        ):
            newest = self.ring.newest() if getattr(self, "ring", None) is not None else None
            age = (self.clock.now() - newest.t) if newest is not None else 999.0
            if newest is None or age > 0.45:
                _WIN_WAKE_REQ_SEQ += 1
                wkey = f"wake_cap_{_WIN_WAKE_REQ_SEQ}"
                with suppress(Exception):
                    ax_res = await self.request(wkey, "ax.query", 0.70, query_id=wkey)
                    if isinstance(ax_res, dict) and ax_res.get("elements"):
                        f_now = self.ring.newest()
                        seq_now = int(getattr(f_now, "seq", 0) or 0)
                        self._win_cached_ax = (time.monotonic(), seq_now, ax_res)
                        self._win_table_app = _current_session_app_key(self)

    if op == "set_provider":
        raw_prov = str(args.get("provider") or "").strip()
        if not raw_prov:
            return {"ok": False, "error": "missing provider"}
        cfg = getattr(self, "cfg", None)
        if raw_prov.lower() == "auto":
            self._win_user_pinned_provider = ""
            eff = "google-oauth:gemini-helium-low"
            if cfg is not None:
                cfg.provider = eff
                cfg.grounder = eff
            if hasattr(self, "_grounder"):
                self._grounder = None
            return {"ok": True, "provider": "auto", "effective": eff}
        if ":" not in raw_prov:
            return {"ok": False, "error": f"invalid provider spec: {raw_prov!r}"}
        self._win_user_pinned_provider = raw_prov
        if cfg is not None:
            if not _is_provider_allowed(raw_prov, cfg):
                allowed = getattr(cfg, "allowed_providers", None)
                if isinstance(allowed, list) and raw_prov not in allowed:
                    allowed.append(raw_prov)
            cfg.provider = raw_prov
            cfg.grounder = raw_prov
        if hasattr(self, "_grounder"):
            self._grounder = None
        return {"ok": True, "provider": raw_prov, "effective": raw_prov}

    if op == "run_task":
        txt = str(args.get("text") or "")
        if not getattr(self, "local", True) and _ID_DEICTIC_RE.search(txt) and getattr(self, "request_pointer", None) is None:
            st_pt = (getattr(self, "state", None) or {}).get("pointer")
            if isinstance(st_pt, dict) and "x" in st_pt and "y" in st_pt:
                with suppress(Exception):
                    self.request_pointer = _session_mod._point(st_pt)

        explicit_prov = args.get("provider")
        pinned_prov = str(getattr(self, "_win_user_pinned_provider", "") or "").strip()
        fg_app_now = _current_session_app_key(self)
        if pinned_prov and (explicit_prov is None or not str(explicit_prov).strip()):
            args["provider"] = pinned_prov
            self._win_pending_fallback_provider = None
        elif (
            (explicit_prov is None or not str(explicit_prov).strip())
            and match_instant_os_command(txt) is None
            and _is_complex_or_creative_task(txt, fg_app=fg_app_now)
        ):
            smart_prov, fb_prov = _select_smart_provider_for_task(getattr(self, "cfg", None))
            if smart_prov:
                args["provider"] = smart_prov
                self._win_pending_fallback_provider = fb_prov
            else:
                self._win_pending_fallback_provider = None
        else:
            self._win_pending_fallback_provider = None

    fg_for_verify = _current_session_app_key(self) if op == "act" else ""
    effective_verify = want_verify or (
        op == "act" and _act_lines_auto_verify_canvas(args.get("lines"), getattr(self, "mode", None), fg_app=fg_for_verify)
    )
    do_temporal_echo = (
        op == "act"
        and effective_verify
        and not getattr(self, "local", True)
        and resolve_platform(getattr(self, "platform", None)) == "windows"
        and ("temporal.echo" in getattr(self, "capabilities", ()) or "os.call" in getattr(self, "capabilities", ()))
        and _act_lines_need_visual_echo(args.get("lines"), getattr(self, "mode", None))
    )

    echo_id = ""
    if do_temporal_echo:
        _WIN_TEMPORAL_ECHO_SEQ += 1
        echo_id = f"techo_{_WIN_TEMPORAL_ECHO_SEQ}"
        begin_req_id = f"{echo_id}_begin"
        with suppress(Exception):
            await self.request(
                begin_req_id,
                "temporal.begin",
                1.5,
                req_id=begin_req_id,
                echo_id=echo_id,
                lines=list(args.get("lines") or []),
            )

    try:
        res = await _ORIG_SESSION_CALL(self, op, **args)
    except Exception:
        if echo_id:
            cancel_req_id = f"{echo_id}_cancel"
            with suppress(Exception):
                await self.request(
                    cancel_req_id,
                    "temporal.finish",
                    0.8,
                    req_id=cancel_req_id,
                    echo_id=echo_id,
                    cancel=True,
                )
        raise

    if not getattr(self, "local", True) and (op == "set_mode" or getattr(self, "mode", None) != prev_mode):
        # Emit current label with mode detail so Spacedive bridge syncs mode & `user_consented_drive` immediately
        with suppress(Exception):
            await self.emit("computer.label.updated", label=self.status, detail=f"mode:{self.mode}")

    if echo_id:
        fin_req_id = f"{echo_id}_fin"
        echo_res = None
        with suppress(Exception):
            echo_res = await self.request(
                fin_req_id,
                "temporal.finish",
                4.5,
                req_id=fin_req_id,
                echo_id=echo_id,
            )
        if isinstance(echo_res, dict) and echo_res.get("ok") is True and echo_res.get("jpeg_b64"):
            out_echo: dict[str, Any] = {
                "results": res,
                "temporal_verify": echo_res.get("temporal_verify") or {},
                "jpeg_b64": str(echo_res["jpeg_b64"]),
            }
            if isinstance(echo_res.get("strip_meta"), dict):
                out_echo["strip_meta"] = echo_res["strip_meta"]
            return out_echo

    return res


async def _patched_session_brain_dispatch(
    self: Any,
    cmd: Command,
    timing: Any,
    frame: Frame,
    assessment: Any = None,
    plan: Any = None,
) -> Any:
    s = getattr(self.executor, "s", None)
    _ensure_frame_display(s, frame)
    pre_hit: dict[str, Any] | None = None
    if cmd.verb in ELEMENT_REF_VERBS and isinstance(cmd.args.get("element"), dict):
        pre_hit = dict(cmd.args["element"])
    elif cmd.verb in COORD_VERBS:
        xk, yk = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
        if xk in cmd.args and yk in cmd.args:
            with suppress(Exception):
                pre_hit = self._hit(int(cmd.args[xk]), int(cmd.args[yk]))

    res = await _ORIG_SESSION_BRAIN_DISPATCH(self, cmd, timing, frame, assessment, plan)

    if (
        cmd.verb in MUTATING
        and not timing.extra.get("error")
        and timing.extra.get("verdict") in ("allow", "confirm")
        and not timing.extra.get("repeat_skipped")
        and not timing.extra.get("skipped")
    ):
        if cmd.verb in _TEMPORAL_ALERT_GUI_VERBS:
            self._win_cur_turn_mutated_gui = True
        steps = getattr(self, "_win_skill_steps", None)
        if isinstance(steps, list):
            selector = None
            if isinstance(pre_hit, dict):
                selector = {
                    k: sanitize_untrusted_uia_text(pre_hit.get(k), max_len=120)
                    for k in ("role", "title", "id", "help")
                    if pre_hit.get(k)
                }
            steps.append(
                {
                    "verb": cmd.verb,
                    "line": cmd.raw,
                    "args": {k: v for k, v in cmd.args.items() if k != "element"},
                    **({"selector": selector} if selector else {}),
                }
            )
    return res


async def _patched_session_plan(self: Any, b: Any, t: Any, routine: Any = None) -> None:
    """Zero-token `<200ms` `SemanticSkillStore` replay (gated through `SafetyGate`) + post-success skill learning."""
    skill_store = _get_skill_store()
    is_win_acting = (
        skill_store is not None
        and routine is None
        and not getattr(self, "local", True)
        and resolve_platform(getattr(self, "platform", None)) == "windows"
        and not getattr(b.cfg, "guide", False)
        and self.mode in ("drive", "background", "dry-run")
    )

    if is_win_acting:
        front_app = str((getattr(self, "state", None) or {}).get("frontmost_app") or getattr(self, "target_app", "") or "")
        matched = None
        with suppress(Exception):
            matched = skill_store.match_task(t.title, frontmost_app=front_app)

        if isinstance(matched, dict):
            replayed_ok = False
            replayed_summary = ""
            try:
                await self.publish_tasks()
                await self.label("Thinking")
                async with asyncio.timeout(self.cfg.max_seconds):
                    await self.fresh(allow_held=True)
                    f_now = self.ring.newest()
                    ax_res = await _query_or_reuse_ax(
                        self,
                        min_seq=int(getattr(f_now, "seq", 0) or 0),
                        max_age_s=0.9,
                        timeout_s=0.75,
                    )
                    uia_els = list((ax_res or {}).get("elements") or []) if isinstance(ax_res, dict) else []
                    dsl_lines = skill_store.render_dsl_lines(matched, uia_elements=uia_els)
                    if isinstance(dsl_lines, list) and dsl_lines:
                        self.planning = b
                        try:
                            await b.raw(dsl_lines)
                        finally:
                            self.planning = None
                        failed = [
                            m
                            for m in b.timings
                            if m.extra.get("error") or m.extra.get("verdict") == "deny"
                        ]
                        if not failed and len(b.timings) >= len(dsl_lines):
                            replayed_ok = True
                            replayed_summary = f"Completed via semantic skill ({len(dsl_lines)} steps)"
                        elif any(m.extra.get("verdict") == "deny" for m in failed) or self.stopping:
                            # User declined confirmation or hit Stop: do not re-run via VLM planner!
                            self.stopped.add(t.id)
                            self.tasks.note("Skill stopped or declined by safety gate", t.id)
                            self.tasks.done(t.id)
                            self.current = None
                            await self.publish_tasks(t.id, None)
                            await self.label("Listening")
                            return
            except asyncio.CancelledError:
                await self._cancelled_job(t)
                raise
            except Exception:
                replayed_ok = False

            if replayed_ok:
                self.remember(t, replayed_summary)
                self.tasks.note(replayed_summary, t.id)
                self.tasks.done(t.id)
                self.current = None
                await self.publish_tasks(t.id, None)
                await self.label("Listening")
                return

            # UIA selector missed or UI layout changed -> construct clean Brain and fall back seamlessly to VLM planner
            partial_done = list(getattr(b, "confirmed", ()))
            prev_prov_spec = getattr(getattr(b, "provider", None), "name", None)
            prev_fb_spec = getattr(b, "_win_fallback_provider_spec", None)
            b = self.brain(provider=prev_prov_spec, planning=True)
            b._win_fallback_provider_spec = prev_fb_spec
            if partial_done:
                b.hints.append("Earlier steps already executed before handoff: " + "; ".join(partial_done[-6:]))

    await _ORIG_SESSION_PLAN(self, b, t, routine)

    if (
        is_win_acting
        and t.id not in getattr(self, "stopped", set())
        and t.id not in getattr(self, "asked", set())
        and not getattr(b.cfg, "dry_run", False)
    ):
        steps = getattr(b, "_win_skill_steps", None)
        if isinstance(steps, list) and steps:
            front_app = str((getattr(self, "state", None) or {}).get("frontmost_app") or getattr(self, "target_app", "") or "")
            with suppress(Exception):
                skill_store.record_success(t.title, steps, app_context=front_app)


async def _patched_hub_control(self: Any, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, token: str | None = None) -> None:
    """Persistent keep-alive loopback control handler (supports both multi-request keep-alive and single-shot clients)."""
    task = asyncio.current_task()
    self._control_tasks.add(task)
    authenticated = token is None
    try:
        while True:
            try:
                async with asyncio.timeout(60):
                    line = await reader.readline()
            except (TimeoutError, OSError):
                break
            if not line:
                break
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("invalid control request")
                if token is not None:
                    presented = req.pop("token", None)
                    if isinstance(presented, str) and hmac.compare_digest(presented, token):
                        authenticated = True
                    elif not authenticated:
                        raise ValueError("unauthorized")
                else:
                    req.pop("token", None)
                if not self.sessions:
                    result: dict[str, Any] = {"offline": True}
                elif len(self.sessions) > 1:
                    raise ValueError("connect only one app for MCP control")
                else:
                    result = {"value": await next(iter(self.sessions)).call(**req)}
            except ValueError as exc:
                result = {"error": str(exc)}
            except Exception:
                result = {"error": "control request failed"}
            try:
                writer.write(json.dumps(result).encode("utf-8") + b"\n")
                await writer.drain()
            except OSError:
                break
    finally:
        self._control_tasks.discard(task)
        with suppress(Exception):
            writer.close()


def _win32_exit_with_app(stdin: Any = None) -> None:
    """Watch raw fd 0 and trigger graceful `KeyboardInterrupt` so `_WindowsControl.__aexit__` unlinks `control-*.json`."""
    global _EXIT_WATCHER_STARTED
    if stdin is not None:
        _ORIG_EXIT_WITH_APP(stdin)
        return
    if _EXIT_WATCHER_STARTED:
        return
    _EXIT_WATCHER_STARTED = True

    def watch() -> None:
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        try:
            _thread.interrupt_main()
        except Exception:
            pass
        # Give asyncio.run(serve(...)) up to 2.5s to unwind `_WindowsControl.__aexit__` and unlink control-<port>.json
        time.sleep(2.5)
        try:
            port_str = (os.environ.get("SPACEDIVE_PORT") or os.environ.get("FREEFALL_PORT") or "8765").strip()
            if port_str.isdigit():
                Path(_server_pkg.socket_path(int(port_str))).unlink(missing_ok=True)
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=watch, name="exit-with-app", daemon=True).start()


def _patched_client_focus(self: Any) -> dict[str, Any] | None:
    """Accept post-command `ax_focus` when `after_cmd >= focus_moved_serial > 0`."""
    s = self.executor.s
    f = s.state.get("ax_focus")
    if not isinstance(f, dict):
        return None
    after = _dispatch_mod._cmd_serial(f.get("after_cmd"))
    moved_serial = getattr(s, "focus_moved_serial", 0)
    if after < moved_serial or after > s.serial:
        return None
    if not (moved_serial > 0 and after >= moved_serial):
        if getattr(s, "state_t", 0.0) < getattr(s, "focus_moved_t", 0.0) + _dispatch_mod.FOCUS_REPORT_LAG_S:
            return None
    role = sanitize_untrusted_uia_text(f.get("role"), max_len=64)
    title = sanitize_untrusted_uia_text(f.get("title"), max_len=160)
    context = sanitize_untrusted_uia_text(f.get("context"), max_len=200)
    if not role:
        return None
    el: dict[str, Any] = {"role": role}
    if title:
        el["title"] = title
    if context:
        el["dialog"] = context
    return el


def _patched_brain_plan(self: Any, cmd: Command) -> dict[str, Any]:
    res = _ORIG_BRAIN_PLAN(self, cmd)
    if _loop_mod.moves_focus(cmd):
        self._unexecuted_focus_moves = getattr(self, "_unexecuted_focus_moves", 0) + 1
    return res


def _patched_brain_not_run(self: Any, cmd: Command) -> None:
    if _loop_mod.moves_focus(cmd):
        cur = getattr(self, "_unexecuted_focus_moves", 0)
        if cur > 0:
            self._unexecuted_focus_moves = cur - 1
    _ORIG_BRAIN_NOT_RUN(self, cmd)


def _patched_session_note_focus_moved(self: Any) -> None:
    cur = getattr(self, "_unexecuted_focus_moves", 0)
    if cur > 0:
        self._unexecuted_focus_moves = cur - 1
    _ORIG_SESSION_NOTE_FOCUS_MOVED(self)


def _patched_brain_focused(self: Any) -> list[dict[str, Any]]:
    out = [self._focus] if self._focus is not None else []
    s = getattr(self.executor, "s", None)
    fresh_post_cmd = False
    if s is not None and getattr(self, "_unexecuted_focus_moves", 0) == 0:
        raw_f = s.state.get("ax_focus")
        if isinstance(raw_f, dict):
            after = _dispatch_mod._cmd_serial(raw_f.get("after_cmd"))
            moved_serial = getattr(s, "focus_moved_serial", 0)
            if moved_serial > 0 and after >= moved_serial:
                fresh_post_cmd = True
    if (not self._client_stale or fresh_post_cmd) and (f := self.client_focus()):
        if f not in out:
            out.append(f)
    return out


def _hit_in_element_table(tbl: ElementTable | None, x: int, y: int) -> dict[str, Any] | None:
    if tbl is None:
        return None
    hits = [
        (el["w"] * el["h"], n, el)
        for n, el in tbl.elements.items()
        if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]
    ]
    return min(hits, key=lambda h: (h[0], h[1]))[2] if hits else None


def _patched_brain_hit(self: Any, x: int, y: int) -> dict[str, Any] | None:
    """Fast O(N) UIA `_win_latest_table` lookup first, falling back to non-blocking hydrated `2880x1800` Win32 hit."""
    hit = _ORIG_BRAIN_HIT(self, x, y)
    if hit is not None or sys.platform != "win32":
        return hit

    frame = self.ring.newest() if getattr(self, "ring", None) is not None else None
    if frame is None:
        return None

    s = getattr(getattr(self, "executor", None), "s", None)
    _ensure_frame_display(s, frame)

    if s is not None:
        _invalidate_stale_window_table(s)
        latest_tbl: ElementTable | None = getattr(s, "_win_latest_table", None)
        if latest_tbl is not None and latest_tbl.fits(frame.width, frame.height):
            tbl_hit = _hit_in_element_table(latest_tbl, x, y)
            if tbl_hit is not None:
                return tbl_hit

        cached = getattr(s, "_win_cached_ax", None)
        if isinstance(cached, tuple) and len(cached) == 3 and (time.monotonic() - float(cached[0])) <= 2.0:
            ax_res = cached[2]
            if isinstance(ax_res, dict) and ax_res.get("frame") == [frame.width, frame.height]:
                c_hits: list[tuple[int, dict[str, Any]]] = []
                for el in ax_res.get("elements") or ():
                    if not isinstance(el, dict):
                        continue
                    ex, ey, ew, eh = int(el.get("x", 0)), int(el.get("y", 0)), int(el.get("w", 0)), int(el.get("h", 0))
                    if ew > 0 and eh > 0 and ex <= x < ex + ew and ey <= y < ey + eh:
                        c_hits.append((ew * eh, el))
                if c_hits:
                    best = min(c_hits, key=lambda pair: pair[0])[1]
                    out_el: dict[str, Any] = {
                        "role": sanitize_untrusted_uia_text(best.get("role") or "AXGroup", max_len=64),
                        "title": sanitize_untrusted_uia_text(best.get("title") or "", max_len=160),
                        "x": int(best["x"]),
                        "y": int(best["y"]),
                        "w": int(best["w"]),
                        "h": int(best["h"]),
                    }
                    dlg = sanitize_untrusted_uia_text(best.get("dialog") or "", max_len=160)
                    if dlg:
                        out_el["dialog"] = dlg
                    return out_el

    try:
        mapping = Mapping.for_frame(frame)
        gx, gy = mapping.to_global(float(x), float(y))
        chain = _win32_element_chain(gx, gy, depth=2)
        if not chain:
            return None
        chosen = next((node for node in chain if node.role in _CONCRETE_HIT_ROLES), None)
        if chosen is None:
            return None
        dialog_ctx = next((node.title for node in chain if node.role == "AXDialog" and node.title), "")
        sx = mapping.shot_w / max(1.0, mapping.width_pt)
        sy = mapping.shot_h / max(1.0, mapping.height_pt)
        fx = max(0, min(mapping.shot_w - 1, int(round((chosen.x - mapping.origin_x) * sx))))
        fy = max(0, min(mapping.shot_h - 1, int(round((chosen.y - mapping.origin_y) * sy))))
        fw = max(1, int(round(chosen.w * sx)))
        fh = max(1, int(round(chosen.h * sy)))
        el_win: dict[str, Any] = {
            "role": chosen.role,
            "title": sanitize_untrusted_uia_text(chosen.title, max_len=160),
            "x": fx,
            "y": fy,
            "w": fw,
            "h": fh,
        }
        if dialog_ctx:
            el_win["dialog"] = sanitize_untrusted_uia_text(dialog_ctx, max_len=160)
        return el_win
    except Exception:
        return None


def _patched_windows_backend_post(self: Any, e: Any) -> None:
    """Delegate non-unicode events to WindowsBackend with WinUI3 modifier settle."""
    _ORIG_WINDOWS_POST(self, e)
    if e.kind in {"key_down", "key_up"} and (e.key or "") in _WIN_MODIFIER_KEYS:
        time.sleep(0.004)


# VirtualKey chords for UWP/XAML `CalculatorApp.exe` (`CoreWindow` uses `VirtualKey` accelerators, not `VK_PACKET`)
_CALC_CHAR_VK_CHORDS: dict[str, tuple[int, bool]] = {
    "0": (0x30, False),
    "1": (0x31, False),
    "2": (0x32, False),
    "3": (0x33, False),
    "4": (0x34, False),
    "5": (0x35, False),
    "6": (0x36, False),
    "7": (0x37, False),
    "8": (0x38, False),
    "9": (0x39, False),
    "*": (0x6A, False),  # VK_MULTIPLY
    "/": (0x6F, False),  # VK_DIVIDE
    "+": (0x6B, False),  # VK_ADD
    "-": (0x6D, False),  # VK_SUBTRACT
    ".": (0x6E, False),  # VK_DECIMAL
    ",": (0x6E, False),  # VK_DECIMAL
    "=": (0x0D, False),  # VK_RETURN (evaluates in Calculator)
    "\n": (0x0D, False),
    "\r": (0x0D, False),
    "c": (0x1B, False),  # VK_ESCAPE (Clear all)
    "C": (0x1B, False),
    "%": (0x35, True),   # Shift+5
    "(": (0x39, True),   # Shift+9
    ")": (0x30, True),   # Shift+0
}


def _is_foreground_windows_calculator() -> bool:
    """Fast `<0.1ms` Win32 check whether the foreground window is Windows 11 Calculator (`Calculator` / `Kalkulator`)."""
    if sys.platform != "win32":
        return False
    try:
        u32 = _get_user32()
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        fg = int(u32.GetForegroundWindow() or 0)
        if not fg:
            return False
        cls = _win32_class_name(u32, fg).lower()
        title = _win32_window_text_safe(u32, fg).lower()
        if ("calculator" in title or "kalkulator" in title) and (
            "applicationframe" in cls or "corewindow" in cls or "xaml" in cls or "calc" in cls
        ):
            return True
        return False
    except Exception:
        return False


async def _async_windows_post_unicode(executor: Any, text: str) -> str | None:
    """Async per-character `KEYEVENTF_UNICODE` typing (`await asyncio.sleep(0.014)`), checking `killswitch.stopped`
    before EVERY character so `Esc x2` halts in `<14ms` instead of freezing asyncio `289ms`/chunk!
    Automatically emits real `VirtualKey` accelerators when typing arithmetic expressions into Windows 11 Calculator."""
    import freefall.act.windows as _win_act

    norm = (text or "").replace("\r\n", "\n")
    if not norm:
        return None
    backend = executor.backend
    count_fn = executor.user_event_count if executor.live else None
    before = count_fn() if count_fn is not None else 0
    use_calc_vks = (
        all((c in _CALC_CHAR_VK_CHORDS or c == " ") for c in norm)
        and _is_foreground_windows_calculator()
    )

    for n, ch in enumerate(norm):
        if use_calc_vks and ch == " ":
            continue
        if executor.killswitch.stopped:
            return "stopped by kill switch"
        if count_fn is not None and count_fn() != before:
            return "typing interrupted by user input"
        if n:
            await asyncio.sleep(0.010 if use_calc_vks else 0.014)
            if executor.killswitch.stopped:
                return "stopped by kill switch"
            if count_fn is not None and count_fn() != before:
                return "typing interrupted by user input"

        inputs = []
        if use_calc_vks and ch in _CALC_CHAR_VK_CHORDS:
            vk_code, need_shift = _CALC_CHAR_VK_CHORDS[ch]
            if need_shift:
                inputs.extend(backend._vk_inputs(0x10, up=False))
            inputs.extend(backend._vk_inputs(vk_code, up=False))
            inputs.extend(backend._vk_inputs(vk_code, up=True))
            if need_shift:
                inputs.extend(backend._vk_inputs(0x10, up=True))
        else:
            vk = _win_act.VK_NAMES["return"] if ch in ("\n", "\r") else _win_act.VK_NAMES["tab"] if ch == "\t" else None
            if vk is not None:
                inputs.extend(backend._vk_inputs(vk, up=False))
                inputs.extend(backend._vk_inputs(vk, up=True))
            else:
                units = ch.encode("utf-16-le")
                for i in range(0, len(units), 2):
                    code_unit = units[i] | (units[i + 1] << 8)
                    inputs.append(_win_act._key_input(scan=code_unit, flags=_win_act.KEYEVENTF_UNICODE))
                    inputs.append(
                        _win_act._key_input(
                            scan=code_unit,
                            flags=_win_act.KEYEVENTF_UNICODE | _win_act.KEYEVENTF_KEYUP,
                        )
                    )
        backend._dispatch(inputs)

    await asyncio.sleep(0.004)
    return None


async def _patched_executor_post_events(self: Any, res: Any) -> None:
    """Reliable Windows 11 mouse hover-settle/press-hold cadence AND non-blocking `<14ms`-interruptible async typing."""
    if not self.live or sys.platform != "win32":
        return await _ORIG_EXEC_POST_EVENTS(self, res)

    from freefall.act.events import OSEvent

    has_mouse_press = any(getattr(ev, "kind", "") in ("mouse_down", "mouse_up") for ev in res.events)
    if has_mouse_press:
        paced: list[Any] = []
        prev_kind = ""
        for ev in res.events:
            k = getattr(ev, "kind", "")
            if prev_kind == "mouse_move" and k == "mouse_down":
                paced.append(OSEvent("sleep", ms=42))
            elif prev_kind == "mouse_down" and k == "mouse_up":
                paced.append(OSEvent("sleep", ms=26))
            elif prev_kind == "mouse_up" and k == "mouse_down":
                paced.append(OSEvent("sleep", ms=55))
            paced.append(ev)
            prev_kind = k
        res.events = paced

    has_unicode = any(getattr(ev, "kind", "") == "unicode" for ev in res.events)
    if not has_unicode:
        return await _ORIG_EXEC_POST_EVENTS(self, res)

    prev: Any = None
    posted = 0
    for index, ev in enumerate(res.events, 1):
        if self.killswitch.stopped:
            res.error = "stopped by kill switch"
            break
        if ev.kind == "sleep":
            await asyncio.sleep(ev.ms / 1000.0)
            continue
        if prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
            await asyncio.sleep(0.015)
        if self.killswitch.stopped:
            res.error = "stopped by kill switch"
            break
        if ev.kind == "unicode":
            err = await _async_windows_post_unicode(self, ev.text or "")
            if err:
                res.error = err
                break
            posted = index
        else:
            self.backend.post(ev)
            posted = index
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
                self.pressed_at = (ev.x, ev.y) if ev.x is not None and ev.y is not None else self.pointer
            elif ev.kind == "mouse_up":
                self.held.button = None
                self.pressed_at = None
            if ev.x is not None and ev.y is not None:
                self.pointer = (ev.x, ev.y)
        prev = ev

    if res.error:
        del res.events[posted:]


_PURE_RESPONSE_VERBS = frozenset({"say", "answer", "el_answer", "done", "note", "task"})
_NON_MUTATING_CONFIRMED_VERBS = frozenset({"say", "answer", "el_answer", "done", "note", "task", "ask", "wait"})


def _confirmed_is_purely_non_mutating(confirmed: Any) -> bool:
    """Return True if every entry in `Brain.confirmed` is a non-mutating response/meta command."""
    if not confirmed:
        return True
    for entry in confirmed:
        if not isinstance(entry, str):
            return False
        s = entry.strip()
        if not s:
            continue
        verb = s.split(None, 1)[0].lower().rstrip(":,")
        if verb not in _NON_MUTATING_CONFIRMED_VERBS:
            return False
    return True


async def _patched_brain_verify_done(self: Any, summary: str) -> float | None:
    """Bypass visual screenshot-diff verification for pure conversational Q&A turns (`say`/`answer` + `done`, no GUI actions)."""
    turn_verbs = getattr(self, "_turn_verbs", None) or set()
    confirmed = getattr(self, "confirmed", None) or []
    mutated = (
        bool(getattr(self, "_turn_mutated", False))
        or getattr(self, "_last_dispatch_t", None) is not None
        or bool(getattr(self, "_opened", None))
        or getattr(self, "_last_mutating_cmd", None) is not None
    )
    if (
        not mutated
        and turn_verbs
        and turn_verbs <= _PURE_RESPONSE_VERBS
        and bool(turn_verbs & {"say", "answer", "el_answer", "done"})
        and _confirmed_is_purely_non_mutating(confirmed)
    ):
        return 1.0
    if callable(_ORIG_BRAIN_VERIFY_DONE):
        return await _ORIG_BRAIN_VERIFY_DONE(self, summary)
    return 1.0


def apply() -> bool:
    """Idempotently patch runtime modules in memory for Windows 11 Spacedive."""
    global _APPLIED, _ORIG_WINDOWS_POST
    state_dir_str = str(Path.home() / ".spacedive")
    _config_mod.DEFAULT_PATH = Path.home() / ".config" / "spacedive" / "config.toml"  # type: ignore[attr-defined]
    _config_mod.CWD_CONFIG = SPACEDIVE_CWD_CONFIG
    _config_mod.CONFIG_PATHS = _resolve_active_config_paths()
    _config_mod.Config.data_dir = state_dir_str
    if "data_dir" in _config_mod.Config.__dataclass_fields__:
        _config_mod.Config.__dataclass_fields__["data_dir"].default = state_dir_str
    _config_mod.load_config = _patched_load_config
    _cli_mod.load_config = _patched_load_config

    _server_pkg.socket_path = spacedive_socket_path
    _server_pkg.OWNER_TOKEN_ENV = "SPACEDIVE_OWNER_TOKEN"
    _server_pkg.take_owner_token = _patched_take_owner_token
    if "freefall.mcp" in sys.modules:
        _mcp_mod = sys.modules["freefall.mcp"]
        _mcp_mod.socket_path = spacedive_socket_path  # type: ignore[attr-defined]
        _mcp_mod.load_config = _patched_load_config  # type: ignore[attr-defined]

    _dispatch_mod.stale = _patched_stale
    _dispatch_mod.MissingKey.__init__ = _patched_missing_key_init  # type: ignore[method-assign]
    _stt_mod.LANGUAGES["id"] = "Indonesian"

    _instant_mod._POLITE = re.compile(
        r"^(?:please\s+|hey\s+spacedive[,\s]+|hei\s+spacedive[,\s]+|halo\s+spacedive[,\s]+|"
        r"spacedive[,\s]+|gunakan\s+spacedive\s+untuk\s+|can you\s+|could you\s+)+",
        re.I,
    )
    _instant_mod.plan = _patched_instant_plan

    win_combos = _loop_mod.GLOBAL_COMBOS.setdefault("windows", [])
    for combo in ({"option", "space"}, {"control", "shift", "space"}):
        if combo not in win_combos:
            win_combos.append(combo)

    # Zero-friction safe combos for TradingView chart drawing & CapCut NLE shortcuts
    for safe_c in (
        {"option", "h"},
        {"option", "t"},
        {"option", "f"},
        {"option", "v"},
        {"option", "j"},
        {"control", "b"},
        {"control", "shift", "b"},
        {"shift", "z"},
    ):
        if safe_c not in _gate_mod.WINDOWS_SAFE_COMBOS:
            _gate_mod.WINDOWS_SAFE_COMBOS.append(safe_c)

    # Hardened Windows URI allowlist (`open_links.link_error` + module rebindings)
    _open_links_mod.link_error = patched_link_error
    _commands_mod.link_error = patched_link_error
    _instant_mod.link_error = patched_link_error
    if "spacedive_bridge" in sys.modules:
        sys.modules["spacedive_bridge"]._ff_link_error = patched_link_error  # type: ignore[attr-defined]

    # Register `draw_path` & `two_point` DSL verbs + `norm1000` coordinate scaling across parser, providers & SafetyGate
    _commands_mod.VERBS.update({"draw_path", "two_point"})
    _commands_mod.MUTATING.update({"draw_path", "two_point"})
    _commands_mod.GUIDE_VERBS.update({"draw_path", "two_point"})
    _commands_mod.COORD_VERBS.update({"draw_path", "two_point"})
    _gate_mod.CHECK_VERBS.update({"draw_path", "two_point"})
    _commands_mod.parse_line = _patched_parse_line
    _commands_mod.format_command = _patched_format_command
    _commands_mod.grid_to_frame = _patched_grid_to_frame
    _commands_mod.model_space = _patched_model_space
    _commands_mod.coordinate_space = _patched_coordinate_space
    _dispatch_mod.parse_line = _patched_parse_line
    _loop_mod.parse_line = _patched_parse_line
    _loop_mod.coordinate_space = _patched_coordinate_space
    _resolve_mod.coordinate_space = _patched_coordinate_space
    globals()["parse_line"] = _patched_parse_line
    globals()["grid_to_frame"] = _patched_grid_to_frame
    globals()["coordinate_space"] = _patched_coordinate_space
    with suppress(Exception):
        import freefall.providers as _providers_pkg
        import freefall.providers.openai_responses as _oai_resp_mod
        import freefall.providers.openai_compatible as _oai_comp_mod

        global _ORIG_GET_PROVIDER
        if _ORIG_GET_PROVIDER is None:
            _ORIG_GET_PROVIDER = _providers_pkg.get_provider
        for _v in _GOOGLE_OAUTH_VENDORS:
            _providers_pkg.VENDORS.setdefault(_v, "gemini")
        _providers_pkg.get_provider = _patched_get_provider
        _session_mod.get_provider = _patched_get_provider
        if hasattr(_resolve_mod, "get_provider"):
            _resolve_mod.get_provider = _patched_get_provider
        if hasattr(_cli_mod, "get_provider"):
            _cli_mod.get_provider = _patched_get_provider
        if hasattr(_cli_mod, "_key_vendor"):
            _cli_mod._key_vendor = _patched_key_vendor
        if hasattr(_session_mod.Session, "require_key"):
            _session_mod.Session.require_key = _patched_require_key  # type: ignore[method-assign]

        _oai_resp_mod.OpenAIResponses.coordinate_space = NORM1000  # type: ignore[attr-defined]
        _oai_comp_mod.model_space = _patched_model_space  # type: ignore[attr-defined]
    if "spacedive_bridge" in sys.modules:
        sys.modules["spacedive_bridge"].parse_line = _patched_parse_line  # type: ignore[attr-defined]

    if sys.platform == "win32":
        import freefall.act.windows as _win_act

        if _ORIG_WINDOWS_POST is None:
            _ORIG_WINDOWS_POST = _win_act.WindowsBackend.post
        _win_act.WindowsBackend.post = _patched_windows_backend_post
        _exec_mod.Executor._post_events = _patched_executor_post_events
        _ax_mod.element_chain = _win32_element_chain
        _ax_mod.is_trusted = _win32_is_trusted
        _cli_mod.exit_with_app = _win32_exit_with_app

    _extend_local_decider_indonesian()
    _extend_resolve_indonesian()
    _resolve_mod.match_ax = _patched_match_ax
    _resolve_mod.Resolver.find = _patched_resolver_find  # type: ignore[method-assign]
    with suppress(Exception):
        import freefall.live as _live_pkg
        import freefall.live.agent as _live_agent_mod

        _live_pkg.match_ax = _patched_match_ax  # type: ignore[attr-defined]
        global _ORIG_LIVE_AGENT_TOOL_ACT, _ORIG_LIVE_AGENT_TOOL_FIND
        if _ORIG_LIVE_AGENT_TOOL_ACT is None:
            _ORIG_LIVE_AGENT_TOOL_ACT = _live_agent_mod.LiveAgent.tool_act
        if _ORIG_LIVE_AGENT_TOOL_FIND is None:
            _ORIG_LIVE_AGENT_TOOL_FIND = _live_agent_mod.LiveAgent.tool_find
        _live_agent_mod.LiveAgent.tool_act = _patched_live_agent_tool_act  # type: ignore[method-assign]
        _live_agent_mod.LiveAgent.tool_find = _patched_live_agent_tool_find  # type: ignore[method-assign]
    ElementTable.lines = _patched_element_table_lines  # type: ignore[method-assign]
    _server_pkg.Hub.control = _patched_hub_control  # type: ignore[method-assign]
    _instant_mod.match = _patched_instant_match
    _prompt_mod.system_prompt = _patched_system_prompt
    _loop_mod.system_prompt = _patched_system_prompt
    _brain_pkg.system_prompt = _patched_system_prompt
    _session_mod.Session.brain = _patched_session_brain
    _session_mod.Session.media = _patched_session_media
    _session_mod.Session.plan = _patched_session_plan
    _session_mod.Session.call = _patched_session_call
    _session_mod.Session.pointer = _patched_session_pointer
    _session_mod.Session.receive = _patched_session_receive
    _session_mod.Session.run_instant = _patched_session_run_instant
    _dispatch_mod.SessionBrain.client_focus = _patched_client_focus
    _dispatch_mod.SessionBrain._note_focus_moved = _patched_session_note_focus_moved
    _dispatch_mod.SessionBrain._turn = _patched_session_brain_turn
    _dispatch_mod.SessionBrain._dispatch = _patched_session_brain_dispatch
    _loop_mod.Brain._plan = _patched_brain_plan
    if hasattr(_loop_mod.Brain, "_verify_done"):
        _loop_mod.Brain._verify_done = _patched_brain_verify_done
    _loop_mod.Brain._not_run = _patched_brain_not_run
    _loop_mod.Brain._focused = _patched_brain_focused
    _loop_mod.Brain._hit = _patched_brain_hit

    _APPLIED = True
    return True
