from __future__ import annotations

import threading
from typing import Optional

import httpx

_ISSN_CACHE: dict[str, Optional[float]] = {}
_CACHE_LOCK = threading.Lock()

# Curated fallback Impact Factors (JCR/2yr citedness) for major medical, respiratory, ICU, and AI journals
# Used automatically if OpenAlex rate-limits shared cloud IPs.
CURATED_ISSN_IF: dict[str, float] = {
    "0028-4793": 96.2,   # NEJM
    "1533-4406": 96.2,   # NEJM (eISSN)
    "0140-6736": 98.4,   # The Lancet
    "1474-547X": 98.4,   # The Lancet (eISSN)
    "0098-7484": 63.1,   # JAMA
    "1538-3598": 63.1,   # JAMA (eISSN)
    "0959-8138": 93.6,   # BMJ
    "1756-1833": 93.6,   # BMJ (eISSN)
    "0028-0836": 50.5,   # Nature
    "1476-4687": 50.5,   # Nature (eISSN)
    "0036-8075": 44.7,   # Science
    "1095-9203": 44.7,   # Science (eISSN)
    "0092-8674": 45.5,   # Cell
    "1097-4172": 45.5,   # Cell (eISSN)
    "1078-8956": 58.7,   # Nature Medicine
    "2213-2600": 38.7,   # Lancet Respiratory Medicine
    "2213-2619": 38.7,   # Lancet Respiratory Medicine (eISSN)
    "1073-449X": 19.3,   # Am J Respir Crit Care Med
    "1535-4970": 19.3,   # Am J Respir Crit Care Med (eISSN)
    "0342-4642": 27.6,   # Intensive Care Medicine
    "1432-1238": 27.6,   # Intensive Care Medicine (eISSN)
    "0903-1936": 16.6,   # European Respiratory Journal
    "1399-3003": 16.6,   # European Respiratory Journal (eISSN)
    "0012-3692": 9.5,    # Chest
    "1931-3543": 9.5,    # Chest (eISSN)
    "0040-6376": 9.0,    # Thorax
    "1468-3296": 9.0,    # Thorax (eISSN)
    "1364-8535": 8.8,    # Critical Care
    "0090-3493": 7.7,    # Critical Care Medicine
    "1530-0293": 7.7,    # Critical Care Medicine (eISSN)
    "2168-6106": 22.3,   # JAMA Internal Medicine
    "1528-0012": 10.6,   # Anesthesiology
    "0007-0912": 9.1,    # British Journal of Anaesthesia
    "1465-9921": 4.7,    # Respiratory Research
    "0020-1324": 2.3,    # Respiratory Care
    "1943-3654": 2.3,    # Respiratory Care (eISSN)
    "2046-2484": 3.6,    # BMJ Open Respiratory Research
    "2072-1439": 2.8,    # Journal of Thoracic Disease
    "2077-6624": 2.8,    # Journal of Thoracic Disease (eISSN)
    "2211-1247": 9.2,    # Cell Reports
    "0305-4179": 2.7,    # Burns
    "2041-1723": 14.7,   # Nature Communications
    "1067-5027": 6.4,    # JAMIA
    "1527-974X": 6.4,    # JAMIA (eISSN)
    "2589-7500": 23.8,   # Lancet Digital Health
    "2398-6352": 12.7,   # npj Digital Medicine
    "0033-8419": 12.1,   # Radiology
    "1386-5056": 3.8,    # Int J Med Inform
    "2161-4016": 2.6,    # Annals of the ATS
    "2325-6621": 2.6,    # Annals of the ATS (eISSN)
    "0954-6111": 3.5,    # Respiratory Medicine
    "0905-9180": 3.6,    # European Respiratory Review
    "1600-0617": 3.6,    # European Respiratory Review (eISSN)
    "1932-6203": 2.9,    # PLOS ONE
    "2045-2322": 3.8,    # Scientific Reports
}

CURATED_JOURNAL_IF: dict[str, float] = {
    "the new england journal of medicine": 96.2,
    "new england journal of medicine": 96.2,
    "lancet": 98.4,
    "the lancet": 98.4,
    "jama": 63.1,
    "bmj": 93.6,
    "nature": 50.5,
    "science": 44.7,
    "cell": 45.5,
    "nature medicine": 58.7,
    "the lancet. respiratory medicine": 38.7,
    "lancet respiratory medicine": 38.7,
    "american journal of respiratory and critical care medicine": 19.3,
    "intensive care medicine": 27.6,
    "the european respiratory journal": 16.6,
    "european respiratory journal": 16.6,
    "chest": 9.5,
    "thorax": 9.0,
    "critical care": 8.8,
    "critical care medicine": 7.7,
    "anesthesiology": 10.6,
    "british journal of anaesthesia": 9.1,
    "respiratory research": 4.7,
    "respiratory care": 2.3,
    "bmj open respiratory research": 3.6,
    "journal of thoracic disease": 2.8,
    "cell reports": 9.2,
    "burns : journal of the international society for burn injuries": 2.7,
    "burns": 2.7,
    "nature communications": 14.7,
    "the lancet. digital health": 23.8,
    "npj digital medicine": 12.7,
    "radiology": 12.1,
    "international journal of medical informatics": 3.8,
    "respiratory medicine": 3.5,
    "plos one": 2.9,
    "scientific reports": 3.8,
}


def _normalize_issn(raw: str) -> str:
    return (raw or "").strip().upper()


def lookup_curated_if(issns: list[str], journal_name: str = "") -> Optional[float]:
    for raw in issns:
        norm = _normalize_issn(raw)
        if norm in CURATED_ISSN_IF:
            return CURATED_ISSN_IF[norm]
    j_norm = (journal_name or "").strip().lower()
    if j_norm in CURATED_JOURNAL_IF:
        return CURATED_JOURNAL_IF[j_norm]
    return None


def fetch_impact_factors_by_issns(issns: list[str], email: str = "") -> dict[str, Optional[float]]:
    """Batch-fetch approximate 2-year Impact Factors from OpenAlex by ISSN with curated fallback."""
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

    if missing:
        contact_email = email.strip() or "pubmedmaildigest@163.com"
        for i in range(0, len(missing), 40):
            chunk = missing[i : i + 40]
            params: dict[str, str] = {
                "filter": "issn:" + "|".join(chunk),
                "per-page": "50",
                "select": "display_name,issn_l,issn,summary_stats",
                "mailto": contact_email,
            }

            fetched_map: dict[str, Optional[float]] = {}
            ok_response = False
            try:
                resp = httpx.get(
                    "https://api.openalex.org/sources",
                    params=params,
                    headers={"User-Agent": f"PubMedPulse/1.0 (mailto:{contact_email})"},
                    timeout=8.0,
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
                ok_response = False

            for issn in chunk:
                val = fetched_map.get(issn)
                if val is None and issn in CURATED_ISSN_IF:
                    val = CURATED_ISSN_IF[issn]
                result[issn] = val
                if ok_response:
                    with _CACHE_LOCK:
                        _ISSN_CACHE[issn] = val

    return result
