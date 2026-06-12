import fitz  # PyMuPDF
import spacy
import os
import sys
import json
import hashlib

# Streamlit is optional — allows headless use from pipeline.py
try:
    import streamlit as st
    HAS_STREAMLIT = True
except ImportError:
    HAS_STREAMLIT = False
import time

try:
    import pymupdf4llm
    HAS_PYMUPDF4LLM = True
except ImportError:
    HAS_PYMUPDF4LLM = False

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

NLP_CACHE_DIR = os.path.join(ROOT_DIR, ".nlp_cache")
USE_OCR = False  # Set to True to enable Gemini auto-OCR for scanned images

# Use st.cache_resource only when Streamlit is available
def load_spacy_model():
    nlp = spacy.load("en_core_web_sm")
    nlp.max_length = 20_000_000
    return nlp

if HAS_STREAMLIT:
    load_spacy_model = st.cache_resource(load_spacy_model)

def extract_text_by_page(pdf_bytes):
    """Returns dict {page_number: text} (1-indexed). Uses smart markdown parsing and automatic OCR fallback."""
    pdf_hash = hashlib.md5(pdf_bytes).hexdigest()
    ocr_cache_dir = os.path.join(ROOT_DIR, ".ocr_cache")
    cache_path = os.path.join(ocr_cache_dir, f"{pdf_hash}_autoparse.json")
    
    os.makedirs(ocr_cache_dir, exist_ok=True)
    doc = fitz.open("pdf", pdf_bytes)
    total_pages = len(doc)
    
    # Check if COMPLETE cache exists (must match total page count)
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if len(cached) >= total_pages:
                doc.close()
                return {int(k): v for k, v in cached.items()}
        except Exception:
            pass
    
    # Load partial cache if it exists (resume from where we left off)
    pages = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                pages = {int(k): v for k, v in json.load(f).items()}
        except Exception:
            pass
    
    requires_ocr = False
    api_key_fetched = False
    api_key = None
    
    for i, page in enumerate(doc):
        page_num = i + 1
        
        # Skip pages already in cache
        if page_num in pages and len(pages[page_num]) > 0:
            continue
            
        raw_text = page.get_text("text").strip()
        image_list = page.get_images(full=True)
        
        text = ""
        # Automatic OCR fallback if page is likely scanned image
        if USE_OCR and len(raw_text) < 20 and len(image_list) > 0:
            if not requires_ocr:
                if HAS_STREAMLIT:
                    st.toast(f"Scanned pages detected! Running automatic Gemini Vision OCR...", icon="A")
                else:
                    print(f"Scanned pages detected! Running automatic Gemini Vision OCR...")
                requires_ocr = True
                
            if not api_key_fetched:
                try:
                    from ui.llm_handler import get_api_key
                    api_key = get_api_key()
                except ImportError:
                    pass
                api_key_fetched = True
                
            ocr_text = ""
            if api_key:
                from google import genai
                from google.genai import types
                client = genai.Client(api_key=api_key)
                pix = page.get_pixmap(dpi=150)
                img_bytes = pix.tobytes("png")
                
                for attempt in range(4):
                    try:
                        response = client.models.generate_content(
                            model="gemini-2.5-flash",
                            contents=[
                                "Extract all the readable text from this scanned document page exactly as it appears. If there is absolutely no text, return an empty string.",
                                types.Part.from_bytes(data=img_bytes, mime_type="image/png")
                            ]
                        )
                        ocr_text = response.text if response.text else ""
                        time.sleep(4.0)
                        break
                    except Exception as e:
                        print(f"OCR Error page {page_num} (Attempt {attempt+1}/4): {e}")
                        time.sleep(10)
                
                if page_num % 5 == 0 or page_num == total_pages:
                    if HAS_STREAMLIT:
                        st.toast(f"Auto-OCR Progress: {page_num} / {total_pages} pages...")
                    else:
                        print(f"Auto-OCR Progress: {page_num} / {total_pages} pages...")
            
            text = raw_text + "\n" + ocr_text.strip()
        else:
            # Use Advanced Markdown parsing if the page already has text and library is installed
            if HAS_PYMUPDF4LLM:
                try:
                    text = pymupdf4llm.to_markdown(doc, pages=[i])
                except Exception:
                    text = raw_text
            else:
                text = raw_text
                    
        pages[page_num] = text
        
        # Save after every page so progress is never lost
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({str(k): v for k, v in pages.items()}, f, ensure_ascii=False)
        except Exception:
            pass
            
    doc.close()
    return pages

