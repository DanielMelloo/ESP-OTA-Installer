"""Non-destructive, reversible EUFI hook injector for user main.cpp / .ino files.

Never overwrites or modifies user code lines: strictly inserts tagged lines
(`// [eufi-managed]`) for #include <EufiFramework.h>, eufi.begin(), and eufi.loop(),
and removes ONLY those tagged lines on uninstall.
"""

from __future__ import annotations

import re

SOURCE_MANAGED_TAG = "// [eufi-managed]"


def strip_eufi_from_source(source_text: str) -> str:
    """Remove only EUFI-managed injected lines, leaving all user code untouched."""
    lines = source_text.splitlines(keepends=True)
    kept = [ln for ln in lines if SOURCE_MANAGED_TAG not in ln]
    return "".join(kept)


def _strip_comments_keep_offsets(text: str) -> str:
    """Replace // and /* */ comments with spaces while preserving exact character offsets & newlines."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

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
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                out.append(text[i])
            elif ch == "'":
                in_single = False
        elif in_double:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                out.append(text[i])
            elif ch == '"':
                in_double = False
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                out.append("  ")
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                out.append("  ")
                i += 1
            elif ch == "'":
                in_single = True
                out.append(ch)
            elif ch == '"':
                in_double = True
                out.append(ch)
            else:
                out.append(ch)
        i += 1

    return "".join(out)


def _find_function_span(text: str, func_name: str) -> tuple[int, int] | None:
    """Find (open_brace_index, close_brace_index) for `void <func_name>(...) { ... }`."""
    clean = _strip_comments_keep_offsets(text)
    pattern = re.compile(
        rf"\bvoid\s+{re.escape(func_name)}\s*\(\s*(?:void)?\s*\)\s*\{{",
        re.MULTILINE,
    )
    match = pattern.search(clean)
    if not match:
        return None
    open_brace = match.end() - 1
    depth = 0
    in_single = False
    in_double = False
    i = open_brace
    n = len(clean)
    while i < n:
        ch = clean[i]
        if in_single:
            if ch == "\\" and i + 1 < n:
                i += 1
            elif ch == "'":
                in_single = False
        elif in_double:
            if ch == "\\" and i + 1 < n:
                i += 1
            elif ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return (open_brace, i)
        i += 1
    return None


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

    Comment-aware and idempotent: ignores commented-out examples like `// #include <EufiFramework.h>`,
    and never adds duplicate real directives/calls.
    Returns (updated_text, warnings).
    """
    nl = _detect_newline(source_text)
    text = source_text
    warnings: list[str] = []

    # 1. Inject #include <EufiFramework.h> if not already actively included (ignoring comments)
    clean_text = _strip_comments_keep_offsets(text)
    if not re.search(r'^[ \t]*#include\s*[<"]EufiFramework\.h[>"]', clean_text, re.MULTILINE):
        inc_line = f"#include <EufiFramework.h> {SOURCE_MANAGED_TAG}{nl}"
        arduino_inc = re.search(
            r'^[ \t]*#include\s*[<"]Arduino\.h[>"][^\r\n]*\r?\n?',
            clean_text,
            re.MULTILINE,
        )
        if arduino_inc:
            pos = arduino_inc.end()
            if pos > 0 and text[pos - 1] != "\n":
                inc_line = nl + inc_line
            text = text[:pos] + inc_line + text[pos:]
        else:
            text = inc_line + text

    # 2. Inject eufi.begin(); inside setup() if not already actively called
    setup_span = _find_function_span(text, "setup")
    if setup_span is None:
        warnings.append(
            "Could not locate `void setup()` in main source file; add `eufi.begin();` manually."
        )
    else:
        s_open, s_close = setup_span
        setup_body = text[s_open + 1 : s_close]
        clean_setup_body = _strip_comments_keep_offsets(setup_body)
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

    # 3. Inject eufi.loop(); inside loop() if not already actively called
    loop_span = _find_function_span(text, "loop")
    if loop_span is None:
        warnings.append(
            "Could not locate `void loop()` in main source file; add `eufi.loop();` manually."
        )
    else:
        l_open, l_close = loop_span
        loop_body = text[l_open + 1 : l_close]
        clean_loop_body = _strip_comments_keep_offsets(loop_body)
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

    return text, warnings
