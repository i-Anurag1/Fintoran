"""Deterministic, reversible PII redaction layer for outbound LLM prompts."""
from __future__ import annotations

import re

_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("UPI", re.compile(r"\b[A-Za-z0-9._-]{2,}@[A-Za-z0-9]{2,}\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3,5}\)?[\s-]?)?\d{3,5}[\s-]?\d{4}(?!\d)")),
    ("ACCT", re.compile(r"(?<!\d)(?:\d[ -]?){9,19}(?!\d)")),
]


def mask_pii(text: str, mapping: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    """Mask PII tokens in `text` into reversible placeholders like `[EMAIL_1]`.
    Returns `(masked_text, placeholder_to_original_map)`."""
    if not text:
        return text, dict(mapping or {})
    token_map: dict[str, str] = dict(mapping or {})
    reverse_map: dict[str, str] = {v: k for k, v in token_map.items()}
    counters: dict[str, int] = {}
    for k in token_map:
        kind = k.strip("[]").rsplit("_", 1)[0]
        counters[kind] = counters.get(kind, 0) + 1

    masked = str(text)
    for kind, pattern in _PII_PATTERNS:
        def _repl(match: re.Match[str], _kind: str = kind) -> str:
            val = match.group(0)
            if val.startswith("[") and val.endswith("]"):
                return val
            if val in reverse_map:
                return reverse_map[val]
            idx = counters.get(_kind, 0) + 1
            counters[_kind] = idx
            placeholder = f"[{_kind}_{idx}]"
            token_map[placeholder] = val
            reverse_map[val] = placeholder
            return placeholder

        masked = pattern.sub(_repl, masked)
    return masked, token_map


def unmask_pii(text: str, token_map: dict[str, str] | None) -> str:
    """Restore reversible PII placeholders in an assistant reply."""
    if not text or not token_map:
        return text
    out = str(text)
    for placeholder, original in token_map.items():
        out = out.replace(placeholder, original)
    return out
