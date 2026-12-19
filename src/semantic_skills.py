"""Parameterized Semantic Skill Memory (`SemanticSkillStore`) for Spacedive.

Implements Agent Workflow Memory (`AWM`) + OS-Copilot `FRIDAY`-style reusable UI skills
persisted at `~/.spacedive/spacedive-skills.json`:
- Atomic temp-file + `msvcrt.locking` cross-process file synchronization.
- Runtime secret scrubbing + sensitive/destructive task & password-field refusal.
- `<2 ms` bilingual (Indonesian + English) multi-word slot pattern matcher (`{query}`, `{target}`,
  `{app}`, `{url}`) supporting spaces, digits, and punctuation (no single-word `isalpha()` limit).
- Resilient semantic step induction anchored to `open`, `press` key chords, `type` slot templates,
  and UIA element selectors (`role`, `title`, `auto_id`) — never brittle raw pixels unless no UIA
  selector existed on that step.
- Live UIA resolution in `render_dsl_lines(...)`: dynamically maps UIA selectors to current screen
  elements and returns `None` whenever a required UIA element is missing so the caller seamlessly
  hands off to the VLM planner.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Iterator
from urllib.parse import quote as _url_quote, quote_plus as _url_quote_plus

try:
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None  # type: ignore

try:
    from freefall.redact import redact as _ff_redact
except ImportError:
    _FALLBACK_SECRET_RX = re.compile(
        r"(?:\bsk-[A-Za-z0-9_\-]{8,}|\bAIza[0-9A-Za-z_\-]{30,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"
        r"|\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{6,}|[?&](?:key|api_key|token|secret)=[^&\s\"']+)",
        re.IGNORECASE,
    )

    def _ff_redact(text: str) -> str:
        if not isinstance(text, str) or not text:
            return ""
        return _FALLBACK_SECRET_RX.sub("[redacted]", text)


MAX_SKILLS = 200
MAX_STEPS_PER_SKILL = 32
MAX_SLOT_CHARS = 200

_POLITE_PREFIX_RX = re.compile(
    r"^(?:tolong|coba|bisa(?:kah)?|mohon|silakan|please|can\s+you|could\s+you|would\s+you|"
    r"hey\s+spacedive|hei\s+spacedive|halo\s+spacedive|spacedive|gunakan\s+spacedive\s+untuk|hey\s+alice|alice)[,\s]+",
    re.IGNORECASE,
)

_SENSITIVE_OR_RISKY_RX = re.compile(
    r"\b(?:password|passwd|passcode|kata\s+sandi|sandi|pin\b|otp\b|cvv\b|2fa\b|secret|api[_\s-]?key|"
    r"access[_\s-]?token|private[_\s-]?key|token\b|auth\b|login\b|sign\s*in\b|credit\s+card|kartu\s+kredit|"
    r"rekening|transfer\s+saldo|bayar\b|beli\b|checkout\b|purchase\b|order\b|sell\b|long\b|short\b|"
    r"withdraw\b|hapus\s+permanen|delete\s+permanently|format\s+disk|kosongkan\s+recycle)\b",
    re.IGNORECASE,
)

_SLOT_TOKEN_RX = re.compile(r"\{(query|target|app|url)\}")
_LITERAL_WORD_RX = re.compile(r"[A-Za-z0-9]{2,}")
_APP_PAREN_PROC_RX = re.compile(r"\(([A-Za-z0-9_. -]{2,48})\)\s*$")
_URL_TARGET_RX = re.compile(r"^(?:https?://|spotify:|ms-settings:|mailto:)", re.IGNORECASE)
_QUERY_FILLER_PREFIX_RX = re.compile(r"^(?:lagu|musik|video|vidio|film|song|track|music)\s+", re.IGNORECASE)


def _normalize_app_context(raw_app: str) -> str:
    """Normalize dynamic window titles like '.Feast - Nina (Spotify)' -> 'Spotify'."""
    s = _ff_redact((raw_app or "").strip())
    if not s:
        return ""
    m = _APP_PAREN_PROC_RX.search(s)
    if m:
        proc = m.group(1).strip()
        if proc.lower().endswith(".exe"):
            proc = proc[:-4]
        return proc[:64]
    low = s.lower()
    for known, canonical in (
        ("spotify", "Spotify"),
        ("tradingview", "TradingView"),
        ("microsoft edge", "msedge"),
        ("google chrome", "chrome"),
        ("visual studio code", "Code"),
        ("whatsapp", "WhatsApp"),
        ("paint", "mspaint"),
        ("notepad", "Notepad"),
        ("settings", "SystemSettings"),
    ):
        if known in low:
            return canonical
    # Fallback: take last dash-separated app segment or strip .Root
    if " - " in s:
        s = s.rsplit(" - ", 1)[-1].strip()
    if s.lower().endswith(".root"):
        s = s[:-5]
    if s.lower().endswith(".exe"):
        s = s[:-4]
    return s[:64]


def _extract_step_slots(steps: list[dict[str, Any]]) -> set[str]:
    """Return the set of all `{slot}` token names actually referenced inside normalized skill steps."""
    used: set[str] = set()
    for st in steps:
        if not isinstance(st, dict):
            continue
        for field in ("target", "text"):
            val = st.get(field)
            if isinstance(val, str):
                used.update(_SLOT_TOKEN_RX.findall(val))
    return used


def _trace_has_undo_or_backtrack(steps: list[dict[str, Any]]) -> bool:
    """Return True if an executed trace contains Undo / Ctrl+Z recovery steps (poor skill candidate)."""
    for st in steps:
        if not isinstance(st, dict):
            continue
        kind = str(st.get("kind") or "").lower()
        if kind == "press":
            combo = str(st.get("combo") or "").strip().lower()
            if combo in ("control+z", "ctrl+z", "cmd+z", "meta+z"):
                return True
        sel = st.get("selector")
        if isinstance(sel, dict):
            title = str(sel.get("title") or "").strip().lower()
            auto_id = str(sel.get("auto_id") or "").strip().lower()
            if title in ("undo", "urungkan") or auto_id in ("undo", "undobutton"):
                return True
    return False


def _has_literal_anchor(pattern: str) -> bool:
    """Return True only if `pattern` keeps at least 1 real literal word (>=2 alnum chars) after stripping slot tokens.

    Prevents bare-wildcard patterns like `"{query}"` or `"{query} {target}"` from hijacking arbitrary user prompts!
    """
    if not isinstance(pattern, str):
        return False
    stripped = _SLOT_TOKEN_RX.sub(" ", pattern)
    return bool(_LITERAL_WORD_RX.search(stripped))

# Canonical bilingual intent families -> extract slots and synthesize bilingual alias patterns
_BILINGUAL_FAMILIES: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = (
    # Play media on app: "putar {query} di spotify" <-> "play {query} on spotify"
    (
        "play_in_app",
        re.compile(
            r"^(?:putar|mainkan|setel|dengarkan|play|stream|listen\s+to)"
            r"(?:\s+(?:lagu|musik|playlist|track|song|music|video))?\s+"
            r"(?P<query>.+?)\s+(?:di|pada|lewat|via|on|in|using)\s+(?P<app>[A-Za-z0-9 ._+-]{2,40})$",
            re.IGNORECASE,
        ),
        (
            "putar {query} di {app_lit}",
            "mainkan {query} di {app_lit}",
            "setel {query} di {app_lit}",
            "play {query} on {app_lit}",
            "play {query} in {app_lit}",
        ),
    ),
    # Search in app: "cari {query} di chrome" / "cari {query} di {app}"
    (
        "search_in_app",
        re.compile(
            r"^(?:cari|temukan|telusuri|search(?:\s+for)?|find|look\s+up)\s+"
            r"(?P<query>.+?)\s+(?:di|pada|lewat|on|in|at|using)\s+(?P<app>[A-Za-z0-9 ._+-]{2,40})$",
            re.IGNORECASE,
        ),
        (
            "cari {query} di {app_lit}",
            "telusuri {query} di {app_lit}",
            "search {query} on {app_lit}",
            "search {query} in {app_lit}",
            "find {query} in {app_lit}",
        ),
    ),
    # Type / write in app: "ketik {query} di notepad" <-> "type {query} in notepad"
    (
        "type_in_app",
        re.compile(
            r"^(?:ketik|tulis|buat\s+catatan|type|write)\s+"
            r"(?P<query>.+?)\s+(?:di|pada|in|on|into)\s+(?P<app>[A-Za-z0-9 ._+-]{2,40})$",
            re.IGNORECASE,
        ),
        (
            "ketik {query} di {app_lit}",
            "tulis {query} di {app_lit}",
            "type {query} in {app_lit}",
            "write {query} in {app_lit}",
        ),
    ),
    # Open URL in app/browser
    (
        "open_url",
        re.compile(
            r"^(?:buka|kunjungi|pergi\s+ke|open|go\s+to|navigate\s+to)\s+"
            r"(?P<url>https?://\S+|[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/\S*)?)"
            r"(?:\s+(?:di|pada|on|in)\s+(?P<app>[A-Za-z0-9 ._+-]{2,40}))?$",
            re.IGNORECASE,
        ),
        (
            "buka {url}",
            "open {url}",
        ),
    ),
    # Two-slot replace / transform: "ganti {query} menjadi {target}" <-> "replace {query} with {target}"
    (
        "replace_two_slot",
        re.compile(
            r"^(?:ganti|ubah|tukar|replace|change)\s+"
            r"(?P<query>.+?)\s+(?:menjadi|jadi|dengan|with|to|into)\s+(?P<target>.+)$",
            re.IGNORECASE,
        ),
        (
            "ganti {query} menjadi {target}",
            "ubah {query} jadi {target}",
            "replace {query} with {target}",
            "change {query} to {target}",
        ),
    ),
    # In-app search without app suffix: "cari {query}" / "search {query}"
    (
        "search_only",
        re.compile(
            r"^(?:cari|temukan|telusuri|search(?:\s+for)?|find)\s+(?P<query>.+)$",
            re.IGNORECASE,
        ),
        (
            "cari {query}",
            "search {query}",
            "find {query}",
        ),
    ),
)

_ROLE_ALIASES = {
    "button": "AXButton",
    "axbutton": "AXButton",
    "textfield": "AXTextField",
    "axtextfield": "AXTextField",
    "edit": "AXTextField",
    "searchfield": "AXSearchField",
    "axsearchfield": "AXSearchField",
    "search": "AXSearchField",
    "textarea": "AXTextArea",
    "axtextarea": "AXTextArea",
    "document": "AXTextArea",
    "menuitem": "AXMenuItem",
    "axmenuitem": "AXMenuItem",
    "menubutton": "AXMenuButton",
    "axmenubutton": "AXMenuButton",
    "tab": "AXTab",
    "axtab": "AXTab",
    "link": "AXLink",
    "axlink": "AXLink",
    "checkbox": "AXCheckBox",
    "axcheckbox": "AXCheckBox",
    "radiobutton": "AXRadioButton",
    "axradiobutton": "AXRadioButton",
    "combobox": "AXComboBox",
    "axcombobox": "AXComboBox",
    "cell": "AXCell",
    "axcell": "AXCell",
    "row": "AXRow",
    "axrow": "AXRow",
    "listitem": "AXRow",
    "slider": "AXSlider",
    "axslider": "AXSlider",
}


def _clean_task_phrase(text: str) -> str:
    s = " ".join((text or "").strip().split())
    s = s.rstrip(".!? ")
    for _ in range(2):
        nxt = _POLITE_PREFIX_RX.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    return s


def _is_safe_public_text(text: str, max_len: int = 512) -> bool:
    if not isinstance(text, str):
        return False
    s = text.strip()
    if not s or len(s) > max_len:
        return False
    if any(ord(ch) < 32 for ch in s):
        return False
    if _ff_redact(s) != s:
        return False
    if _SENSITIVE_OR_RISKY_RX.search(s):
        return False
    return True


def _quote_dsl(value: str) -> str:
    clean = value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return f'"{clean}"'


def _normalize_role(role: Any) -> str:
    raw = str(role or "").strip()
    if not raw:
        return ""
    mapped = _ROLE_ALIASES.get(raw.lower().replace(" ", "").replace("_", ""))
    if mapped:
        return mapped
    return raw


def _compile_pattern_regex(pattern: str) -> tuple[re.Pattern[str], int]:
    """Compile a pattern like `putar {query} di spotify` into a fast anchored regex + literal specificity."""
    norm_pat = " ".join(pattern.strip().lower().split())
    parts: list[str] = ["^"]
    pos = 0
    literal_chars = 0
    for idx, m in enumerate(_SLOT_TOKEN_RX.finditer(norm_pat)):
        lit = norm_pat[pos : m.start()]
        if lit:
            literal_chars += len(lit.strip())
            tokens = [re.escape(tok) for tok in lit.split(" ") if tok]
            prefix_ws = r"\s+" if (lit.startswith(" ") and pos > 0) else ""
            suffix_ws = r"\s+" if lit.endswith(" ") else ""
            parts.append(prefix_ws + r"\s+".join(tokens) + suffix_ws)
        slot_name = m.group(1)
        trailing = norm_pat[m.end() :].strip()
        # Non-greedy multi-word capture when followed by literal suffix, greedy at end of pattern
        quant = ".+?" if trailing else ".+"
        parts.append(f"(?P<{slot_name}_{idx}>{quant})")
        pos = m.end()

    tail = norm_pat[pos:]
    if tail:
        literal_chars += len(tail.strip())
        tokens = [re.escape(tok) for tok in tail.split(" ") if tok]
        prefix_ws = r"\s+" if (tail.startswith(" ") and pos > 0) else ""
        parts.append(prefix_ws + r"\s+".join(tokens))

    parts.append("$")
    return re.compile("".join(parts), re.IGNORECASE), literal_chars


def _extract_uia_selector(raw_step: dict[str, Any]) -> dict[str, str] | None:
    """Extract normalized `(role, title, auto_id)` selector from any UIA/element/step dict."""
    cand_sources: list[dict[str, Any]] = []
    for key in ("selector", "uia", "element", "hit", "target_element"):
        sub = raw_step.get(key)
        if isinstance(sub, dict):
            cand_sources.append(sub)
    cand_sources.append(raw_step)

    for src in cand_sources:
        if src.get("is_password") is True or src.get("password") is True:
            return {"__blocked__": "password"}
        role = _normalize_role(src.get("role") or src.get("control_type"))
        title = str(
            src.get("title")
            or src.get("label")
            or src.get("el_name")
            or src.get("placeholder")
            or src.get("help")
            or ""
        ).strip()
        # Note: only use `name` from nested element dicts so we don't confuse `open`'s app `name` with a button title
        if not title and src is not raw_step:
            title = str(src.get("name") or "").strip()
        auto_id = str(src.get("auto_id") or src.get("automation_id") or src.get("id") or "").strip()
        if _SENSITIVE_OR_RISKY_RX.search(f"{title} {auto_id}"):
            return {"__blocked__": "sensitive"}
        if role and (title or auto_id):
            sel: dict[str, str] = {"role": role}
            if title:
                sel["title"] = _ff_redact(title[:160])
            if auto_id:
                sel["auto_id"] = _ff_redact(auto_id[:160])
            return sel
        if auto_id:
            return {"role": role or "AXButton", "auto_id": _ff_redact(auto_id[:160])}
    return None


def _parse_dsl_line_to_step_dict(line: str) -> dict[str, Any] | None:
    s = (line or "").strip()
    if not s:
        return None
    m_open = re.match(r'^open\s+"((?:[^"\\]|\\.)*)"$', s, re.IGNORECASE)
    if m_open:
        return {"verb": "open", "target": m_open.group(1).replace('\\"', '"').replace("\\\\", "\\")}
    m_type = re.match(r'^type\s+"((?:[^"\\]|\\.)*)"$', s, re.IGNORECASE)
    if m_type:
        return {"verb": "type", "text": m_type.group(1).replace('\\"', '"').replace("\\\\", "\\")}
    m_press = re.match(r"^(?:press|key|hotkey)\s+(?!#\d+\b)([A-Za-z0-9_+.-]+)$", s, re.IGNORECASE)
    if m_press:
        return {"verb": "press", "combo": m_press.group(1).lower()}
    m_wait = re.match(r"^wait\s+(\d{1,5})$", s, re.IGNORECASE)
    if m_wait:
        return {"verb": "wait", "ms": int(m_wait.group(1))}
    m_click = re.match(r"^(click|double)\s+(-?\d+)\s+(-?\d+)(?:\s+(left|right|middle))?$", s, re.IGNORECASE)
    if m_click:
        return {
            "verb": m_click.group(1).lower(),
            "x": int(m_click.group(2)),
            "y": int(m_click.group(3)),
            "button": (m_click.group(4) or "left").lower(),
        }
    return None


def _parameterize_string(raw_val: str, slots: dict[str, str]) -> str:
    out = raw_val
    # Replace longest slot value first so overlapping substrings don't clobber each other.
    # Also match URL-encoded (%20 / +) variants and filler-stripped media queries ("lagu nina" -> "nina").
    for slot_key, slot_val in sorted(slots.items(), key=lambda kv: len(kv[1]), reverse=True):
        if not slot_val:
            continue
        candidates: list[str] = [slot_val]
        q_pct = _url_quote(slot_val, safe="")
        q_plus = _url_quote_plus(slot_val)
        for enc in (q_pct, q_plus):
            if enc and enc not in candidates:
                candidates.append(enc)
        stripped = _QUERY_FILLER_PREFIX_RX.sub("", slot_val).strip()
        if stripped and len(stripped) >= 2 and stripped.lower() != slot_val.lower():
            candidates.append(stripped)
            for enc in (_url_quote(stripped, safe=""), _url_quote_plus(stripped)):
                if enc and enc not in candidates:
                    candidates.append(enc)
        for cand in sorted(candidates, key=len, reverse=True):
            pattern = re.compile(re.escape(cand), re.IGNORECASE)
            nxt = pattern.sub("{" + slot_key + "}", out)
            if nxt != out:
                out = nxt
                break
    return out


class SemanticSkillStore:
    """Persistent, thread/process-safe parameterized UI skill memory (`~/.spacedive/spacedive-skills.json`)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else (Path.home() / ".spacedive" / "spacedive-skills.json")
        self._lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self._mem_lock = threading.RLock()
        self._cached_stat: tuple[int, int] | None = None
        self._skills: list[dict[str, Any]] = []
        self._compiled: list[tuple[re.Pattern[str], int, str, dict[str, Any]]] = []

    @contextmanager
    def _interprocess_file_lock(self) -> Iterator[None]:
        if msvcrt is None:
            yield
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._lock_path, "a+b")
        locked = False
        try:
            fh.seek(0)
            if os.path.getsize(self._lock_path) == 0:
                fh.write(b"\x00")
                fh.flush()
            fh.seek(0)
            deadline = time.perf_counter() + 2.0
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.perf_counter() >= deadline:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                        locked = True
                        break
                    time.sleep(0.005)
            yield
        finally:
            if locked:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass

    def _rebuild_compiled_index_unlocked(self, skills: list[dict[str, Any]]) -> None:
        compiled: list[tuple[re.Pattern[str], int, str, dict[str, Any]]] = []
        for sk in skills:
            if not isinstance(sk, dict):
                continue
            steps = sk.get("steps")
            used_slots = _extract_step_slots(steps) if isinstance(steps, list) else set()
            pats = sk.get("patterns")
            if not isinstance(pats, list) or not pats:
                p0 = sk.get("pattern")
                pats = [p0] if isinstance(p0, str) and p0.strip() else []
            for pat in pats:
                if not isinstance(pat, str) or not pat.strip():
                    continue
                if not _has_literal_anchor(pat):
                    continue
                declared_slots = set(_SLOT_TOKEN_RX.findall(pat))
                # Never index a parameterized pattern whose declared {slots} are NOT grounded in steps!
                if declared_slots and not declared_slots.issubset(used_slots):
                    continue
                try:
                    rx, spec = _compile_pattern_regex(pat)
                    compiled.append((rx, spec, pat, sk))
                except re.error:
                    continue
        # Rank higher-specificity patterns first, then higher success_count / newer timestamp
        compiled.sort(
            key=lambda item: (
                item[1],
                int(item[3].get("success_count") or 1),
                float(item[3].get("updated_at") or 0.0),
            ),
            reverse=True,
        )
        self._skills = skills
        self._compiled = compiled

    def _ensure_loaded(self) -> None:
        with self._mem_lock:
            try:
                st = self.path.stat()
                sig = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                self._cached_stat = None
                self._skills = []
                self._compiled = []
                return

            if self._cached_stat == sig:
                return

            try:
                raw_text = self.path.read_text(encoding="utf-8")
                payload = json.loads(raw_text) if raw_text.strip() else {}
                skills_raw = payload.get("skills") if isinstance(payload, dict) else payload
                skills = [s for s in skills_raw if isinstance(s, dict)] if isinstance(skills_raw, list) else []
            except Exception:
                skills = []

            self._cached_stat = sig
            self._rebuild_compiled_index_unlocked(skills)

    def _save_skills_atomic(self, skills: list[dict[str, Any]]) -> bool:
        payload = {
            "version": 1,
            "updated_at": round(time.time(), 3),
            "skills": skills[:MAX_SKILLS],
        }
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        scrubbed = _ff_redact(serialized)
        if scrubbed != serialized:
            # Never persist any payload where redaction found a live credential
            return False

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.parent / f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as tf:
            tf.write(scrubbed)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(tmp_path, self.path)
        try:
            st = self.path.stat()
            self._cached_stat = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            self._cached_stat = None
        self._rebuild_compiled_index_unlocked(payload["skills"])
        return True

    def _induce_patterns_and_slots(
        self,
        clean_task: str,
        executed_steps: list[dict[str, Any]],
    ) -> tuple[str, list[str], dict[str, str]]:
        """Induce canonical pattern + bilingual aliases + extracted slot values from task & executed steps."""
        # 0. If caller explicitly passed a template containing `{query}` / `{target}` / `{app}` / `{url}`, keep it!
        explicit_slots = _SLOT_TOKEN_RX.findall(clean_task)
        if explicit_slots:
            norm_tmpl = " ".join(clean_task.lower().split())
            return norm_tmpl, [norm_tmpl], {s: "{" + s + "}" for s in explicit_slots}

        # Collect concrete typed strings and opened app names from executed steps for data-flow grounding
        typed_values: list[str] = []
        opened_targets: list[str] = []
        for st in executed_steps:
            if not isinstance(st, dict):
                continue
            line_parsed = _parse_dsl_line_to_step_dict(str(st.get("line") or st.get("raw") or ""))
            src = line_parsed if line_parsed is not None else st
            args = src.get("args") if isinstance(src.get("args"), dict) else {}
            verb = str(src.get("verb") or src.get("action") or src.get("op") or "").lower()
            if verb in ("type", "el_type", "bg_type", "uia_type", "write"):
                tval = str(src.get("text") or args.get("text") or "").strip()
                if len(tval) >= 2:
                    typed_values.append(tval)
            elif verb in ("open",):
                oval = str(
                    src.get("target") or src.get("name") or src.get("app") or src.get("text") or args.get("name") or ""
                ).strip()
                if len(oval) >= 2:
                    opened_targets.append(oval)

        # 1. Match canonical bilingual intent families
        for _fam, rx, alias_templates in _BILINGUAL_FAMILIES:
            m = rx.match(clean_task)
            if not m:
                continue
            gd = m.groupdict()
            slots: dict[str, str] = {}
            for k in ("query", "target", "url"):
                v = (gd.get(k) or "").strip().strip("\"'")
                if v:
                    slots[k] = v
            app_raw = (gd.get("app") or "").strip().strip("\"'")
            app_lit = app_raw.lower()

            # Check if `open` step itself opens a generic variable app vs this fixed app
            parameterize_app = False
            if app_raw and opened_targets:
                # Keep specific app patterns like "putar {query} di spotify" as primary, AND add "{app}" variant
                # only when steps contain nothing app-specific (pure open + shortcut + type).
                pass

            patterns: list[str] = []
            for tmpl in alias_templates:
                if "{app_lit}" in tmpl:
                    if not app_lit:
                        continue
                    rendered = tmpl.replace("{app_lit}", app_lit)
                else:
                    rendered = tmpl
                if rendered not in patterns:
                    patterns.append(rendered)

            if parameterize_app and app_raw:
                slots["app"] = app_raw

            primary = patterns[0] if patterns else clean_task.lower()
            # Prefer exact language order of user's input as primary pattern
            low_task = clean_task.lower()
            for pat in patterns:
                first_word = pat.split(" ", 1)[0]
                if low_task.startswith(first_word + " "):
                    primary = pat
                    break
            return primary, patterns, slots

        # 2. Data-flow slot induction from typed strings / quoted spans inside task_text
        slots = {}
        templated = clean_task.lower()
        slot_names = ["query", "target"]
        slot_idx = 0

        for tval in typed_values:
            if slot_idx >= len(slot_names):
                break
            tclean = tval.strip()
            if len(tclean) < 2:
                continue
            m_sub = re.search(re.escape(tclean), templated, re.IGNORECASE)
            if m_sub:
                sname = slot_names[slot_idx]
                slots[sname] = tclean
                templated = templated[: m_sub.start()] + "{" + sname + "}" + templated[m_sub.end() :]
                slot_idx += 1

        if not slots:
            for qm in re.finditer(r'["\']([^"\']{2,120})["\']', clean_task):
                if slot_idx >= len(slot_names):
                    break
                val = qm.group(1).strip()
                sname = slot_names[slot_idx]
                slots[sname] = val
                templated = re.sub(re.escape(qm.group(0).lower()), "{" + sname + "}", templated, count=1)
                slot_idx += 1

        templated = " ".join(templated.split())
        return templated, [templated], slots

    def _normalize_step_for_storage(
        self,
        raw_step: dict[str, Any],
        slots: dict[str, str],
    ) -> dict[str, Any] | None:
        if not isinstance(raw_step, dict):
            return None

        # Allow callers to pass `{"line": ..., "element": ...}` while keeping any attached UIA metadata
        merged = dict(raw_step)
        if isinstance(raw_step.get("line") or raw_step.get("raw"), str) and not raw_step.get("verb") and not raw_step.get("action"):
            parsed = _parse_dsl_line_to_step_dict(str(raw_step.get("line") or raw_step.get("raw")))
            if parsed:
                for pk, pv in parsed.items():
                    merged.setdefault(pk, pv)

        args = merged.get("args") if isinstance(merged.get("args"), dict) else {}
        verb = str(merged.get("verb") or merged.get("action") or merged.get("op") or merged.get("kind") or "").strip().lower()

        if verb in ("done", "finish", "say", "note", "task", "inspect", "point_at", "el_point"):
            return None

        # 1. `open` step
        if verb == "open":
            target = str(
                merged.get("target")
                or merged.get("name")
                or merged.get("app")
                or merged.get("text")
                or args.get("name")
                or args.get("text")
                or ""
            ).strip()
            if not _is_safe_public_text(target, 200):
                return None
            # Refuse UNC or raw script paths in skill memory
            if target.startswith("\\\\") or re.search(r"\.(?:bat|cmd|ps1|vbs|js|hta|reg|msi|exe|scr|com)$", target, re.I):
                return None
            return {"kind": "open", "target": _parameterize_string(target, slots)}

        # 2. Keyboard chord / key `press` (when NOT an element press)
        combo_raw = merged.get("combo") or merged.get("key") or args.get("combo") or args.get("key")
        if not combo_raw and isinstance(merged.get("keys") or args.get("keys"), list):
            keys_list = merged.get("keys") or args.get("keys")
            combo_raw = "+".join(str(k).strip().lower() for k in keys_list if str(k).strip())

        if verb in ("press", "key", "hotkey", "keypress") and isinstance(combo_raw, str) and combo_raw.strip():
            combo = combo_raw.strip().lower()
            if not re.match(r"^[a-z0-9_+.-]{1,48}$", combo):
                return None
            return {"kind": "press", "combo": combo}

        # 3. Check for UIA element selector on click / press / focus / type steps
        sel = _extract_uia_selector(merged)
        if sel is not None and "__blocked__" in sel:
            return "__BLOCKED__"  # type: ignore[return-value]

        if verb in ("type", "el_type", "bg_type", "uia_type", "write"):
            text_val = str(merged.get("text") or merged.get("text_template") or args.get("text") or "").strip()
            if not _is_safe_public_text(text_val, 300):
                return "__BLOCKED__"  # type: ignore[return-value]
            tmpl_val = _parameterize_string(text_val, slots)
            if sel is not None:
                return {"kind": "uia_type", "selector": sel, "text": tmpl_val}
            return {"kind": "type", "text": tmpl_val}

        if verb in ("focus", "el_focus", "uia_focus"):
            if sel is None:
                return None
            return {"kind": "uia_focus", "selector": sel}

        if verb in ("click", "double", "double_click", "press", "el_press", "bg_click", "uia_click", "ax_act"):
            is_double = verb in ("double", "double_click") or int(merged.get("count") or args.get("count") or 1) == 2
            button = str(merged.get("button") or args.get("button") or "left").lower()
            if button not in ("left", "right", "middle"):
                button = "left"
            if sel is not None:
                step_out: dict[str, Any] = {"kind": "uia_click", "selector": sel}
                if is_double:
                    step_out["double"] = True
                if button != "left":
                    step_out["button"] = button
                return step_out

            # Fallback ONLY when zero UIA metadata existed on this step
            x_val = merged.get("x", args.get("x"))
            y_val = merged.get("y", args.get("y"))
            if isinstance(x_val, (int, float)) and isinstance(y_val, (int, float)):
                px_out: dict[str, Any] = {
                    "kind": "pixel_click",
                    "x": int(round(float(x_val))),
                    "y": int(round(float(y_val))),
                    "fallback_pixel": True,
                }
                if is_double:
                    px_out["double"] = True
                if button != "left":
                    px_out["button"] = button
                return px_out
            return None

        if verb == "wait":
            ms = int(merged.get("ms") or args.get("ms") or 200)
            return {"kind": "wait", "ms": max(20, min(5000, ms))}

        if verb in ("scroll", "bg_scroll"):
            dx = int(round(float(merged.get("dx") or args.get("dx") or 0)))
            dy = int(round(float(merged.get("dy") or args.get("dy") or 0)))
            if dx == 0 and dy == 0:
                return None
            sc_out: dict[str, Any] = {"kind": "scroll", "dx": dx, "dy": dy}
            if sel is not None:
                sc_out["selector"] = sel
            return sc_out

        return None

    def record_success(
        self,
        task_text: str,
        executed_steps: list[dict[str, Any]],
        app_context: str = "",
    ) -> bool:
        """Induce and atomically persist a parameterized UI skill from a successful task."""
        clean_task = _clean_task_phrase(task_text)
        if not _is_safe_public_text(clean_task, 400):
            return False
        if not isinstance(executed_steps, list) or not executed_steps:
            return False
        clean_app = _normalize_app_context(app_context)

        primary_pattern, patterns, slots = self._induce_patterns_and_slots(clean_task, executed_steps)
        patterns = [p for p in patterns if isinstance(p, str) and _is_safe_public_text(p, 400) and _has_literal_anchor(p)]
        if not patterns:
            return False
        if not (_is_safe_public_text(primary_pattern, 400) and _has_literal_anchor(primary_pattern)):
            primary_pattern = patterns[0]

        norm_steps: list[dict[str, Any]] = []
        semantic_anchor_count = 0
        for raw_st in executed_steps:
            if len(norm_steps) >= MAX_STEPS_PER_SKILL:
                break
            st = self._normalize_step_for_storage(raw_st, slots)
            if st == "__BLOCKED__":  # type: ignore[comparison-overlap]
                return False
            if st is None:
                continue
            if st["kind"] in ("open", "press", "type", "uia_click", "uia_type", "uia_focus"):
                semantic_anchor_count += 1
            norm_steps.append(st)

        if not norm_steps or semantic_anchor_count == 0:
            return False
        if _trace_has_undo_or_backtrack(norm_steps):
            return False

        # Strict slot-grounding validation: every {slot} declared in patterns MUST appear in norm_steps!
        used_step_slots = _extract_step_slots(norm_steps)
        patterns = [
            p for p in patterns
            if not (declared := set(_SLOT_TOKEN_RX.findall(p))) or declared.issubset(used_step_slots)
        ]
        if not patterns:
            return False
        primary_declared = set(_SLOT_TOKEN_RX.findall(primary_pattern))
        if primary_declared and not primary_declared.issubset(used_step_slots):
            primary_pattern = patterns[0]
        grounded_slot_names = sorted(used_step_slots)

        starts_with_open = norm_steps[0]["kind"] == "open"
        skill_key = f"{primary_pattern.lower()}|{(clean_app.lower() if not starts_with_open else '*')}"
        skill_id = "sk_" + hashlib.sha1(skill_key.encode("utf-8")).hexdigest()[:12]
        now_ts = round(time.time(), 3)

        with self._mem_lock:
            with self._interprocess_file_lock():
                self._cached_stat = None
                self._ensure_loaded()
                existing_skills = list(self._skills)

                updated = False
                for idx, sk in enumerate(existing_skills):
                    if sk.get("id") == skill_id:
                        merged_pats = list(dict.fromkeys([*patterns, *(sk.get("patterns") or [])]))
                        existing_skills[idx] = {
                            "id": skill_id,
                            "pattern": primary_pattern,
                            "patterns": merged_pats,
                            "slot_names": grounded_slot_names,
                            "app_context": clean_app,
                            "starts_with_open": starts_with_open,
                            "steps": norm_steps,
                            "success_count": int(sk.get("success_count") or 1) + 1,
                            "fail_count": 0,
                            "updated_at": now_ts,
                        }
                        updated = True
                        break

                if not updated:
                    existing_skills.insert(
                        0,
                        {
                            "id": skill_id,
                            "pattern": primary_pattern,
                            "patterns": patterns,
                            "slot_names": grounded_slot_names,
                            "app_context": clean_app,
                            "starts_with_open": starts_with_open,
                            "steps": norm_steps,
                            "success_count": 1,
                            "fail_count": 0,
                            "updated_at": now_ts,
                        },
                    )

                existing_skills.sort(
                    key=lambda s: (int(s.get("success_count") or 1), float(s.get("updated_at") or 0.0)),
                    reverse=True,
                )
                return self._save_skills_atomic(existing_skills[:MAX_SKILLS])

    def record_failure(self, skill_id: str, max_failures: int = 2) -> bool:
        """Increment failure count for `skill_id` and auto-evict broken skills after `max_failures`."""
        sid = (skill_id or "").strip()
        if not sid:
            return False
        with self._mem_lock:
            with self._interprocess_file_lock():
                self._cached_stat = None
                self._ensure_loaded()
                existing_skills = list(self._skills)
                changed = False
                kept: list[dict[str, Any]] = []
                for sk in existing_skills:
                    if sk.get("id") == sid:
                        fails = int(sk.get("fail_count") or 0) + 1
                        changed = True
                        if fails >= max(1, int(max_failures)):
                            # Evict broken/stale skill
                            continue
                        updated_sk = dict(sk)
                        updated_sk["fail_count"] = fails
                        updated_sk["updated_at"] = round(time.time(), 3)
                        kept.append(updated_sk)
                    else:
                        kept.append(sk)
                if not changed:
                    return False
                return self._save_skills_atomic(kept[:MAX_SKILLS])

    def match_task(self, text: str, frontmost_app: str = "") -> dict[str, Any] | None:
        """<2ms bilingual pattern matcher extracting multi-word slot parameters."""
        clean_query = _clean_task_phrase(text)
        if not _is_safe_public_text(clean_query, 400):
            return None

        self._ensure_loaded()
        fg_low = _normalize_app_context(frontmost_app).lower()

        with self._mem_lock:
            compiled_snapshot = list(self._compiled)

        best_match: tuple[float, str, dict[str, str], dict[str, Any]] | None = None
        for rx, specificity, pat_str, sk in compiled_snapshot:
            if not _has_literal_anchor(pat_str):
                continue
            m = rx.match(clean_query)
            if not m:
                continue

            sk_app = _normalize_app_context(str(sk.get("app_context") or "")).lower()
            starts_open = bool(sk.get("starts_with_open"))
            # If the skill is strictly in-app (no `open` step & no app name in pattern) and a different app is frontmost
            if not starts_open and sk_app and fg_low and (sk_app not in fg_low and fg_low not in sk_app):
                # Allow only if pattern itself names sk_app
                if sk_app not in pat_str.lower():
                    continue

            params: dict[str, str] = {}
            valid_slots = True
            for gk, gv in m.groupdict().items():
                slot_name = gk.rsplit("_", 1)[0]
                val = " ".join((gv or "").strip().strip("\"'").split())
                if not _is_safe_public_text(val, MAX_SLOT_CHARS):
                    valid_slots = False
                    break
                params[slot_name] = val

            if not valid_slots:
                continue

            app_bonus = 25.0 if (sk_app and fg_low and (sk_app in fg_low or fg_low in sk_app)) else 0.0
            rank_score = float(specificity) + app_bonus + min(20.0, float(sk.get("success_count") or 1) * 1.5)
            if best_match is None or rank_score > best_match[0]:
                best_match = (rank_score, pat_str, params, sk)

        if best_match is None:
            return None

        _, matched_pat, params, sk = best_match
        return {
            "skill_id": str(sk.get("id") or ""),
            "pattern": matched_pat,
            "canonical_pattern": str(sk.get("pattern") or matched_pat),
            "app_context": str(sk.get("app_context") or ""),
            "params": params,
            "steps": list(sk.get("steps") or []),
            "skill": sk,
        }

    @staticmethod
    def _resolve_live_uia_element(
        selector: dict[str, Any],
        uia_elements: list[dict[str, Any]] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(selector, dict) or not isinstance(uia_elements, list) or not uia_elements:
            return None

        want_role = _normalize_role(selector.get("role"))
        want_title = str(selector.get("title") or "").strip().lower()
        want_id = str(selector.get("auto_id") or "").strip().lower()

        best_el: dict[str, Any] | None = None
        best_score = 0.0

        for el in uia_elements:
            if not isinstance(el, dict) or el.get("enabled") is False:
                continue
            if el.get("is_password") is True or el.get("password") is True:
                continue
            try:
                ex, ey, ew, eh = int(el["x"]), int(el["y"]), int(el["w"]), int(el["h"])
            except (KeyError, TypeError, ValueError):
                continue
            if ew <= 0 or eh <= 0:
                continue

            el_role = _normalize_role(el.get("role"))
            el_id = str(el.get("auto_id") or el.get("id") or "").strip().lower()
            el_titles = [
                str(el.get(k) or "").strip().lower()
                for k in ("title", "label", "placeholder", "help")
                if str(el.get(k) or "").strip()
            ]
            if _SENSITIVE_OR_RISKY_RX.search(" ".join([el_id, *el_titles])):
                continue

            role_exact = bool(want_role and el_role == want_role)
            role_text_compat = want_role in ("AXTextField", "AXSearchField", "AXTextArea") and el_role in (
                "AXTextField",
                "AXSearchField",
                "AXTextArea",
            )
            role_ok = (not want_role) or role_exact or role_text_compat

            score = 0.0
            if want_id and el_id and el_id == want_id and role_ok:
                score = 100.0 + (10.0 if role_exact else 0.0)
                if want_title and want_title in el_titles:
                    score += 15.0
            elif want_title and role_ok:
                if want_title in el_titles:
                    score = 85.0 + (10.0 if role_exact else 0.0)
                elif any(want_title in t or (len(t) >= 4 and t in want_title) for t in el_titles):
                    score = 62.0 + (8.0 if role_exact else 0.0)

            if score > best_score:
                best_score = score
                best_el = {"x": ex, "y": ey, "w": ew, "h": eh, "n": el.get("n"), "raw": el}

        return best_el if best_score >= 60.0 else None

    @staticmethod
    def _render_template_text(template: str, params: dict[str, Any], *, url_encode: bool = False) -> str | None:
        is_url_tmpl = url_encode or bool(_URL_TARGET_RX.match(template or ""))

        def _repl(m: re.Match[str]) -> str:
            key = m.group(1)
            if key not in params:
                raise KeyError(key)
            val = str(params[key]).strip()
            if not _is_safe_public_text(val, MAX_SLOT_CHARS):
                raise ValueError(key)
            if is_url_tmpl and key != "url":
                return _url_quote(val, safe="")
            return val

        try:
            rendered = _SLOT_TOKEN_RX.sub(_repl, template)
        except (KeyError, ValueError):
            return None
        return rendered if _is_safe_public_text(rendered, 320) else None

    def render_dsl_lines(
        self,
        matched: dict[str, Any],
        uia_elements: list[dict[str, Any]] | None = None,
    ) -> list[str] | None:
        """Resolve parameterized skill steps against `matched['params']` and live `uia_elements`.

        Returns `None` whenever a required UIA element is not currently visible so the caller
        seamlessly falls back to the VLM planner.
        """
        if not isinstance(matched, dict):
            return None
        steps = matched.get("steps")
        params = matched.get("params") if isinstance(matched.get("params"), dict) else {}
        if not isinstance(steps, list) or not steps:
            return None

        lines: list[str] = []
        for st in steps:
            if not isinstance(st, dict):
                return None
            kind = str(st.get("kind") or "").lower()

            if kind == "open":
                target = self._render_template_text(str(st.get("target") or ""), params)
                if not target:
                    return None
                lines.append(f"open {_quote_dsl(target)}")

            elif kind == "press":
                combo = str(st.get("combo") or "").strip().lower()
                if not re.match(r"^[a-z0-9_+.-]{1,48}$", combo):
                    return None
                lines.append(f"press {combo}")

            elif kind == "type":
                txt = self._render_template_text(str(st.get("text") or ""), params)
                if not txt:
                    return None
                lines.append(f"type {_quote_dsl(txt)}")

            elif kind in ("uia_click", "uia_focus", "uia_type"):
                resolved = self._resolve_live_uia_element(st.get("selector") or {}, uia_elements)
                if resolved is None:
                    # Required UIA element is not visible on screen -> hand off to VLM planner!
                    return None
                cx = int(resolved["x"] + resolved["w"] // 2)
                cy = int(resolved["y"] + resolved["h"] // 2)

                if kind == "uia_type":
                    txt = self._render_template_text(str(st.get("text") or ""), params)
                    if not txt:
                        return None
                    lines.append(f"click {cx} {cy}")
                    lines.append(f"type {_quote_dsl(txt)}")
                elif kind == "uia_focus":
                    lines.append(f"click {cx} {cy}")
                else:
                    button = str(st.get("button") or "left").lower()
                    if st.get("double"):
                        lines.append(f"double {cx} {cy}")
                    elif button in ("right", "middle"):
                        lines.append(f"click {cx} {cy} {button}")
                    else:
                        lines.append(f"click {cx} {cy}")

            elif kind == "pixel_click":
                cx = int(st.get("x") or 0)
                cy = int(st.get("y") or 0)
                button = str(st.get("button") or "left").lower()
                if st.get("double"):
                    lines.append(f"double {cx} {cy}")
                elif button in ("right", "middle"):
                    lines.append(f"click {cx} {cy} {button}")
                else:
                    lines.append(f"click {cx} {cy}")

            elif kind == "wait":
                ms = max(20, min(5000, int(st.get("ms") or 200)))
                lines.append(f"wait {ms}")

            elif kind == "scroll":
                dx = int(st.get("dx") or 0)
                dy = int(st.get("dy") or 0)
                sel = st.get("selector")
                if isinstance(sel, dict) and sel:
                    resolved = self._resolve_live_uia_element(sel, uia_elements)
                    if resolved is None:
                        return None
                    cx = int(resolved["x"] + resolved["w"] // 2)
                    cy = int(resolved["y"] + resolved["h"] // 2)
                else:
                    cx, cy = 960, 600
                lines.append(f"scroll {cx} {cy} {dx} {dy}")

            else:
                return None

        return lines if lines else None
