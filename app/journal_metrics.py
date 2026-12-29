from __future__ import annotations

import threading
from typing import Optional

import httpx

_ISSN_CACHE: dict[str, Optional[float]] = {}
_CACHE_LOCK = threading.Lock()


def _normalize_issn(raw: str) -> str:
    return (raw or "").strip().upper()


def fetch_impact_factors_by_issns(issns: list[str], email: str = "") -> dict[str, Optional[float]]:
    """Batch-fetch approximate 2-year Impact Factors (2yr_mean_citedness) from OpenAlex by ISSN."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in issns:
        norm = _normalize_issn(raw)
        if norm and norm not in seen:
            seen.add(norm)
            cleaned.append(norm)

    if not cleaned:
        return {}

    result: dict[str, Optional[float]] = {}
    missing: list[str] = []

    with _CACHE_LOCK:
        for issn in cleaned:
            if issn in _ISSN_CACHE:
                result[issn] = _ISSN_CACHE[issn]
            else:
                missing.append(issn)

    if not missing:
        return result

    for i in range(0, len(missing), 40):
        chunk = missing[i : i + 40]
        params: dict[str, str] = {
            "filter": "issn:" + "|".join(chunk),
            "per-page": "50",
            "select": "display_name,issn_l,issn,summary_stats",
        }
        if email.strip():
            params["mailto"] = email.strip()

        fetched_map: dict[str, Optional[float]] = {}
        ok_response = False
        contact_email = email.strip() or "pubmedmaildigest@163.com"
        params["mailto"] = contact_email
        try:
            resp = httpx.get(
                "https://api.openalex.org/sources",
                params=params,
                headers={"User-Agent": f"PubMedPulse/1.0 (mailto:{contact_email})"},
                timeout=10.0,
            )
            if resp.status_code == 200:
                ok_response = True
                for src in resp.json().get("results", []):
                    stats = src.get("summary_stats") or {}
                    val = stats.get("2yr_mean_citedness")
                    if val is None:
                        continue
                    try:
                        if_val = round(float(val), 2)
                    except (TypeError, ValueError):
                        continue
                    if if_val <= 0:
                        continue

                    candidate_issns = set(src.get("issn") or [])
                    if src.get("issn_l"):
                        candidate_issns.add(src["issn_l"])
                    for ci in candidate_issns:
                        norm_ci = _normalize_issn(str(ci))
                        if norm_ci:
                            fetched_map[norm_ci] = if_val
        except Exception:
            for issn in chunk:
                result[issn] = None
            continue

        if ok_response:
            with _CACHE_LOCK:
                for issn in chunk:
                    val = fetched_map.get(issn)
                    _ISSN_CACHE[issn] = val
                    result[issn] = val
        else:
            for issn in chunk:
                result[issn] = None

    return result