def load_nlp_cache(pdf_hash):
    os.makedirs(NLP_CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(NLP_CACHE_DIR, f"{pdf_hash}.json")
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {k: set(v) for k, v in raw.items()}
    except Exception:
        return None

def save_nlp_cache(pdf_hash, word_pages):
    os.makedirs(NLP_CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(NLP_CACHE_DIR, f"{pdf_hash}.json")
    try:
        serializable = {k: sorted(list(v)) for k, v in word_pages.items()}
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(serializable, f, ensure_ascii=False)
    except Exception:
        pass

def get_candidate_words_for_pdf(pdf_bytes, nlp):
    pdf_hash = hashlib.md5(pdf_bytes).hexdigest()
    # Cache key for automatic parsing
    cache_key = f"{pdf_hash}_autoparse"
    
    cached_word_pages = load_nlp_cache(cache_key)
    if cached_word_pages is not None:
        return cached_word_pages, True
        
    # Check backwards compatibility for the old cache name so we don't re-run unnecessarily 
    old_cache_key = f"{pdf_hash}_ocr0"
    old_cached_word_pages = load_nlp_cache(old_cache_key)
    if old_cached_word_pages is not None:
        # Save old cache as new cache so it loads instantly next time
        save_nlp_cache(cache_key, old_cached_word_pages)
        return old_cached_word_pages, True

    pages_text = extract_text_by_page(pdf_bytes)
    word_pages = spacy_filter(pages_text, nlp)
    save_nlp_cache(cache_key, word_pages)
    return word_pages, False

def spacy_filter(pages_text, nlp):
    """
    Uses spaCy to keep only NOUN / PROPN, remove person names, lemmatize variants.
    Returns:
      word_pages  --  dict { lemma(lower): set_of_page_numbers }
    """
    full_text = "\n".join(pages_text.values())
    full_doc = nlp(full_text)

    person_names = set()
    for ent in full_doc.ents:
        # PERSON: People, NORP: Nationalities/Religious groups
        # GPE: Countries, cities, states. ORG: Companies, agencies, institutions (e.g. news channels)
        if ent.label_ in ("PERSON", "NORP", "GPE", "ORG"):
            for tok in ent:
                person_names.add(tok.text.lower())
                person_names.add(tok.lemma_.lower())

    word_pages = {}
    for page_num, text in pages_text.items():
        page_doc = nlp(text)
        
        # 1. Extract single technical nouns
        for token in page_doc:
            if not token.is_alpha or token.is_stop or len(token.text) < 2 or token.pos_ not in ("NOUN", "PROPN"):
                continue

            w = token.lemma_.lower()
            if w in person_names:
                continue
            word_pages.setdefault(w, set()).add(page_num)
            
        # 2. Extract multi-word technical concepts (noun chunks)
        for chunk in page_doc.noun_chunks:
            # clean up noise tokens (e.g. leading determiners like "a", "the")
            cleaned_tokens = [t.text.lower() for t in chunk if not t.is_stop and t.is_alpha and t.text.lower() not in person_names]
            if len(cleaned_tokens) > 1: # Only multi-word concepts
                phrase = " ".join(cleaned_tokens)
                if len(phrase) > 3:
                    word_pages.setdefault(phrase, set()).add(page_num)

    return word_pages
