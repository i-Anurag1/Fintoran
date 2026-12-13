"""Post-synthesis numeric provenance verifier for LLM grounding assurance."""
from __future__ import annotations

import json
import re

_NUM_CLAIM_RE = re.compile(
    r"(?P<prefix>[₹$€£])?\s*(?P<num>-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?P<suffix>%|(?:percent|lakh|crore|[xkmb])\b)?",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_PLAIN_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def collect_tool_numbers(tool_payloads: list) -> list[float]:
    """Recursively extract numeric values from tool output dicts/lists/JSON strings."""
    nums: list[float] = []

    def _walk(obj):
        if isinstance(obj, bool) or obj is None:
            return
        if isinstance(obj, (int, float)):
            nums.append(float(obj))
            return
        if isinstance(obj, str):
            stripped = obj.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
                try:
                    _walk(json.loads(stripped))
                    return
                except Exception:
                    pass
            # Extract numbers from string tool output (after stripping ISO dates)
            cleaned = _DATE_RE.sub(" ", stripped).replace(",", "")
            for m in _PLAIN_NUM_RE.finditer(cleaned):
                try:
                    nums.append(float(m.group(0)))
                except ValueError:
                    pass
            return
        if isinstance(obj, dict):
            for v in obj.values():
                _walk(v)
            return
        if isinstance(obj, (list, tuple, set)):
            for item in obj:
                _walk(item)

    _walk(tool_payloads)
    return nums


def _matches_any(val: float, tool_nums: list[float]) -> bool:
    abs_val = abs(val)
    for t in tool_nums:
        abs_t = abs(t)
        if abs(abs_val - abs_t) <= max(0.5, abs_t * 0.001):
            return True
    return False


def verify_answer_numbers(answer_text: str, tool_payloads: list) -> dict:
    """Verify currency and percentage claims in `answer_text` against tool outputs."""
    if not answer_text or not tool_payloads:
        return {
            "verified_count": 0,
            "total_count": 0,
            "unverified_numbers": [],
            "grounding_ratio": 1.0,
            "badge": "No numeric tool claims checked",
        }

    tool_nums = collect_tool_numbers(tool_payloads)
    scrubbed = _DATE_RE.sub(" ", str(answer_text))
    claims: list[tuple[str, float]] = []

    for m in _NUM_CLAIM_RE.finditer(scrubbed):
        raw_num = m.group("num").replace(",", "")
        prefix = m.group("prefix") or ""
        suffix = (m.group("suffix") or "").lower()
        # Only audit explicit financial/metric figures (currency, %, or multi-digit >= 10)
        try:
            val = float(raw_num)
        except ValueError:
            continue
        if not prefix and not suffix and abs(val) < 10:
            continue
        # Ignore calendar years 1990-2040 when bare
        if not prefix and not suffix and 1990 <= val <= 2040 and "." not in raw_num:
            continue
        scale = {"k": 1e3, "m": 1e6, "b": 1e9, "lakh": 1e5, "crore": 1e7}.get(suffix, 1.0)
        claims.append((m.group(0).strip(), val * scale))

    if not claims:
        return {
            "verified_count": 0,
            "total_count": 0,
            "unverified_numbers": [],
            "grounding_ratio": 1.0,
            "badge": "No financial figures in reply",
        }

    verified = 0
    unverified: list[str] = []
    for raw_label, val in claims:
        if _matches_any(val, tool_nums) or (abs(val) >= 1 and _matches_any(val / 100.0, tool_nums)):
            verified += 1
        else:
            unverified.append(raw_label)

    total = len(claims)
    ratio = verified / total if total else 1.0
    if not unverified:
        badge = f"Verified Grounded ({verified}/{total} figures)"
    else:
        badge = f"Partial Grounding ({verified}/{total} figures · check: {', '.join(unverified[:3])})"
    return {
        "verified_count": verified,
        "total_count": total,
        "unverified_numbers": unverified,
        "grounding_ratio": round(ratio, 3),
        "badge": badge,
    }
