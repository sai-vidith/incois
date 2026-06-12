import streamlit as st
import json
import os
import sys
import time
from pydantic import BaseModel, Field

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

BATCH_SIZE = 25
DOMAIN_BATCH_SIZE = 100
GEMINI_MODEL = "gemini-2.5-flash"  
MAX_RETRIES = 3
CACHE_FILE = os.path.join(ROOT_DIR, "gemini_cache.json")
DOMAIN_CACHE_FILE = os.path.join(ROOT_DIR, "domain_cache.json")

class TermOutput(BaseModel):
    word: str = Field(description="The extracted technical term in lowercase")
    hindi_word: str = Field(description="The Hindi translation or transliteration in Devanagari")
    meaning: str = Field(description="A 5-15 word English definition of the term")
    hindi_meaning: str = Field(description="The Hindi translation of the meaning in Devanagari")
    domain: str = Field(description="Domain code: OS, MET, GEO, TECH, ADM, ENV, or OTHER")

class DomainOutput(BaseModel):
    word: str = Field(description="The exact term verbatim from input")
    domain: str = Field(description="Domain code: OS, MET, GEO, TECH, ADM, ENV, or OTHER")

def get_api_key():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        st.error("❌ GEMINI_API_KEY not found in `.env` file!")
        return None
    return api_key

def load_gemini_cache():
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_gemini_cache(cache_data):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache_data, f, ensure_ascii=False, indent=2)

def load_domain_cache():
    if os.path.exists(DOMAIN_CACHE_FILE):
        try:
            with open(DOMAIN_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_domain_cache(cache_data):
    with open(DOMAIN_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache_data, f, ensure_ascii=False, indent=2)

def call_gemini(api_key, prompt, output_schema=list[TermOutput]):
    if not HAS_GENAI:
        st.error("Please install the new Google GenAI SDK: `pip install google-genai`")
        st.stop()

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=8000,
            response_mime_type="application/json",
            response_schema=output_schema,
        )
    )

    if hasattr(response, 'usage_metadata') and response.usage_metadata:
        in_tok = response.usage_metadata.prompt_token_count
        out_tok = response.usage_metadata.candidates_token_count
    else:
        in_tok = 0
        out_tok = 0

    parsed_items = [obj.model_dump() for obj in response.parsed] if response.parsed else []
    return parsed_items, in_tok, out_tok

