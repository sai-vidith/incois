"""
pipeline.py — Headless Multi-Organization Dictionary Pipeline

Usage:
    python pipeline.py                    # Process all orgs in inbox/
    python pipeline.py --org INCOIS       # Process specific org only
    python pipeline.py --status           # Show pipeline status
    python pipeline.py --check            # Check null values in all dictionaries
    python pipeline.py --dry-run          # Scan inbox, detect orgs, don't process

Features:
    - Auto-detects organization from PDF cover page (Gemini Vision, cached)
    - Groups PDFs by org, builds separate dictionaries
    - Multi-provider LLM: Gemini → Groq → Local Ollama
    - Persistent state: survives crashes, resumes from exact checkpoint
    - Global translation cache: shared across all orgs (massive token savings)
    - Null value enforcement: 3-pass auto-fill for 100% completeness
"""

import os
import sys
import json
import time
import hashlib
import re
import argparse
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.term_quality import canonicalize_term, has_invalid_meaning

# Fix Windows console encoding for emojis
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
load_dotenv(os.path.join(ROOT_DIR, ".env"), override=True)

# ━━━━━━━━━━━━  CONSTANTS  ━━━━━━━━━━━━
INBOX_DIR = os.path.join(ROOT_DIR, "report_pdfs")
DICTIONARIES_DIR = os.path.join(ROOT_DIR, "dictionaries")
STATE_FILE = os.path.join(ROOT_DIR, "pipeline_state.json")
ORG_DETECT_CACHE = os.path.join(ROOT_DIR, ".org_detection_cache.json")
GEMINI_CACHE = os.path.join(ROOT_DIR, "gemini_cache.json")
DOMAIN_CACHE_FILE = os.path.join(ROOT_DIR, "domain_cache.json")

os.makedirs(INBOX_DIR, exist_ok=True)
os.makedirs(DICTIONARIES_DIR, exist_ok=True)


