import os
import sys
import json
import time
import re
import requests
import urllib.parse

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.token_manager import TokenManager
from core.term_quality import (
    canonicalize_term,
    is_noisy_term,
    has_invalid_meaning,
    is_ambiguous_for_web_check,
    collect_technical_term_evidence,
    now_iso,
)

GEMINI_CACHE = os.path.join(ROOT_DIR, "gemini_cache.json")
DOMAIN_CACHE = os.path.join(ROOT_DIR, "domain_cache.json")
REJECTION_CACHE = os.path.join(ROOT_DIR, "rejection_cache.json")
EVIDENCE_CACHE = os.path.join(ROOT_DIR, "evidence_cache.json")

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip() or "qwen2.5:3b"

# ━━━━ Common English words that should NEVER reach the LLM ━━━━
STOP_WORDS = {
    "report", "year", "page", "table", "figure", "chapter", "section", "number",
    "part", "list", "item", "name", "date", "time", "type", "form", "note",
    "result", "detail", "total", "work", "area", "case", "use", "way", "end",
    "point", "group", "place", "state", "level", "line", "order", "view",
    "word", "side", "head", "hand", "fact", "thing", "example", "month",
    "office", "staff", "member", "meeting", "committee", "officer", "director",
    "department", "division", "ministry", "government", "district", "region",
    "year", "period", "quarter", "half", "day", "week", "hour", "minute",
    "plan", "programme", "scheme", "project", "activity", "action", "step",
    "event", "function", "operation", "process", "procedure", "method",
    "performance", "achievement", "progress", "development", "implementation",
    "budget", "expenditure", "allocation", "fund", "amount", "cost", "price",
    "rupee", "crore", "lakh", "percent", "percentage", "ratio", "rate",
    "image", "photo", "picture", "map", "chart", "graph", "diagram",
    "annexure", "appendix", "index", "content", "summary", "abstract",
    "introduction", "conclusion", "recommendation", "objective", "goal",
    "requirement", "need", "demand", "request", "proposal", "application",
    "approval", "permission", "sanction", "order", "notification", "circular",
    "letter", "communication", "correspondence", "copy", "document", "record",
    "file", "folder", "paper", "book", "journal", "publication", "edition",
    "issue", "volume", "series", "category", "class", "kind", "sort",
    "service", "facility", "system", "unit", "centre", "center", "institute",
    "organization", "institution", "university", "college", "school",
    "student", "teacher", "professor", "scientist", "researcher", "scholar",
    "training", "course", "workshop", "seminar", "conference", "symposium",
    "visit", "tour", "trip", "travel", "participation", "attendance",
    "person", "people", "individual", "lady", "gentleman", "sir", "madam",
    "shri", "smt", "dr", "prof", "mr", "mrs", "ms",
    "country", "nation", "world", "city", "town", "village", "india",
    "delhi", "mumbai", "kolkata", "chennai", "hyderabad", "bangalore",
    "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "january", "february", "march",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "information", "data", "knowledge", "technology", "science",
    "programme", "program", "website", "email", "phone", "mobile", "fax",
    "address", "location", "building", "floor", "room", "hall",
    "water", "land", "air", "soil", "rock", "sand", "wood", "metal", "glass",
    "door", "window", "wall", "roof", "road", "bridge", "vehicle", "car",
    "colour", "color", "size", "shape", "weight", "length", "width", "height",
    "north", "south", "east", "west", "left", "right", "top", "bottom",
    "medium", "support", "source", "field", "range", "framework", "approach",
    "focus", "impact", "effort", "role", "purpose", "basis", "regard", "respect",
    "term", "manner", "account", "condition", "situation", "status", "position",
    "stage", "phase", "aspect", "feature", "factor", "element", "component",
    "layer", "mass", "base", "sample", "set", "pair", "lot", "bit",
    "addition", "change", "increase", "decrease", "growth", "decline",
    "response", "answer", "question", "problem", "solution", "issue",
    "success", "failure", "challenge", "opportunity", "strength", "weakness",
    "benefit", "advantage", "disadvantage", "risk", "threat", "danger",
    "safety", "security", "protection", "care", "health", "quality",
    "standard", "measure", "assessment", "evaluation", "review", "audit",
    "inspection", "monitoring", "surveillance", "observation", "study",
    "research", "analysis", "survey", "investigation", "experiment", "test",
    "equipment", "material", "supply", "resource", "tool", "device", "machine",
    "power", "energy", "force", "pressure", "speed", "temperature", "volume",
    "board", "council", "authority", "commission", "panel", "task", "team",
    "network", "link", "connection", "relation", "relationship", "association",
    "agreement", "contract", "understanding", "arrangement", "cooperation",
    "collaboration", "partnership", "participation", "involvement", "contribution",
    "input", "output", "outcome", "delivery", "supply", "production",
    "management", "administration", "governance", "leadership", "guidance",
    "direction", "control", "regulation", "rule", "law", "policy", "norm",
    "target", "milestone", "benchmark", "indicator", "parameter", "criterion",
    "strategy", "vision", "mission", "mandate", "charter", "constitution",
    "structure", "design", "model", "pattern", "format", "template", "layout",
    "sector", "industry", "market", "trade", "commerce", "business", "company",
    "enterprise", "firm", "agency", "body", "entity", "wing", "arm", "branch",
    "use", "way", "end", "lot", "bit", "set", "part", "kind", "sort", "form",
    "mean", "value", "interest", "effect", "degree", "extent", "scope",
    "background", "context", "reference", "comparison", "contrast",
    "beginning", "start", "middle", "close", "opening", "capacity",
    "title", "heading", "label", "caption", "description", "explanation",
    "text", "paragraph", "sentence", "clause", "phrase", "expression",
    "fig", "tab", "sr", "sl", "no", "etc", "viz", "ref", "pp",
    "hon", "ble", "govt", "pvt", "ltd",
}

