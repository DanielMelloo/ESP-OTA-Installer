"""Security helpers: secret redaction for logs/reports and SHA-256 hashing."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Key=value or JSON "password": "..."
    (
        re.compile(
            r'(?i)(["\']?(?:password|passwd|pwd|passphrase|secret|token|api_key|apikey|psk|wifi_pass|ap_pass|auth_token)["\']?\s*[:=]\s*)(["\']?)([^"\'\s,}\]]+)(\2)'
        ),
        r"\1\2[REDACTED]\4",
    ),
    # Authorization headers
    (
        re.compile(r"(?i)(Authorization\s*:\s*(?:Bearer|Basic)\s+)([^\s]+)"),
        r"\1[REDACTED]",
    ),
    # C++ #define WIFI_PASS "..." or similar
    (
        re.compile(
            r'(?i)(#define\s+\w*(?:PASS|PASSWORD|SECRET|TOKEN|PSK)\w*\s+")([^"]+)(")'
        ),
        r"\1[REDACTED]\3",
    ),
]


def redact_text(text: str) -> str:
    """Remove credentials, passwords, and tokens from log or report strings."""
    if not text:
        return text
    result = text
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_data(obj: Any) -> Any:
    """Recursively redact sensitive keys/values inside dicts and lists."""
    sensitive_keys = {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "api_key",
        "apikey",
        "psk",
        "wifi_pass",
        "ap_pass",
        "authorization",
    }
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in sensitive_keys:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_data(v)
        return sanitized
    if isinstance(obj, list):
        return [redact_data(item) for item in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


def sha256_bytes(data: bytes) -> str:
    """Compute hex SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file on disk."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()