# ━━━━━━━━━━━━  PIPELINE STATE  ━━━━━━━━━━━━
class PipelineState:
    """Persistent state tracking — survives crashes and restarts."""
    
    def __init__(self):
        self.data = self._load()
    
    def _load(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {"pdfs": {}, "orgs": {}, "runs": [], "token_usage": {}}
    
    def save(self):
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
    
    def get_pdf_status(self, pdf_hash):
        return self.data.get("pdfs", {}).get(pdf_hash, {})
    
    def set_pdf_status(self, pdf_hash, status_dict):
        self.data.setdefault("pdfs", {})[pdf_hash] = status_dict
        self.save()
    
    def get_org_status(self, org_name):
        return self.data.get("orgs", {}).get(org_name, {})
    
    def set_org_status(self, org_name, status_dict):
        self.data.setdefault("orgs", {})[org_name] = status_dict
        self.save()
    
    def log_run(self, summary):
        self.data.setdefault("runs", []).append({
            "timestamp": datetime.now().isoformat(),
            **summary
        })
        # Keep last 50 runs
        self.data["runs"] = self.data["runs"][-50:]
        self.save()
    
    def add_token_usage(self, provider, tokens_in, tokens_out):
        today = datetime.now().strftime("%Y-%m-%d")
        key = f"{provider}_{today}"
        usage = self.data.setdefault("token_usage", {})
        if key not in usage:
            usage[key] = {"in": 0, "out": 0, "calls": 0}
        usage[key]["in"] += tokens_in
        usage[key]["out"] += tokens_out
        usage[key]["calls"] += 1
        self.save()


# ━━━━━━━━━━━━  MULTI-PROVIDER LLM  ━━━━━━━━━━━━
class MultiProviderLLM:
    """Routes LLM calls across multiple providers with automatic failover."""
    
    def __init__(self, state: PipelineState):
        self.state = state
        self.providers = []
        self._setup_providers()
    
    def _setup_providers(self):
        # 1. Gemini (primary)
        gemini_keys = self._get_gemini_keys()
        for i, key in enumerate(gemini_keys):
            self.providers.append({"name": f"gemini_{i+1}", "type": "gemini", "key": key, "failed": False})
        
        # 2. Groq (fast fallback)
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        if groq_key:
            self.providers.append({"name": "groq", "type": "groq", "key": groq_key, "failed": False})
        
        # 3. Together AI (second fallback)
        together_key = os.getenv("TOGETHER_API_KEY", "").strip()
        if together_key:
            self.providers.append({"name": "together", "type": "together", "key": together_key, "failed": False})
        
        if not self.providers:
            print("❌ No API keys found! Set GEMINI_API_KEY in .env")
            sys.exit(1)
        
        available = [p["name"] for p in self.providers]
        print(f"🔑 LLM Providers: {', '.join(available)}")
    
    def _get_gemini_keys(self):
        keys = []
        # Support GEMINI_API_KEY, GEMINI_API_KEY_1, GEMINI_API_KEY_2, etc.
        base = os.getenv("GEMINI_API_KEY", "").strip()
        if base:
            keys.append(base)
        for i in range(1, 10):
            k = os.getenv(f"GEMINI_API_KEY_{i}", "").strip()
            if k and k not in keys:
                keys.append(k)
        return keys
    
    def _get_active_provider(self):
        for p in self.providers:
            if not p["failed"]:
                return p
        # All failed — reset and retry
        print("⚠️  All providers failed. Resetting and retrying...")
        for p in self.providers:
            p["failed"] = False
        return self.providers[0] if self.providers else None
    
    def call(self, prompt, output_schema=None, batch_size=25):
        """Call LLM with automatic provider rotation on failure."""
        max_attempts = len(self.providers) * 2
        
        for attempt in range(max_attempts):
            provider = self._get_active_provider()
            if not provider:
                raise RuntimeError("No LLM providers available")
            
            try:
                if provider["type"] == "gemini":
                    result, tok_in, tok_out = self._call_gemini(provider["key"], prompt, output_schema)
                elif provider["type"] == "groq":
                    result, tok_in, tok_out = self._call_groq(provider["key"], prompt)
                elif provider["type"] == "together":
                    result, tok_in, tok_out = self._call_together(provider["key"], prompt)
                else:
                    raise ValueError(f"Unknown provider type: {provider['type']}")
                
                self.state.add_token_usage(provider["name"], tok_in, tok_out)
                return result, tok_in, tok_out, provider["name"]
                
            except Exception as e:
                error_str = str(e).lower()
                if "429" in error_str or "rate" in error_str or "quota" in error_str or "resource" in error_str:
                    print(f"  ⚠️  Rate limit on {provider['name']}: {e}")
                    provider["failed"] = True
                    time.sleep(5)
                    continue
                elif "500" in error_str or "503" in error_str:
                    print(f"  ⚠️  Server error on {provider['name']}: {e}")
                    time.sleep(10)
                    continue
                else:
                    print(f"  ❌ Error on {provider['name']}: {e}")
                    time.sleep(5)
                    continue
        
        raise RuntimeError("All LLM providers exhausted after max attempts")
    
    def _call_gemini(self, api_key, prompt, output_schema=None):
        from google import genai
        from google.genai import types
        from pydantic import BaseModel, Field
        
        class TermOutput(BaseModel):
            word: str = Field(description="The extracted technical term in lowercase")
            hindi_word: str = Field(description="The Hindi translation or transliteration in Devanagari")
            meaning: str = Field(description="A 5-15 word English definition of the term")
            hindi_meaning: str = Field(description="The Hindi translation of the meaning in Devanagari")
            domain: str = Field(description="Domain code: OS, MET, GEO, TECH, ADM, ENV, or OTHER")
        
        client = genai.Client(api_key=api_key)
        
        config = types.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=8000,
            response_mime_type="application/json",
            response_schema=output_schema or list[TermOutput],
        )
        
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=config
        )
        
        tok_in = response.usage_metadata.prompt_token_count if hasattr(response, 'usage_metadata') and response.usage_metadata else 0
        tok_out = response.usage_metadata.candidates_token_count if hasattr(response, 'usage_metadata') and response.usage_metadata else 0
        
        parsed = [obj.model_dump() for obj in response.parsed] if response.parsed else []
        return parsed, tok_in, tok_out
    
    def _call_groq(self, api_key, prompt):
        """Call Groq API (Llama 3.3 70B)."""
        import requests as req
        
        response = req.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "llama-3.3-70b-versatile",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1,
                "max_tokens": 8000,
                "response_format": {"type": "json_object"},
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        
        tok_in = data.get("usage", {}).get("prompt_tokens", 0)
        tok_out = data.get("usage", {}).get("completion_tokens", 0)
        
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        
        # Handle various response formats
        if isinstance(parsed, dict):
            # Groq sometimes wraps in {"results": [...]} or {"terms": [...]}
            for key in ["results", "terms", "data", "words", "items"]:
                if key in parsed and isinstance(parsed[key], list):
                    parsed = parsed[key]
                    break
            else:
                parsed = [parsed]
        
        return parsed, tok_in, tok_out
    
    def _call_together(self, api_key, prompt):
        """Call Together AI API."""
        import requests as req
        
        response = req.post(
            "https://api.together.xyz/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "meta-llama/Llama-3.1-70B-Instruct-Turbo",
                "messages": [{"role": "user", "content": prompt + "\n\nReturn ONLY a valid JSON array."}],
                "temperature": 0.1,
                "max_tokens": 8000,
            },
            timeout=60
        )
        response.raise_for_status()
        data = response.json()
        
        tok_in = data.get("usage", {}).get("prompt_tokens", 0)
        tok_out = data.get("usage", {}).get("completion_tokens", 0)
        
        content = data["choices"][0]["message"]["content"]
        # Extract JSON from response
        json_match = re.search(r'\[.*\]', content, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group())
        else:
            parsed = json.loads(content)
        
        return parsed, tok_in, tok_out


