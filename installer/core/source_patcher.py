"""Non-destructive, reversible EUFI hook injector for user main.cpp / .ino files.

Never overwrites or modifies user code lines: strictly inserts tagged lines
(`// [eufi-managed]`) for #include <EufiFramework.h>, eufi.begin(), and eufi.loop(),
and removes ONLY those tagged lines on uninstall.

Hardened (Phase 6) for:
- UTF-8 BOM preservation (inserts #include after BOM, never before)
- CRLF and LF line-ending preservation
- C++ comments (// and /* */), regular strings, and C++11 raw strings R"delim(...)delim"
- Top-level scope detection (ignores methods inside classes/structs/namespaces)
- Ambiguous multiple top-level definitions (e.g. #ifdef branches) -> warns instead of guessing
"""

from __future__ import annotations

import re

SOURCE_MANAGED_TAG = "// [eufi-managed]"
_RAW_STR_PREFIX_RE = re.compile(r'R"([A-Za-z0-9_]{0,16})\(')


def strip_eufi_from_source(source_text: str) -> str:
    """Remove only EUFI-managed injected lines, leaving all user code (and UTF-8 BOM) untouched."""
    has_bom = source_text.startswith("\ufeff")
    body = source_text[1:] if has_bom else source_text
    lines = body.splitlines(keepends=True)
    kept = [ln for ln in lines if SOURCE_MANAGED_TAG not in ln]
    result = "".join(kept)
    return ("\ufeff" + result) if has_bom else result


