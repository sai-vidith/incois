import re
from datetime import datetime, timezone
import requests
from typing import Any

INVALID_MEANING_PHRASES = (
    "not found in scientific literature",
    "not a valid scientific term",
    "invalid term, unable to process",
    "invalid term, skipping",
    "not found",
    "not a valid term",
    "unable to process",
    "nonsensical characters",
    "no definition",
)

ROMAN_REGEX = re.compile(r"^(?=[mdclxvi])m*(c[md]|d?c*)(x[cl]|l?x*)(i[xv]|v?i*)$", re.IGNORECASE)
NOISY_CHAR_REGEX = re.compile(r"[^a-z0-9\-\s]")
REPEATED_CHAR_REGEX = re.compile(r"([a-z])\1{3,}")
MERGED_TOKEN_REGEX = re.compile(r"[a-z]{28,}")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonicalize_term(term: str) -> str:
    """Moderate normalization: lowercase + spacing + conservative plural normalization."""
    w = (term or "").strip().lower()
    w = re.sub(r"\s+", " ", w)
    w = w.strip(" .,_;:/\\|\"'`()[]{}")

    # Keep multi-word terms intact; only normalize simple plurals conservatively.
    if " " not in w:
        if w.endswith("ies") and len(w) > 5:
            w = w[:-3] + "y"
        elif (
            w.endswith("s")
            and len(w) > 4
            and not w.endswith("ss")
            and not w.endswith("us")
            and not w.endswith("is")
            and not w.endswith("ics")
        ):
            w = w[:-1]

    return w


def is_noisy_term(term: str) -> bool:
    w = canonicalize_term(term)
    if len(w) < 3:
        return True
    if ROMAN_REGEX.match(w):
        return True
    if w.replace("-", "").replace(".", "").isdigit():
        return True
    if NOISY_CHAR_REGEX.search(w):
        return True
    if REPEATED_CHAR_REGEX.search(w):
        return True
    if MERGED_TOKEN_REGEX.search(w):
        return True
    return False


def has_invalid_meaning(meaning: str) -> tuple[bool, str]:
    m = (meaning or "").strip().lower()
    if len(m) < 8:
        return True, "meaning_too_short"
    for phrase in INVALID_MEANING_PHRASES:
        if phrase in m:
            return True, f"invalid_meaning:{phrase}"
    return False, ""


def is_ambiguous_for_web_check(term: str, domain: str, meaning: str) -> bool:
    d = (domain or "").strip().upper()
    if d in {"OS", "MET", "GEO", "TECH", "ENV", "ADM"}:
        return False
    # Check ambiguous terms only to keep this fast.
    return len(canonicalize_term(term)) <= 12 and len((meaning or "").strip()) <= 60


def duckduckgo_has_technical_signal(term: str, timeout: float = 2.5) -> tuple[bool, str]:
    """Lightweight evidence check using DuckDuckGo instant answer API."""
    try:
        resp = requests.get(
            "https://api.duckduckgo.com/",
            params={
                "q": f"{term} technical term science",
                "format": "json",
                "no_html": "1",
                "no_redirect": "1",
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return False, f"ddg_http_{resp.status_code}"

        data = resp.json()
        text_blobs = [
            str(data.get("AbstractText", "")),
            str(data.get("Heading", "")),
            str(data.get("Answer", "")),
        ]
        related = data.get("RelatedTopics", [])
        for item in related[:8]:
            if isinstance(item, dict):
                text_blobs.append(str(item.get("Text", "")))

        merged = " ".join(text_blobs).lower()
        if not merged.strip():
            return False, "ddg_no_signal"

        technical_markers = (
            "science", "scientific", "geology", "ocean", "meteorology",
            "climate", "engineering", "technology", "physics", "chemistry",
            "biology", "ecology", "seism", "satellite", "model", "instrument",
        )
        if any(marker in merged for marker in technical_markers):
            return True, "ddg_technical_signal"

        return False, "ddg_nontechnical_signal"
    except Exception:
        return False, "ddg_lookup_failed"
def wikipedia_has_article(term: str, timeout: float = 1.5) -> tuple[bool, str]:
    """Check if term has Wikipedia article (indicates real/notable term)."""
    try:
        resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "titles": term,
                "redirects": "1",
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return False, f"wiki_http_{resp.status_code}"
        
        data = resp.json()
        pages = data.get("query", {}).get("pages", {})
        
        # Check if we got real article(s) back
        for page_id, page_data in pages.items():
            if page_id != "-1" and "title" in page_data:
                return True, "wiki_article_found"
        
        return False, "wiki_no_article"
    except Exception:
        return False, "wiki_lookup_failed"


def wiktionary_is_technical(term: str, timeout: float = 1.5) -> tuple[bool, str]:
    """Check if term has technical definition in Wiktionary."""
    try:
        resp = requests.get(
            "https://en.wiktionary.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "titles": term,
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return False, f"wikt_http_{resp.status_code}"
        
        data = resp.json()
        pages = data.get("query", {}).get("pages", {})
        
        for page_id, page_data in pages.items():
            if page_id == "-1":
                continue
            
            # Term exists in Wiktionary
            if "extract" in page_data or "title" in page_data:
                extract = page_data.get("extract", "").lower()
                
                # Check for technical definition patterns
                technical_patterns = (
                    "(chemistry)", "(physics)", "(biology)", "(geology)",
                    "(meteorology)", "(astronomy)", "(engineering)",
                    "(oceanography)", "(geography)", "(mathematics)",
                    "technical term", "scientific term", "specialized term",
                )
                if any(pattern in extract for pattern in technical_patterns):
                    return True, "wikt_technical_definition"
                
                # If term found and has definition, consider reasonably technical
                if len(extract) > 30:
                    return True, "wikt_has_definition"
        
        return False, "wikt_no_definition"
    except Exception:
        return False, "wikt_lookup_failed"


def collect_technical_term_evidence(term: str, timeout: float = 1.5) -> dict[str, Any]:
    """Gather free web evidence for a term from Wikipedia and Wiktionary."""
    wiki_found, wiki_reason = wikipedia_has_article(term, timeout)
    wikt_found, wikt_reason = wiktionary_is_technical(term, timeout)
    return {
        "term": canonicalize_term(term),
        "wiki_found": wiki_found,
        "wiki_reason": wiki_reason,
        "wikt_found": wikt_found,
        "wikt_reason": wikt_reason,
        "evidence_score": int(wiki_found) + int(wikt_found),
    }


def validate_technical_term_hybrid(term: str, timeout: float = 1.5) -> tuple[bool, str]:
    """Compatibility wrapper that keeps the old boolean contract."""
    evidence = collect_technical_term_evidence(term, timeout)
    if evidence["evidence_score"] > 0:
        return True, f"tech_valid:{evidence['wiki_reason'] if evidence['wiki_found'] else evidence['wikt_reason']}"
    return False, f"tech_invalid:{evidence['wikt_reason']}"