class LLMRouter:
    """
    v4 Architecture:
    - Google Translate (FREE, unlimited) → hindi_word, hindi_meaning
    - Ollama Qwen 3B (LOCAL, unlimited) → meaning, domain classification
    - Groq/OpenRouter (CLOUD, limited) → fallback only if Ollama fails
    - Gemini → Vision OCR only (for scanned pages)
    """
    def __init__(self):
        self.token_mgr = TokenManager()
        self.cache = self._load_cache(GEMINI_CACHE)
        self.domain_cache = self._load_cache(DOMAIN_CACHE)
        self.rejection_cache = self._load_rejection_cache()
        self.enable_term_validation = os.getenv("ENABLE_TERM_VALIDATION", "1").strip() != "0"
        self.validation_timeout = float(os.getenv("TERM_VALIDATION_TIMEOUT_SECONDS", "3.0"))
        self.last_review_items = []
        self.evidence_cache = self._load_cache(EVIDENCE_CACHE)
        
        self.keys = {
            "gemini": os.getenv("GEMINI_API_KEY", "").strip(),
            "groq": os.getenv("GROQ_API_KEY", "").strip(),
            "openrouter": os.getenv("OPENROUTER_API_KEY", "").strip(),
            "cerebras": os.getenv("CEREBRAS_API_KEY", "").strip(),
            "together": os.getenv("TOGETHER_API_KEY", "").strip(),
            "sambanova": os.getenv("SAMBANOVA_API_KEY", "").strip()
        }
        
        self.rate_limited_until = {"gemini": 0, "groq": 0, "openrouter": 0, "cerebras": 0, "together": 0, "sambanova": 0}
        self.cloud_providers = ["groq", "openrouter", "cerebras", "together", "sambanova"]
        self.cloud_rr_index = 0
        self.ollama_available = self._check_ollama()

    def _check_ollama(self):
        try:
            r = requests.get("http://localhost:11434/api/tags", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def _load_cache(self, path):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _load_rejection_cache(self):
        if os.path.exists(REJECTION_CACHE):
            try:
                with open(REJECTION_CACHE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    if isinstance(raw, list):
                        return {str(x).strip().lower(): {"reason": "legacy_rejected", "updated_at": now_iso()} for x in raw if str(x).strip()}
                    if isinstance(raw, dict):
                        normalized = {}
                        for k, v in raw.items():
                            key = canonicalize_term(str(k))
                            if not key:
                                continue
                            if isinstance(v, dict):
                                normalized[key] = v
                            else:
                                normalized[key] = {"reason": str(v), "updated_at": now_iso()}
                        return normalized
            except Exception:
                pass
        return {}

    def _save_cache(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _save_rejection_cache(self):
        with open(REJECTION_CACHE, "w", encoding="utf-8") as f:
            json.dump(self.rejection_cache, f, ensure_ascii=False, indent=2)

    def _mark_rejected(self, word: str, reason: str):
        w = canonicalize_term(word)
        if not w:
            return
        self.rejection_cache[w] = {
            "reason": reason,
            "updated_at": now_iso(),
        }

    def is_worth_translating(self, word: str) -> bool:
        """Pre-filter: returns False for words that are definitely NOT technical."""
        w = canonicalize_term(word)
        if not w:
            return False
        if w in STOP_WORDS:
            return False
        if is_noisy_term(w):
            return False
        if w in self.rejection_cache:
            return False
        if w in self.cache:
            return False
        if w.replace("-", "").replace(".", "").isdigit():
            return False
        return True

    def _assess_term_validity(self, item: dict) -> tuple[str, str]:
        term = item.get("word", "")
        meaning = item.get("meaning", "")
        domain = item.get("domain", "OTHER")

        if not self.enable_term_validation:
            return "accept", "validation_disabled"
        if not is_ambiguous_for_web_check(term, domain, meaning):
            return "accept", "domain_confident"

        w = canonicalize_term(term)
        cache_key = f"termcheck:{w}"
        cached = self.evidence_cache.get(cache_key)
        if isinstance(cached, dict) and cached.get("decision") in {"accept", "reject", "review"}:
            return cached.get("decision", "review"), cached.get("reason", "cached")

        evidence = collect_technical_term_evidence(w, timeout=self.validation_timeout)
        evidence_text = json.dumps(evidence, ensure_ascii=False)

        prompt = f"""You are validating dictionary entries for a scientific/technical glossary.
    Decide whether the term is a genuine technical term worth keeping in the dictionary.
    Use the evidence, the meaning, and the domain.
    Return ONLY valid JSON with keys: "decision" one of ["accept","reject","review"], and "reason" as a short string.

    Term: {w}
    Meaning: {meaning}
    Domain: {domain}
    Evidence: {evidence_text}
    """

        raw = self._call_ollama(prompt)
        decision = "review"
        reason = "llm_no_response"
        if raw:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group())
                    decision = str(parsed.get("decision", "review")).strip().lower()
                    reason = str(parsed.get("reason", "llm_decision")).strip()
                except Exception:
                    reason = "llm_parse_failed"
            else:
                text = raw.strip().lower()
                if "\"accept\"" in text or text.startswith("accept"):
                    decision = "accept"
                    reason = "llm_text_accept"
                elif "\"reject\"" in text or text.startswith("reject"):
                    decision = "reject"
                    reason = "llm_text_reject"
                elif "\"review\"" in text or text.startswith("review"):
                    decision = "review"
                    reason = "llm_text_review"

        if decision not in {"accept", "reject", "review"}:
            decision = "review"
        if decision == "accept" and evidence.get("evidence_score", 0) == 0:
            decision = "review"
            reason = "llm_accept_without_evidence"

        self.evidence_cache[cache_key] = {
            "decision": decision,
            "reason": reason,
            "evidence": evidence,
            "updated_at": now_iso(),
        }
        self._save_cache(EVIDENCE_CACHE, self.evidence_cache)
        return decision, reason

    # ━━━━━━━━━━━━ Google Translate (FREE, unlimited) ━━━━━━━━━━━━
    def google_translate(self, text: str, src="en", tgt="hi") -> str:
        """Free Google Translate API — no tokens, no limits."""
        try:
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={src}&tl={tgt}&dt=t&q={urllib.parse.quote(text)}"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                if data and data[0]:
                    translated = "".join(part[0] for part in data[0] if part[0])
                    return translated.strip()
        except Exception:
            pass
        return ""

    def google_translate_batch(self, words: list[str]) -> dict:
        """Translate a list of words to Hindi using free Google Translate."""
        results = {}
        for word in words:
            hindi = self.google_translate(word, "en", "hi")
            if hindi:
                results[word.lower()] = hindi
            time.sleep(0.05)  # Be gentle
        return results

    # ━━━━━━━━━━━━ Ollama LOCAL (FREE, unlimited) ━━━━━━━━━━━━
    def _call_ollama(self, prompt: str) -> str:
        """Call local Ollama model. Returns raw text response."""
        try:
            resp = requests.post(
                OLLAMA_URL,
                json={
                    "model": OLLAMA_MODEL,
                    "prompt": prompt,
                    "stream": False,
                    "keep_alive": "24h",
                    "options": {"temperature": 0.1, "num_predict": 4096}
                },
                timeout=120
            )
            if resp.status_code == 200:
                return resp.json().get("response", "")
        except Exception as e:
            print(f"  Ollama error: {e}")
        return ""

    def _call_ollama_batch(self, words: list[str]) -> list[dict]:
        """Use Ollama to get meanings + domain for a batch of words."""
        prompt = f"""You are a scientific dictionary assistant. For each valid word below, return a JSON object with:
"w": the term (lowercase)
"m": a concise 8-15 word English technical definition
"d": classify into exactly ONE of: OS (Ocean Science), MET (Meteorology & Climate), GEO (Geoscience), TECH (Technology), ADM (Administration), ENV (Environment), OTHER

Return ONLY a valid JSON array of objects.
CRITICAL: SKIP any word that is not a genuine technical/scientific term. Do not include junk words.

Words: {json.dumps(words)}"""

        raw = self._call_ollama(prompt)
        if not raw:
            return []
        
        # Parse JSON from response
        try:
            match = re.search(r'\[.*\]', raw, re.DOTALL)
            if match:
                parsed = json.loads(match.group())
                if isinstance(parsed, list):
                    # Map shorter keys back to long keys for compatibility
                    mapped_results = []
                    for item in parsed:
                        if isinstance(item, dict) and item.get("w"):
                            mapped_results.append({
                                "word": item.get("w"),
                                "meaning": item.get("m", ""),
                                "domain": item.get("d", "OTHER")
                            })
                    return mapped_results
        except json.JSONDecodeError:
            pass
        
        return []

    # ━━━━━━━━━━━━ Main Translation Method ━━━━━━━━━━━━
    def translate_batch(self, words: list[str], prompt: str = "", is_vision: bool = False, image_bytes=None):
        """
        Main entry point.
        - Vision requests → Gemini only
        - Regular translation → Ollama (local) + Google Translate (free)
        - Fallback → Groq/OpenRouter (cloud) if Ollama fails
        """
        
        # ━━━ Vision OCR: Gemini only ━━━
        if is_vision:
            return self._call_gemini_vision(prompt, image_bytes)
        
        # ━━━ Regular translation: Ollama + Google Translate ━━━
        results = []
        self.last_review_items = []

        canonical_words = []
        seen = set()
        for w in words:
            cw = canonicalize_term(w)
            if not cw or cw in seen:
                continue
            if cw in STOP_WORDS or is_noisy_term(cw):
                self._mark_rejected(cw, "deterministic_noise")
                continue
            if cw in self.rejection_cache or cw in self.cache:
                continue
            seen.add(cw)
            canonical_words.append(cw)

        if not canonical_words:
            self._save_rejection_cache()
            return [], "none", 0, 0
        
        # ━━━ Priority 1: Cloud APIs (Extremely Fast) ━━━
        results_raw = self._call_cloud_fallback(canonical_words, prompt)
        provider = "cloud"
        
        # ━━━ Priority 2: Ollama (Slower Local Fallback) ━━━
        if not results_raw and self.ollama_available:
            results_raw = self._call_ollama_batch(canonical_words)
            provider = "ollama"
            
        results = []
        
        # ━━━ Cache results (only domains) ━━━
        returned_words = set()
        for item in results_raw:
            word = canonicalize_term(item.get("word", ""))
            if word:
                item["word"] = word
                bad_meaning, bad_reason = has_invalid_meaning(item.get("meaning", ""))
                if bad_meaning:
                    self._mark_rejected(word, bad_reason)
                    continue

                decision, review_reason = self._assess_term_validity(item)
                if decision == "review":
                    self.last_review_items.append({
                        "word": word,
                        "meaning": item.get("meaning", ""),
                        "domain": item.get("domain", "OTHER"),
                        "reason": review_reason,
                        "updated_at": now_iso(),
                    })
                    continue
                if decision == "reject":
                    self._mark_rejected(word, review_reason or "llm_rejected_non_technical")
                    continue

                returned_words.add(word)
                if item.get("domain") and item["domain"] != "OTHER":
                    self.domain_cache[word] = item["domain"]
                results.append(item)
        
        # Rejection cache: words sent but not returned = not technical
        for w in canonical_words:
            w_lower = canonicalize_term(w)
            if w_lower not in returned_words and w_lower not in self.cache:
                if w_lower not in {x.get("word", "") for x in self.last_review_items}:
                    self._mark_rejected(w_lower, "llm_rejected_or_non_technical")
        
        self._save_cache(DOMAIN_CACHE, self.domain_cache)
        self._save_rejection_cache()
        
        return results, provider, 0, 0

    def _call_gemini_vision(self, prompt, image_bytes):
        """Gemini Vision for OCR only."""
        try:
            from google import genai
            from google.genai import types
            
            client = genai.Client(api_key=self.keys["gemini"])
            contents = [
                prompt,
                types.Part.from_bytes(data=image_bytes, mime_type="image/png")
            ]
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=contents
            )
            tok_in = response.usage_metadata.prompt_token_count if hasattr(response, 'usage_metadata') and response.usage_metadata else 0
            tok_out = response.usage_metadata.candidates_token_count if hasattr(response, 'usage_metadata') and response.usage_metadata else 0
            
            return [{"ocr_result": response.text}], "gemini", tok_in, tok_out
        except Exception as e:
            print(f"  Gemini Vision error: {e}")
            return [], "gemini", 0, 0

    def _call_cloud_fallback(self, words, prompt):
        """Fallback to Groq/OpenRouter if Ollama isn't available."""
        now = time.time()
        prompt_text = prompt or self._make_prompt(words)
        
        providers = self.cloud_providers[self.cloud_rr_index:] + self.cloud_providers[:self.cloud_rr_index]
        for provider in providers:
            if not self.keys.get(provider) or now < self.rate_limited_until.get(provider, 0):
                continue
                
            try:
                if provider == "groq":
                    result = self._call_groq(prompt_text)
                elif provider == "openrouter":
                    result = self._call_openrouter(prompt_text)
                elif provider == "cerebras":
                    result = self._call_cerebras(prompt_text)
                elif provider == "together":
                    result = self._call_together(prompt_text)
                elif provider == "sambanova":
                    result = self._call_sambanova(prompt_text)

                if result:
                    self.cloud_rr_index = (self.cloud_providers.index(provider) + 1) % len(self.cloud_providers)
                    return result
            except Exception as e:
                err = str(e).lower()
                if "429" in err or "rate" in err or "quota" in err:
                    self.rate_limited_until[provider] = time.time() + 60
                self.cloud_rr_index = (self.cloud_providers.index(provider) + 1) % len(self.cloud_providers)
        
        return []

    def _make_prompt(self, words):
        return f"""You are a strict scientific dictionary editor.
    Before doing anything else, decide whether each word is a genuine technical term worth keeping in the dictionary.
    If it is not technical, skip it entirely.
    For each accepted word, return a JSON object with:
"w": the term (lowercase, lemmatized singular form only)
"m": a concise 8-15 word English technical definition
"d": classify into exactly ONE of: OS (Ocean Science), MET (Meteorology & Climate), GEO (Geoscience), TECH (Technology), ADM (Administration), ENV (Environment), OTHER

Return ONLY a valid JSON array of objects.

CRITICAL REJECTION CRITERIA - YOU MUST SKIP THE WORD ENTIRELY IF:
1. It is a basic/general English word (e.g., "worker", "workers", "table", "report", "committee", "day").
2. It is a Roman numeral (e.g., "xv", "iv", "ix").
3. It is a person's name or geographical city.
4. It is not a specialized scientific/technical concept.

Words: {json.dumps(words)}"""

    def _call_groq(self, prompt):
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.keys['groq']}", "Content-Type": "application/json"},
            json={
                "model": "llama-3.3-70b-versatile",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1, "max_tokens": 8000,
                "response_format": {"type": "json_object"}
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        
        # Parse JSON array out of response
        try:
            match = re.search(r'\[.*\]', content, re.DOTALL)
            if match:
                parsed = json.loads(match.group())
                if isinstance(parsed, list):
                    mapped_results = []
                    for item in parsed:
                        if isinstance(item, dict) and item.get("w"):
                            mapped_results.append({
                                "word": item.get("w"),
                                "meaning": item.get("m", ""),
                                "domain": item.get("d", "OTHER")
                            })
                    return mapped_results
        except json.JSONDecodeError:
            pass
            
        return []

    def _call_openrouter(self, prompt):
        response = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.keys['openrouter']}",
                "Content-Type": "application/json",
                "HTTP-Referer": "http://localhost:5050",
                "X-Title": "INCOIS Dictionary Agent"
            },
            json={
                "model": "meta-llama/llama-3.3-70b-instruct:free",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1,
                "response_format": {"type": "json_object"}
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        
        # Parse JSON array out of response
        try:
            match = re.search(r'\[.*\]', content, re.DOTALL)
            if match:
                parsed = json.loads(match.group())
                if isinstance(parsed, list):
                    mapped_results = []
                    for item in parsed:
                        if isinstance(item, dict) and item.get("w"):
                            mapped_results.append({
                                "word": item.get("w"),
                                "meaning": item.get("m", ""),
                                "domain": item.get("d", "OTHER")
                            })
                    return mapped_results
        except json.JSONDecodeError:
            pass
            
        return []

    def _call_cerebras(self, prompt):
        response = requests.post(
            "https://api.cerebras.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.keys['cerebras']}", "Content-Type": "application/json"},
            json={
                "model": "llama3.1-8b",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1, "max_tokens": 4000
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        return self._extract_json_array(data["choices"][0]["message"]["content"])

    def _call_together(self, prompt):
        response = requests.post(
            "https://api.together.xyz/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.keys['together']}", "Content-Type": "application/json"},
            json={
                "model": "meta-llama/Llama-3-70b-chat-hf",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1, "max_tokens": 4000
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        return self._extract_json_array(data["choices"][0]["message"]["content"])

    def _call_sambanova(self, prompt):
        response = requests.post(
            "https://api.sambanova.ai/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.keys['sambanova']}", "Content-Type": "application/json"},
            json={
                "model": "Meta-Llama-3.1-70B-Instruct",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1, "max_tokens": 4000
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        return self._extract_json_array(data["choices"][0]["message"]["content"])

    def _extract_json_array(self, content):
        """Helper method to parse JSON array from all providers."""
        try:
            match = re.search(r'\[.*\]', content, re.DOTALL)
            if match:
                parsed = json.loads(match.group())
                if isinstance(parsed, list):
                    mapped_results = []
                    for item in parsed:
                        if isinstance(item, dict) and item.get("w"):
                            mapped_results.append({
                                "word": item.get("w"),
                                "meaning": item.get("m", ""),
                                "domain": item.get("d", "OTHER")
                            })
                    return mapped_results
        except json.JSONDecodeError:
            pass
        return []