def process_with_llm(new_word_list, api_key, progress_bar, status_text, cache=None, callback=None, is_auto_fill=False, company_name="Organization"):
    """
    Sends ONLY the new, un-cached words to Gemini in batches.
    Calls `callback()` after every successful batch to update the UI/Excel if provided.
    """
    all_results = []
    total_in = 0
    total_out = 0

    if not new_word_list:
        return [], 0, 0

    # Token Optimization for speed: 
    # If we have a small number of words, use smaller batches to force Gemini to generate shorter JSON sequences super fast.
    # If we have massive amounts of words, use larger batches to save on input token context repeating.
    current_batch_size = 15 if len(new_word_list) <= 100 else BATCH_SIZE
    
    batches = [new_word_list[i : i + current_batch_size] for i in range(0, len(new_word_list), current_batch_size)]

    for idx, batch in enumerate(batches):
        if progress_bar:
            progress_bar.progress((idx + 1) / len(batches))
        if status_text:
            status_text.text(f"LLM batch {idx + 1}/{len(batches)} (Translating {len(batch)} new words instantly) …")

        if is_auto_fill:
            prompt = f"""You are an expert Oceanography & Science Translator fixing a dictionary by providing missing values.
            
CRITICAL INSTRUCTION 1: Do NOT skip, delete, or filter out ANY words. You MUST return exactly {len(batch)} JSON objects corresponding 1-to-1 with the input words. 
CRITICAL INSTRUCTION 2: You MUST provide an English definition and a Hindi meaning for EVERY word. Do not leave them blank. If a word seems common, define it in a scientific/technical context.

For EACH word, return a JSON object: {{"word":"exact original term from the input","hindi_word":"Devanagari translation","meaning":"5-15 word English definition","hindi_meaning":"Hindi translation of the meaning in Devanagari","domain":"CODE"}}
Domain codes: OS=Ocean Science, MET=Meteorology, GEO=Geoscience, TECH=Technology, ADM=Administration, ENV=Environment, OTHER=Other

Return a valid JSON array of objects.

Words: {json.dumps(batch)}"""
        else:
                        prompt = f"""You are an expert Oceanography & Science Terminology Filter and Dictionary Builder.

TASK:
From the given word list, you must:
1. FILTER OUT all non-technical, generic, everyday, informal, and irrelevant words.
2. REMOVE person names, organization names, institution names, place names, country/city names, Roman numerals, and silly/noisy tokens.
3. RETAIN ONLY domain-specific technical terms related to science, oceanography, meteorology, geoscience, engineering, environment, or data/technology.
4. MERGE and standardize variants (plural, singular, -ing, -ed, repeated surface forms) into one best canonical technical term.
5. For multi-word technical concepts, keep the meaningful combined form (example: sea surface temperature).

CRITICAL QUALITY RULES:
- Keep ONLY technical terms.
- No duplicates.
- No plural redundancies.
- No casual/common words.
- No entries with invalid/weak meanings.
- If a term is ambiguous, prefer the scientific/technical interpretation.

OUTPUT FORMAT:
Return ONLY a valid JSON array. No extra text.
Each object MUST use exactly these keys:
{{
    "word": "standardized technical term in English lowercase",
    "hindi_word": "technical Hindi term/transliteration in Devanagari",
    "meaning": "precise scientific/technical definition in English (8-20 words)",
    "hindi_meaning": "accurate Hindi technical meaning in Devanagari",
    "domain": "OS|MET|GEO|TECH|ADM|ENV|OTHER"
}}

Domain codes:
OS=Ocean Science, MET=Meteorology & Climate, GEO=Geoscience, TECH=Technology, ADM=Administration, ENV=Environment, OTHER=Other.

IMPORTANT:
- Return JSON array only.
- Do not include rejected words.
- Do not output placeholders like "not valid", "not found in scientific literature", "unable to process".

Words: {json.dumps(batch)}"""

        for attempt in range(MAX_RETRIES):
            try:
                parsed_items, tok_in, tok_out = call_gemini(api_key, prompt, output_schema=list[TermOutput])
                total_in += tok_in
                total_out += tok_out

                if parsed_items:
                    all_results.extend(parsed_items)
                    if cache is not None:
                        for item in parsed_items:
                            w = item.get("word", "").lower().strip()
                            if w:
                                cache[w] = item
                        save_gemini_cache(cache)
                
                # Trigger UI callback update after successful batch write
                if callback:
                    callback()
                    
                break
            except Exception as e:
                wait_time = 5 * (attempt + 1)
                st.warning(f"Batch {idx + 1}: Error ({e}). Waiting {wait_time}s…")
                time.sleep(wait_time)

        if idx < len(batches) - 1:
            time.sleep(4)

    return all_results, total_in, total_out


def process_domain_only_with_llm(words_list, api_key, progress_bar, status_text, cache=None, callback=None):
    """
    Sends purely words that need only domain classification to Gemini in large batches.
    Calls `callback()` after every successful batch to update the UI/Excel if provided.
    """
    all_results = []
    total_in = 0
    total_out = 0

    if not words_list:
        return [], 0, 0

    batches = [words_list[i : i + DOMAIN_BATCH_SIZE] for i in range(0, len(words_list), DOMAIN_BATCH_SIZE)]

    for idx, batch in enumerate(batches):
        if progress_bar:
            progress_bar.progress((idx + 1) / len(batches))
        if status_text:
            status_text.text(f"LLM Domain Batch {idx + 1}/{len(batches)} (Categorizing {len(batch)} words) …")

        prompt = f"""For each of these technical terms, assign the most appropriate Domain.

Domain codes: OS=Ocean Science, MET=Meteorology, GEO=Geoscience, TECH=Technology, ADM=Administration, ENV=Environment, OTHER=Other

Return a JSON array of objects with "word" and "domain". Ensure the word matches the input string exactly.

Words: {json.dumps(batch)}"""

        for attempt in range(MAX_RETRIES):
            try:
                parsed_items, tok_in, tok_out = call_gemini(api_key, prompt, output_schema=list[DomainOutput])
                total_in += tok_in
                total_out += tok_out

                if parsed_items:
                    all_results.extend(parsed_items)
                    if cache is not None:
                        for item in parsed_items:
                            w = item.get("word", "")
                            if w:
                                cache[w] = item.get("domain", "OTHER")
                        save_domain_cache(cache)
                        
                # Trigger UI callback update after successful batch write
                if callback:
                    callback()
                
                break
            except Exception as e:
                wait_time = 5 * (attempt + 1)
                st.warning(f"Domain Batch {idx + 1}: Error ({e}). Waiting {wait_time}s…")
                time.sleep(wait_time)

        if idx < len(batches) - 1:
            time.sleep(4)

    return all_results, total_in, total_out