# ━━━━━━━━━━━━  ORG DETECTION  ━━━━━━━━━━━━
def load_org_cache():
    if os.path.exists(ORG_DETECT_CACHE):
        try:
            with open(ORG_DETECT_CACHE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_org_cache(cache):
    with open(ORG_DETECT_CACHE, "w") as f:
        json.dump(cache, f, indent=2)

def detect_org_from_filename(filename):
    """Try to detect org from filename patterns like NIO_AR_2024-25.pdf."""
    known_orgs = ["INCOIS", "NIO", "IITM", "IMD", "NIOT", "NCPOR", "NCCR", "NCESS", "NCS", "CMLRE", "NCMRWF"]
    name_upper = filename.upper()
    for org in known_orgs:
        if org in name_upper:
            return org
    return None

def detect_org_from_pdf(pdf_path, api_key):
    """Use Gemini Vision to detect organization from first page."""
    org_cache = load_org_cache()
    
    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()
    
    pdf_hash = hashlib.md5(pdf_bytes).hexdigest()
    
    # Check cache
    if pdf_hash in org_cache:
        return org_cache[pdf_hash]
    
    # Try filename first
    filename_org = detect_org_from_filename(os.path.basename(pdf_path))
    if filename_org:
        org_cache[pdf_hash] = filename_org
        save_org_cache(org_cache)
        return filename_org
    
    # Use Gemini Vision
    try:
        import fitz
        doc = fitz.open("pdf", pdf_bytes)
        page = doc[0]
        pix = page.get_pixmap(dpi=150)
        img_bytes = pix.tobytes("png")
        doc.close()
        
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key)
        
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[
                "Look at this document page. Extract ONLY the main organization, institution, or company name (the publisher/author of this report). Return ONLY the short acronym or abbreviated name if one exists (e.g. 'INCOIS', 'ISRO', 'DRDO'), otherwise return the shortest recognizable name. Return NOTHING else — just the name, no quotes, no explanation.",
                types.Part.from_bytes(data=img_bytes, mime_type="image/png")
            ]
        )
        name = response.text.strip().strip('"').strip("'").strip() if response.text else ""
        name = re.sub(r'[^\w\s\-\.]', '', name).strip()
        
        if len(name) > 1 and len(name) <= 50:
            org_cache[pdf_hash] = name
            save_org_cache(org_cache)
            return name
    except Exception as e:
        print(f"  ⚠️  Vision detection failed: {e}")
    
    return "Unknown"