def _mask_comments_and_strings_keep_offsets(text: str, *, mask_strings: bool = True) -> str:
    """Replace comments (and optionally string/char/raw-string interiors) with spaces, preserving offsets & newlines."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False
    raw_end_seq: str | None = None

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if raw_end_seq is not None:
            if text.startswith(raw_end_seq, i):
                end_len = len(raw_end_seq)
                out.append(" " * (end_len - 1) + '"' if mask_strings else raw_end_seq)
                i += end_len
                raw_end_seq = None
                continue
            out.append(ch if ch in ("\r", "\n") or not mask_strings else " ")
            i += 1
            continue

        if in_line_comment:
            if ch in ("\r", "\n"):
                in_line_comment = False
                out.append(ch)
            else:
                out.append(" ")
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.append("  ")
                i += 1
            elif ch in ("\r", "\n"):
                out.append(ch)
            else:
                out.append(" ")
        elif in_single:
            if ch == "\\" and i + 1 < n:
                out.append("  " if mask_strings else text[i : i + 2])
                i += 1
            elif ch == "'":
                in_single = False
                out.append("'")
            else:
                out.append(ch if ch in ("\r", "\n") or not mask_strings else " ")
        elif in_double:
            if ch == "\\" and i + 1 < n:
                out.append("  " if mask_strings else text[i : i + 2])
                i += 1
            elif ch == '"':
                in_double = False
                out.append('"')
            else:
                out.append(ch if ch in ("\r", "\n") or not mask_strings else " ")
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                out.append("  ")
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                out.append("  ")
                i += 1
            elif ch == "R" and nxt == '"':
                rm = _RAW_STR_PREFIX_RE.match(text, i)
                if rm:
                    delim = rm.group(1)
                    raw_end_seq = f"){delim}\""
                    prefix_len = rm.end() - i
                    out.append('"' + " " * (prefix_len - 1) if mask_strings else text[i : rm.end()])
                    i = rm.end()
                    continue
                out.append(ch)
            elif ch == "'":
                in_single = True
                out.append("'")
            elif ch == '"':
                in_double = True
                out.append('"')
            else:
                out.append(ch)
        i += 1

    return "".join(out)


def _strip_comments_keep_offsets(text: str) -> str:
    """Backward-compatible helper that masks comments and raw strings while keeping offsets."""
    return _mask_comments_and_strings_keep_offsets(text, mask_strings=True)


def _brace_depth_at(clean: str, pos: int) -> int:
    """Compute top-level brace nesting depth immediately before `pos` on a masked C++ buffer."""
    depth = 0
    for ch in clean[:pos]:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
    return depth


def _find_top_level_function_spans(text: str, func_name: str) -> list[tuple[int, int]]:
    """Find all top-level (depth == 0) `(open_brace, close_brace)` spans for `void <func_name>(...) { ... }`."""
    clean = _mask_comments_and_strings_keep_offsets(text, mask_strings=True)
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_:])void\s+{re.escape(func_name)}\s*\(\s*(?:void)?\s*\)\s*\{{",
        re.MULTILINE,
    )
    spans: list[tuple[int, int]] = []
    n = len(clean)

    for match in pattern.finditer(clean):
        if _brace_depth_at(clean, match.start()) != 0:
            # Skip methods inside classes/structs/namespaces
            continue
        open_brace = match.end() - 1
        depth = 0
        i = open_brace
        while i < n:
            ch = clean[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    spans.append((open_brace, i))
                    break
            i += 1
    return spans


def _find_function_span(text: str, func_name: str) -> tuple[int, int] | None:
    """Backward-compatible single-span lookup; returns None if absent or ambiguous."""
    spans = _find_top_level_function_spans(text, func_name)
    return spans[0] if len(spans) == 1 else None


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _detect_indent(body: str) -> str:
    for line in body.splitlines():
        if line.strip():
            leading = line[: len(line) - len(line.lstrip(" \t"))]
            if leading:
                return leading
    return "    "


def inject_eufi_into_source(source_text: str) -> tuple[str, list[str]]:
    """Non-destructively insert #include <EufiFramework.h>, eufi.begin(), and eufi.loop().

    Comment/string/raw-string/scope-aware and idempotent. Preserves UTF-8 BOM and CRLF/LF.
    Returns (updated_text, warnings).
    """
    has_bom = source_text.startswith("\ufeff")
    text = source_text[1:] if has_bom else source_text
    nl = _detect_newline(text)
    warnings: list[str] = []

    # 1. Inject #include <EufiFramework.h> if not already actively included (ignoring comments/strings)
    # Note: keep #include <...> angle/quote strings intact by masking comments only for include check
    clean_for_inc = _mask_comments_and_strings_keep_offsets(text, mask_strings=False)
    if not re.search(r'^[ \t]*#include\s*[<"]EufiFramework\.h[>"]', clean_for_inc, re.MULTILINE):
        inc_line = f"#include <EufiFramework.h> {SOURCE_MANAGED_TAG}{nl}"
        arduino_inc = re.search(
            r'^[ \t]*#include\s*[<"]Arduino\.h[>"][^\r\n]*\r?\n?',
            clean_for_inc,
            re.MULTILINE,
        )
        if arduino_inc:
            pos = arduino_inc.end()
            if pos > 0 and text[pos - 1] != "\n":
                inc_line = nl + inc_line
            text = text[:pos] + inc_line + text[pos:]
        else:
            text = inc_line + text

    # 2. Inject eufi.begin(); inside top-level setup() if unambiguous and not already actively called
    setup_spans = _find_top_level_function_spans(text, "setup")
    if len(setup_spans) > 1:
        warnings.append(
            "PATCH_AMBIGUOUS: Multiple top-level `void setup()` definitions detected (e.g. #ifdef branches); add `eufi.begin();` manually."
        )
    elif not setup_spans:
        warnings.append(
            "Could not locate `void setup()` in main source file; add `eufi.begin();` manually."
        )
    else:
        s_open, s_close = setup_spans[0]
        setup_body = text[s_open + 1 : s_close]
        clean_setup_body = _mask_comments_and_strings_keep_offsets(setup_body, mask_strings=True)
        if not re.search(r"\beufi\s*\.\s*begin\s*\(", clean_setup_body):
            indent = _detect_indent(setup_body)
            begin_stmt = f"{indent}eufi.begin(); {SOURCE_MANAGED_TAG}"
            if "\n" not in setup_body:
                inner = setup_body.strip()
                if inner:
                    replacement = f"{nl}{indent}{inner}{nl}{begin_stmt}{nl}"
                else:
                    replacement = f"{nl}{begin_stmt}{nl}"
                text = text[: s_open + 1] + replacement + text[s_close:]
            else:
                serial_match = re.search(
                    r"^[^\r\n]*Serial\.begin\s*\([^\r\n]*\r?\n?",
                    clean_setup_body,
                    re.MULTILINE,
                )
                if serial_match:
                    ins = s_open + 1 + serial_match.end()
                    prefix = "" if text[ins - 1] == "\n" else nl
                    text = text[:ins] + prefix + begin_stmt + nl + text[ins:]
                else:
                    line_start = text.rfind("\n", s_open, s_close)
                    ins = line_start + 1 if line_start != -1 else s_close
                    text = text[:ins] + begin_stmt + nl + text[ins:]

    # 3. Inject eufi.loop(); inside top-level loop() if unambiguous and not already actively called
    loop_spans = _find_top_level_function_spans(text, "loop")
    if len(loop_spans) > 1:
        warnings.append(
            "PATCH_AMBIGUOUS: Multiple top-level `void loop()` definitions detected (e.g. #ifdef branches); add `eufi.loop();` manually."
        )
    elif not loop_spans:
        warnings.append(
            "Could not locate `void loop()` in main source file; add `eufi.loop();` manually."
        )
    else:
        l_open, l_close = loop_spans[0]
        loop_body = text[l_open + 1 : l_close]
        clean_loop_body = _mask_comments_and_strings_keep_offsets(loop_body, mask_strings=True)
        if not re.search(r"\beufi\s*\.\s*loop\s*\(", clean_loop_body):
            indent = _detect_indent(loop_body)
            loop_stmt = f"{indent}eufi.loop(); {SOURCE_MANAGED_TAG}"
            if "\n" not in loop_body:
                inner = loop_body.strip()
                if inner:
                    replacement = f"{nl}{loop_stmt}{nl}{indent}{inner}{nl}"
                else:
                    replacement = f"{nl}{loop_stmt}{nl}"
                text = text[: l_open + 1] + replacement + text[l_close:]
            else:
                first_nl = text.find("\n", l_open, l_close)
                if first_nl != -1:
                    ins = first_nl + 1
                    text = text[:ins] + loop_stmt + nl + text[ins:]
                else:
                    text = text[: l_open + 1] + nl + loop_stmt + nl + text[l_open + 1 :]

    if has_bom:
        text = "\ufeff" + text
    return text, warnings
