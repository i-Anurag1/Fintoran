from __future__ import annotations

import os
from providers.base import Provenance
from providers.resilience import retry_call

SEC_URL = "https://data.sec.gov"


def _headers():
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not agent:
        raise RuntimeError("SEC_USER_AGENT is not configured.")
    return {"User-Agent": agent, "Accept-Encoding": "gzip, deflate"}


def _get(url, timeout=10):
    import requests

    def call():
        r = requests.get(url, headers=_headers(), timeout=timeout)
        r.raise_for_status()
        return r.json()

    return retry_call(call)


def _validate_cik(cik) -> str:
    digits = "".join(ch for ch in str(cik).strip() if ch.isdigit())
    if not digits:
        raise ValueError("A numeric SEC CIK is required (e.g. 0000320193 for AAPL).")
    return digits.zfill(10)


def company_facts(cik):
    try:
        cik10 = _validate_cik(cik)
        url = f"{SEC_URL}/api/xbrl/companyfacts/CIK{cik10}.json"
        return {
            "status": "ok",
            "data": _get(url),
            "provenance": Provenance.now(
                "SEC EDGAR",
                url,
                license_note="SEC public EDGAR API; respect SEC fair-access guidance",
            ).as_dict(),
        }
    except RuntimeError as exc:
        return {"status": "unavailable", "reason": str(exc), "provenance": None}
    except ValueError as exc:
        return {"status": "unavailable", "reason": str(exc), "provenance": None}
    except Exception:
        return {"status": "unavailable", "reason": "SEC EDGAR company facts are unavailable right now.", "provenance": None}


def submissions(cik):
    try:
        cik10 = _validate_cik(cik)
        url = f"{SEC_URL}/submissions/CIK{cik10}.json"
        return {
            "status": "ok",
            "data": _get(url),
            "provenance": Provenance.now(
                "SEC EDGAR",
                url,
                license_note="SEC public EDGAR API; respect SEC fair-access guidance",
            ).as_dict(),
        }
    except RuntimeError as exc:
        return {"status": "unavailable", "reason": str(exc), "provenance": None}
    except ValueError as exc:
        return {"status": "unavailable", "reason": str(exc), "provenance": None}
    except Exception:
        return {"status": "unavailable", "reason": "SEC EDGAR submissions are unavailable right now.", "provenance": None}