# ━━━━━━━━━━━━  CORE PIPELINE  ━━━━━━━━━━━━
def scan_inbox():
    """Scan inbox/ for PDF files, return list of (path, org_name)."""
    pdfs = []
    if not os.path.exists(INBOX_DIR):
        return pdfs
    
    for root, dirs, files in os.walk(INBOX_DIR):
        for f in files:
            if f.lower().endswith('.pdf'):
                pdfs.append(os.path.join(root, f))
    
    return sorted(pdfs)

def load_cache(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_cache(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def process_org(org_name, pdf_paths, state, llm):
    """Full pipeline for one organization."""
    from core.pdf_handler import load_spacy_model, get_candidate_words_for_pdf
    from core.excel_handler import create_combined_dictionary
    
    print(f"\n{'='*60}")
    print(f"🏢 Processing: {org_name} ({len(pdf_paths)} PDFs)")
    print(f"{'='*60}")
    
    # Load existing dictionary as base
    dict_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
    existing_terms = {}
    
    if os.path.exists(dict_path):
        try:
            import pandas as pd
            df = pd.read_excel(dict_path, sheet_name="Master Dictionary").fillna("")
            cols = df.columns
            for _, row in df.iterrows():
                word = str(row.get(cols[0], "")).strip()
                if not word or word == "nan":
                    continue
                w_lower = canonicalize_term(word)
                if not w_lower:
                    continue
                existing_terms[w_lower] = {
                    "word": w_lower,
                    "hindi_word": str(row.get(cols[1], "")).strip() if len(cols) > 1 else "",
                    "meaning": str(row.get(cols[2], "")).strip() if len(cols) > 2 else "",
                    "hindi_meaning": str(row.get(cols[3], "")).strip() if len(cols) > 3 else "",
                    "domain": str(row.get(cols[4], "")).strip() if len(cols) > 4 else "OTHER",
                    "source_report": str(row.get(cols[5], "")).strip() if len(cols) > 5 else "",
                }
                # Clean nan values
                for k in ["hindi_word", "meaning", "hindi_meaning", "source_report"]:
                    if existing_terms[w_lower][k] == "nan":
                        existing_terms[w_lower][k] = ""
                if existing_terms[w_lower]["domain"] in ["nan", ""]:
                    existing_terms[w_lower]["domain"] = "OTHER"
            print(f"  📗 Loaded existing dictionary: {len(existing_terms)} terms")
        except Exception as e:
            print(f"  ⚠️  Could not load existing dictionary: {e}")
    
    # Step 1: NLP extraction from PDFs
    print(f"\n  📖 Step 1: Extracting technical terms from PDFs...")
    nlp = load_spacy_model()
    global_words = set()
    source_mapping = {}
    
    for pdf_path in pdf_paths:
        pdf_name = os.path.splitext(os.path.basename(pdf_path))[0]
        pdf_hash = hashlib.md5(open(pdf_path, "rb").read()).hexdigest()
        
        pdf_status = state.get_pdf_status(pdf_hash)
        
        print(f"    📄 {pdf_name}...", end=" ", flush=True)
        
        with open(pdf_path, "rb") as f:
            pdf_bytes = f.read()
        
        start = time.perf_counter()
        word_pages, cached = get_candidate_words_for_pdf(pdf_bytes, nlp)
        elapsed = time.perf_counter() - start
        
        for w in word_pages:
            canonical = canonicalize_term(w)
            if not canonical:
                continue
            global_words.add(canonical)
            source_mapping.setdefault(canonical, set()).add(pdf_name)
        
        print(f"{'⚡ cached' if cached else f'{elapsed:.1f}s'} → {len(word_pages)} words")
        
        state.set_pdf_status(pdf_hash, {
            "file": pdf_name,
            "org": org_name,
            "phase": "nlp_done",
            "words": len(word_pages),
            "timestamp": datetime.now().isoformat()
        })
    
    # Step 2: Identify new words needing translation
    gemini_cache = load_cache(GEMINI_CACHE)
    domain_cache = load_cache(DOMAIN_CACHE_FILE)
    
    new_words = [w for w in global_words if w not in existing_terms]
    uncached_words = [w for w in new_words if w not in gemini_cache]
    uncached_words = sorted(uncached_words)
    
    print(f"\n  📊 Step 2: Word Analysis")
    print(f"    Total from PDFs:    {len(global_words)}")
    print(f"    Already in dict:    {len(global_words) - len(new_words)}")
    print(f"    New words:          {len(new_words)}")
    print(f"    In global cache:    {len(new_words) - len(uncached_words)}")
    print(f"    Need translation:   {len(uncached_words)}")
    
    # Step 3: Translate new words
    if uncached_words:
        print(f"\n  🌐 Step 3: Translating {len(uncached_words)} words...")
        
        batch_size = 15 if len(uncached_words) <= 100 else 25
        batches = [uncached_words[i:i+batch_size] for i in range(0, len(uncached_words), batch_size)]
        
        total_in, total_out = 0, 0
        
        for idx, batch in enumerate(batches):
            pct = (idx + 1) / len(batches) * 100
            print(f"    Batch {idx+1}/{len(batches)} ({len(batch)} words, {pct:.0f}%)...", end=" ", flush=True)
            
            prompt = f"""From this {org_name} report word list, keep ONLY technical terms and multi-word concepts. Remove names, places, and overly common generic words.

For each kept term return JSON: {{"word":"lowercase extracted term","hindi_word":"Devanagari translation/transliteration","meaning":"5-15 word English definition","hindi_meaning":"Hindi translation of the meaning in Devanagari","domain":"CODE"}}
Domain codes: OS=Ocean Science, MET=Meteorology, GEO=Geoscience, TECH=Technology, ADM=Administration, ENV=Environment, OTHER=Other

Return a valid JSON array. EVERY term kept must be included.

Words: {json.dumps(batch)}"""
            
            try:
                results, tok_in, tok_out, provider = llm.call(prompt)
                total_in += tok_in
                total_out += tok_out
                
                for item in results:
                    w = canonicalize_term(item.get("word", ""))
                    if w:
                        bad_meaning, _ = has_invalid_meaning(item.get("meaning", ""))
                        if bad_meaning:
                            continue
                        item["word"] = w
                        gemini_cache[w] = item
                        if item.get("domain"):
                            domain_cache[w] = item["domain"]
                
                save_cache(GEMINI_CACHE, gemini_cache)
                save_cache(DOMAIN_CACHE_FILE, domain_cache)
                
                print(f"✅ {len(results)} terms via {provider}")
                
            except Exception as e:
                print(f"❌ {e}")
                # Save progress and continue
                save_cache(GEMINI_CACHE, gemini_cache)
                save_cache(DOMAIN_CACHE_FILE, domain_cache)
            
            if idx < len(batches) - 1:
                time.sleep(4)
        
        print(f"    📊 Tokens used: Input={total_in:,} Output={total_out:,}")
    else:
        print(f"\n  ✅ Step 3: All words already cached — 0 API calls needed!")
    
    # Step 4: Build final dictionary
    print(f"\n  📊 Step 4: Building {org_name} dictionary...")
    
    final_dict = dict(existing_terms)
    
    for w in new_words:
        if w in gemini_cache:
            item = dict(gemini_cache[w])
            item["word"] = canonicalize_term(item.get("word", w))
            item["source_report"] = ", ".join(sorted(source_mapping.get(w, ["Unknown"])))
            final_dict[w] = item
    
    # Apply domain cache
    for w, item in final_dict.items():
        if w in domain_cache:
            item["domain"] = domain_cache[w]
    
    # Fill source reports for existing terms found in new PDFs
    for w, item in final_dict.items():
        if not item.get("source_report") and w in source_mapping:
            item["source_report"] = ", ".join(sorted(source_mapping[w]))
    
    final_list = sorted(final_dict.values(), key=lambda x: str(x.get("word", "")).lower())
    
    # Generate Excel
    excel_data = create_combined_dictionary(final_list)
    
    # Save to dictionaries/
    with open(dict_path, "wb") as f:
        f.write(excel_data)
    
    print(f"  💾 Saved: {dict_path}")
    print(f"  📊 Total terms: {len(final_list)}")
    
    state.set_org_status(org_name, {
        "phase": "dictionary_built",
        "terms": len(final_list),
        "pdfs": len(pdf_paths),
        "timestamp": datetime.now().isoformat()
    })
    
    return final_list


def check_nulls(org_name, state, llm):
    """Check a dictionary for null values and auto-fill them. Max 3 passes."""
    import pandas as pd
    from core.excel_handler import create_combined_dictionary
    
    dict_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
    if not os.path.exists(dict_path):
        print(f"  ⚠️  No dictionary found for {org_name}")
        return
    
    for pass_num in range(1, 4):
        df = pd.read_excel(dict_path, sheet_name="Master Dictionary").fillna("")
        cols = df.columns
        
        # Find rows with missing values
        missing = []
        records = []
        
        for _, row in df.iterrows():
            eng = str(row.get(cols[0], "")).strip()
            if not eng or eng == "nan":
                continue
            
            hin = str(row.get(cols[1], "")).strip() if len(cols) > 1 else ""
            eng_def = str(row.get(cols[2], "")).strip() if len(cols) > 2 else ""
            hin_def = str(row.get(cols[3], "")).strip() if len(cols) > 3 else ""
            dom = str(row.get(cols[4], "")).strip() if len(cols) > 4 else "OTHER"
            src = str(row.get(cols[5], "")).strip() if len(cols) > 5 else ""
            
            for v in ["hin", "eng_def", "hin_def", "dom", "src"]:
                if eval(v) == "nan":
                    exec(f"{v} = ''")
            
            hin = "" if hin == "nan" else hin
            eng_def = "" if eng_def == "nan" else eng_def
            hin_def = "" if hin_def == "nan" else hin_def
            dom = "OTHER" if dom in ["nan", ""] else dom
            src = "" if src == "nan" else src
            
            rec = {"word": eng, "hindi_word": hin, "meaning": eng_def, "hindi_meaning": hin_def, "domain": dom, "source_report": src}
            records.append(rec)
            
            if not hin or not eng_def or not hin_def or dom == "OTHER":
                missing.append(eng)
        
        if not missing:
            print(f"  ✅ {org_name}: 100% complete ({len(records)} terms, 0 nulls)")
            return
        
        print(f"  🔧 Pass {pass_num}: Fixing {len(missing)} incomplete entries...")
        
        gemini_cache = load_cache(GEMINI_CACHE)
        
        batch_size = 15 if len(missing) <= 100 else 25
        batches = [missing[i:i+batch_size] for i in range(0, len(missing), batch_size)]
        
        for idx, batch in enumerate(batches):
            prompt = f"""You are an expert Science Translator fixing a dictionary by providing missing values.

CRITICAL: Return exactly {len(batch)} JSON objects. Do NOT skip ANY word. Provide ALL fields.

For EACH word, return: {{"word":"exact original term","hindi_word":"Devanagari translation","meaning":"5-15 word English definition","hindi_meaning":"Hindi translation of the meaning in Devanagari","domain":"CODE"}}
Domain codes: OS=Ocean Science, MET=Meteorology, GEO=Geoscience, TECH=Technology, ADM=Administration, ENV=Environment, OTHER=Other

Words: {json.dumps(batch)}"""
            
            try:
                results, tok_in, tok_out, provider = llm.call(prompt)
                
                results_dict = {}
                for item in results:
                    key = canonicalize_term(item.get("word", ""))
                    if not key:
                        continue
                    bad_meaning, _ = has_invalid_meaning(item.get("meaning", ""))
                    if bad_meaning:
                        continue
                    item["word"] = key
                    results_dict[key] = item
                
                for rec in records:
                    w_lower = canonicalize_term(rec["word"])
                    if w_lower in results_dict:
                        new = results_dict[w_lower]
                        if not rec["hindi_word"] and new.get("hindi_word"):
                            rec["hindi_word"] = new["hindi_word"]
                        if not rec["meaning"] and new.get("meaning"):
                            rec["meaning"] = new["meaning"]
                        if not rec["hindi_meaning"] and new.get("hindi_meaning"):
                            rec["hindi_meaning"] = new["hindi_meaning"]
                        if rec["domain"] == "OTHER" and new.get("domain") and new["domain"] != "OTHER":
                            rec["domain"] = new["domain"]
                        
                        # Update global cache
                        gemini_cache[w_lower] = {**rec}
                
                save_cache(GEMINI_CACHE, gemini_cache)
                
            except Exception as e:
                print(f"    ❌ Batch {idx+1} failed: {e}")
            
            if idx < len(batches) - 1:
                time.sleep(4)
        
        # Rebuild Excel
        records = sorted(records, key=lambda x: x.get("word", "").lower())
        excel_data = create_combined_dictionary(records)
        with open(dict_path, "wb") as f:
            f.write(excel_data)
        
        print(f"    💾 Updated: {dict_path}")
    
    print(f"  ⚠️  {org_name}: Some nulls may remain after 3 passes. Check manually.")


# ━━━━━━━━━━━━  MAIN PIPELINE  ━━━━━━━━━━━━
def run_pipeline(target_org=None, dry_run=False):
    print("\n" + "═"*60)
    print("🚀 MULTI-ORG DICTIONARY PIPELINE")
    print(f"   Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("═"*60)
    
    state = PipelineState()
    
    # Step 1: Scan inbox
    pdf_paths = scan_inbox()
    print(f"\n📁 Found {len(pdf_paths)} PDFs in inbox/")
    
    if not pdf_paths:
        print("   No PDFs found. Drop files into inbox/ folder.")
        return
    
    # Step 2: Detect orgs
    print(f"\n🔍 Detecting organizations...")
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    
    org_groups = {}
    for pdf_path in pdf_paths:
        filename = os.path.basename(pdf_path)
        org = detect_org_from_filename(filename)
        
        if not org and gemini_key:
            org = detect_org_from_pdf(pdf_path, gemini_key)
        
        if not org:
            org = "Unknown"
        
        org_groups.setdefault(org, []).append(pdf_path)
        print(f"  📄 {filename:40s} → {org}")
    
    print(f"\n📊 Organizations detected: {len(org_groups)}")
    for org, paths in sorted(org_groups.items()):
        print(f"  🏢 {org}: {len(paths)} PDFs")
    
    if dry_run:
        print("\n🏁 Dry run complete. No processing done.")
        return
    
    # Step 3: Process each org
    llm = MultiProviderLLM(state)
    
    for org_name, paths in sorted(org_groups.items()):
        if target_org and org_name.upper() != target_org.upper():
            print(f"\n  ⏩ Skipping {org_name} (not target)")
            continue
        
        if org_name == "Unknown":
            print(f"\n  ⚠️  Skipping {len(paths)} unidentified PDFs")
            continue
        
        try:
            process_org(org_name, paths, state, llm)
        except RuntimeError as e:
            if "exhausted" in str(e).lower():
                print(f"\n  🛑 API quota exhausted during {org_name}. Progress saved. Resume later.")
                state.log_run({"status": "paused", "org": org_name, "reason": str(e)})
                return
            raise
    
    # Step 4: Null check pass
    print(f"\n{'='*60}")
    print(f"✅ NULL VALUE CHECK")
    print(f"{'='*60}")
    
    for org_name in sorted(org_groups.keys()):
        if org_name == "Unknown":
            continue
        if target_org and org_name.upper() != target_org.upper():
            continue
        check_nulls(org_name, state, llm)
    
    state.log_run({"status": "completed", "orgs": list(org_groups.keys())})
    
    print(f"\n{'='*60}")
    print(f"🎉 PIPELINE COMPLETE!")
    print(f"{'='*60}")
    
    # Summary
    for org_name in sorted(org_groups.keys()):
        if org_name == "Unknown":
            continue
        dict_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
        if os.path.exists(dict_path):
            size_mb = os.path.getsize(dict_path) / (1024*1024)
            print(f"  📗 {org_name}: {dict_path} ({size_mb:.1f} MB)")


def show_status():
    """Show pipeline status from state file."""
    state = PipelineState()
    
    print("\n" + "="*60)
    print("📊 PIPELINE STATUS")
    print("="*60)
    
    # Orgs
    print("\n🏢 Organizations:")
    for org, info in sorted(state.data.get("orgs", {}).items()):
        phase = info.get("phase", "unknown")
        terms = info.get("terms", 0)
        ts = info.get("timestamp", "?")
        print(f"  {'✅' if phase == 'dictionary_built' else '🔄'} {org}: {terms} terms ({phase}) — {ts}")
    
    # PDFs
    pdfs = state.data.get("pdfs", {})
    if pdfs:
        print(f"\n📄 PDFs Processed: {len(pdfs)}")
        for h, info in list(pdfs.items())[:20]:
            print(f"  {'✅' if info.get('phase') == 'nlp_done' else '🔄'} {info.get('file', h[:8])}: {info.get('words', '?')} words")
    
    # Token usage
    usage = state.data.get("token_usage", {})
    if usage:
        print(f"\n📊 Token Usage:")
        for key, info in sorted(usage.items()):
            print(f"  {key}: {info.get('in', 0):,} in / {info.get('out', 0):,} out ({info.get('calls', 0)} calls)")
    
    # Runs
    runs = state.data.get("runs", [])
    if runs:
        print(f"\n📜 Last 5 Runs:")
        for run in runs[-5:]:
            print(f"  {run.get('timestamp', '?')}: {run.get('status', '?')} — {run.get('orgs', run.get('org', '?'))}")
    
    # Dictionaries on disk
    print(f"\n📁 Dictionaries in {DICTIONARIES_DIR}:")
    if os.path.exists(DICTIONARIES_DIR):
        for f in sorted(os.listdir(DICTIONARIES_DIR)):
            if f.endswith('.xlsx'):
                size = os.path.getsize(os.path.join(DICTIONARIES_DIR, f)) / (1024*1024)
                print(f"  📗 {f} ({size:.1f} MB)")


def check_all_nulls():
    """Check all dictionaries for null values."""
    import pandas as pd
    
    print("\n" + "="*60)
    print("🔍 NULL VALUE CHECK — All Dictionaries")
    print("="*60)
    
    if not os.path.exists(DICTIONARIES_DIR):
        print("  No dictionaries found.")
        return
    
    for f in sorted(os.listdir(DICTIONARIES_DIR)):
        if not f.endswith('.xlsx'):
            continue
        
        path = os.path.join(DICTIONARIES_DIR, f)
        try:
            df = pd.read_excel(path, sheet_name="Master Dictionary").fillna("")
            total = len(df)
            
            cols = df.columns
            nulls = {}
            for i, col in enumerate(cols[:5]):
                if i == 0:
                    continue  # Skip English Term (shouldn't be null)
                n_empty = sum(1 for _, row in df.iterrows() if str(row.get(col, "")).strip() in ["", "nan"])
                if n_empty > 0:
                    nulls[col] = n_empty
            
            if nulls:
                pct = (1 - sum(nulls.values()) / (total * 4)) * 100
                print(f"\n  ⚠️  {f} ({total} terms, {pct:.1f}% complete)")
                for col, count in nulls.items():
                    print(f"     {col}: {count} missing ({count/total*100:.1f}%)")
            else:
                print(f"  ✅ {f} ({total} terms, 100% complete)")
                
        except Exception as e:
            print(f"  ❌ {f}: Error reading — {e}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Multi-Org Dictionary Pipeline")
    parser.add_argument("--org", type=str, help="Process specific org only")
    parser.add_argument("--status", action="store_true", help="Show pipeline status")
    parser.add_argument("--check", action="store_true", help="Check null values in all dictionaries")
    parser.add_argument("--dry-run", action="store_true", help="Scan and detect only, no processing")
    args = parser.parse_args()
    
    if args.status:
        show_status()
    elif args.check:
        check_all_nulls()
    else:
        run_pipeline(target_org=args.org, dry_run=args.dry_run)
