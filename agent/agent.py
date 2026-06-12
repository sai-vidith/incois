import os
import sys
import time
import json
import hashlib
import argparse
import traceback
import re
import queue
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from dotenv import load_dotenv

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

INBOX_DIR = os.path.join(ROOT_DIR, "report_pdfs")
DICTIONARIES_DIR = os.path.join(ROOT_DIR, "dictionaries")
STATE_FILE = os.path.join(ROOT_DIR, "agent_state.json")
HINDI_CACHE_FILE = os.path.join(ROOT_DIR, "hindi_cache.json")
REVIEW_QUEUE_FILE = os.path.join(ROOT_DIR, "review_queue.json")

load_dotenv(os.path.join(ROOT_DIR, ".env"), override=True)

# ━━━ Universal Deterministic Firewall ━━━
GENERIC_WORDS = {
    "women", "men", "workers", "worker", "people", "person", "number", 
    "data", "value", "year", "table", "report", "fig", "committee", "level", 
    "system", "figure", "appendix", "page", "chapter", "section", "document"
}
ROMAN_REGEX = re.compile(r"^(?=[mdclxvi])m*(c[md]|d?c*)(x[cl]|l?x*)(i[xv]|v?i*)$", re.IGNORECASE)

def is_generic_noise(word):
    """Deterministic exact-match firewall to safely drop noise without harming niche technical vocabulary."""
    word = str(word).strip().lower()
    if len(word) <= 1: return True
    if word in GENERIC_WORDS: return True
    if ROMAN_REGEX.match(word): return True
    return False

from core.progress import ProgressManager
from core.token_manager import TokenManager
from agent.llm_router import LLMRouter
from core.pdf_handler import get_candidate_words_for_pdf, load_spacy_model
from core.excel_handler import create_combined_dictionary
from core.term_quality import canonicalize_term, now_iso

# ━━━ Processing order: complete one org fully before moving to next ━━━
ORG_ORDER = ["IMD", "IITM", "NCESS", "NCPOR", "NIO", "NIOT", "DST"]
SKIP_ORGS = {"INCOIS"}  # Already completed

class Agent:
    def __init__(self):
        self.prog = ProgressManager()
        self.tokens = TokenManager()
        self.llm = LLMRouter()
        self.nlp = load_spacy_model()
        self.poll_interval = int(os.getenv("AGENT_POLL_INTERVAL", 30))
        self.batch_size = int(os.getenv("AGENT_BATCH_SIZE", 15))
        
        self.state = self._load_state()
        
        os.makedirs(INBOX_DIR, exist_ok=True)
        os.makedirs(DICTIONARIES_DIR, exist_ok=True)

    def _load_state(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
                
        return {
            "version": 4,
            "agent_started": datetime.now().isoformat(),
            "last_cycle": "",
            "cycle_count": 0,
            "paused": False,
            "paused_reason": None,
            "pdfs": {},
            "orgs": {}
        }

    def _save_state(self):
        self.state["last_cycle"] = datetime.now().isoformat()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)
        self.prog.update_status(self.state)

    def _detect_org(self, pdf_path: str, pdf_hash: str) -> str:
        filename = os.path.basename(pdf_path)
        known_orgs = ["INCOIS", "NIO", "IITM", "IMD", "NIOT", "NCPOR", "NCCR", "NCESS", "NCS", "CMLRE", "NCMRWF"]
        name_upper = filename.upper()
        for org in known_orgs:
            if org in name_upper:
                return org
        return "Unknown"

    def scan_inbox(self):
        pdfs_found = 0
        new_pdfs = 0
        
        for root, _, files in os.walk(INBOX_DIR):
            for f in files:
                if not f.lower().endswith('.pdf'):
                    continue
                    
                pdfs_found += 1
                pdf_path = os.path.join(root, f)
                
                with open(pdf_path, "rb") as file_obj:
                    pdf_bytes = file_obj.read()
                pdf_hash = hashlib.md5(pdf_bytes).hexdigest()
                rel_path = os.path.relpath(pdf_path, INBOX_DIR).replace("\\", "/")
                
                if pdf_hash not in self.state["pdfs"]:
                    rel_dir = os.path.relpath(root, INBOX_DIR)
                    if rel_dir != ".":
                        org = rel_dir.split(os.sep)[0].strip().upper()
                    else:
                        org = self._detect_org(pdf_path, pdf_hash)
                    
                    self.state["pdfs"][pdf_hash] = {
                        "file": rel_path,
                        "org": org,
                        "phase": "detected",
                        "words": 0,
                        "timestamp": datetime.now().isoformat()
                    }
                    self.state["orgs"].setdefault(org, {
                        "phase": "pending", "terms": 0, "nulls": 0, "pdfs_count": 0
                    })
                    self.state["orgs"][org]["pdfs_count"] += 1
                    if self.state["orgs"][org]["phase"] == "complete":
                        self.state["orgs"][org]["phase"] = "pending"
                    self._save_state()
                    new_pdfs += 1
                    self.prog.log(f"Detected: {f} -> {org}")
        
        return pdfs_found, new_pdfs

    def run_cycle(self):
        self.state["cycle_count"] += 1
        
        total_pdfs, new_pdfs = self.scan_inbox()
        if new_pdfs > 0:
            self.prog.log(f"Inbox: {total_pdfs} PDFs, {new_pdfs} new")
        
        # Process orgs in FIXED ORDER, one at a time, completing each fully
        for org_name in ORG_ORDER:
            if org_name in SKIP_ORGS:
                continue
            if org_name not in self.state["orgs"]:
                continue
            
            org_info = self.state["orgs"][org_name]
            if org_info.get("phase") == "complete":
                continue
            
            self.prog.log(f"=== Processing: {org_name} ===")
            try:
                self.process_org(org_name)
                self.prog.log(f"=== {org_name} COMPLETE ===")
            except Exception as e:
                self.prog.log(f"Error in {org_name}: {e}", "ERROR")
                traceback.print_exc()
                # Don't block — move to next org
                continue
        
        # Also process any extra orgs not in ORG_ORDER
        for org_name, org_info in list(self.state["orgs"].items()):
            if org_name in SKIP_ORGS or org_name in ORG_ORDER or org_name == "Unknown":
                continue
            if org_info.get("phase") == "complete":
                continue
            self.prog.log(f"=== Processing extra org: {org_name} ===")
            try:
                self.process_org(org_name)
            except Exception as e:
                self.prog.log(f"Error in {org_name}: {e}", "ERROR")

    def process_org(self, org_name: str):
        # ━━━━ Phase 1: NLP Extract (only un-extracted PDFs) ━━━━
        org_pdfs = [h for h, info in self.state["pdfs"].items() if info["org"] == org_name]
        needs_extraction = [h for h in org_pdfs if self.state["pdfs"][h]["phase"] == "detected"]
        
        if needs_extraction:
            self.state["orgs"][org_name]["phase"] = "extracting"
            self._save_state()
            
            for pdf_hash in needs_extraction:
                file_info = self.state["pdfs"][pdf_hash]
                rel_path = file_info["file"]
                pdf_path = os.path.join(INBOX_DIR, rel_path)
                
                if not os.path.exists(pdf_path):
                    self.prog.log(f"MISSING: {rel_path}", "WARNING")
                    file_info["phase"] = "missing"
                    self._save_state()
                    continue
                
                fname = os.path.basename(rel_path)
                self.prog.log(f"Extracting: {fname}...")
                    
                with open(pdf_path, "rb") as f:
                    pdf_bytes = f.read()
                    
                word_pages, cached = get_candidate_words_for_pdf(pdf_bytes, self.nlp)
                
                file_info["phase"] = "nlp_done"
                file_info["words"] = len(word_pages)
                self._save_state()
                
                status = "cached" if cached else "new"
                self.prog.log(f"  {fname}: {len(word_pages)} words ({status})")
        
        # ━━━━ Gather ALL words from extracted PDFs ━━━━
        global_words = set()
        source_mapping = {}
        variant_mapping = {}
        
        for pdf_hash in org_pdfs:
            file_info = self.state["pdfs"][pdf_hash]
            if file_info["phase"] not in ("nlp_done", "translated", "merged"):
                continue
                
            rel_path = file_info["file"]
            pdf_path = os.path.join(INBOX_DIR, rel_path)
            if not os.path.exists(pdf_path):
                continue
                
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()
            word_pages, _ = get_candidate_words_for_pdf(pdf_bytes, self.nlp)
            for w in word_pages:
                cw = canonicalize_term(w)
                if not cw:
                    continue
                global_words.add(cw)
                source_mapping.setdefault(cw, set()).add(os.path.basename(rel_path))
                variant_mapping.setdefault(cw, set()).add(w)
        
        # ━━━━ Pre-filter junk words ━━━━
        worth = [w for w in global_words if self.llm.is_worth_translating(w)]
        skipped = len(global_words) - len(worth)
        self.prog.log(f"{org_name}: {len(worth)} technical terms ({skipped} filtered out)")
        
        # ━━━━ Phase 2: Producer-Consumer Translation Pipeline ━━━━
        # Apply Global Semantic Shield locally before calculating LLM budget
        shielded_worth = []
        for w in worth:
            if not is_generic_noise(w):
                shielded_worth.append(w)
            else:
                self.llm._mark_rejected(w, "generic_noise")
                
        existing = self._load_existing_dict(org_name)
        new_words = sorted([w for w in shielded_worth if w not in existing and w not in self.llm.cache])
        
        if new_words:
            self.state["orgs"][org_name]["phase"] = "translating"
            self._save_state()
            self.prog.log(f"{org_name}: {len(new_words)} words to translate")
            
            import threading
            
            translation_queue = queue.Queue()
            writer_queue = queue.Queue()
            
            # Load existing Hindi cache directly here
            hindi_cache = {}
            if os.path.exists(HINDI_CACHE_FILE):
                try:
                    with open(HINDI_CACHE_FILE, "r", encoding="utf-8") as f:
                        hindi_cache = json.load(f)
                except Exception:
                    pass

            # --- Consumer 1: Google Translate Workers ---
            def google_translate_worker():
                while True:
                    item = translation_queue.get()
                    if item is None:
                        # Poison pill
                        writer_queue.put(None)
                        break
                        
                    w = item.get("word", "").lower().strip()
                    if not w:
                        translation_queue.task_done()
                        continue
                        
                    # Translate Word
                    if w in hindi_cache:
                        item["hindi_word"] = hindi_cache[w]
                    else:
                        hw = self.llm.google_translate(w, "en", "hi")
                        item["hindi_word"] = hw
                        hindi_cache[w] = hw
                        
                    # Translate Meaning
                    mean = item.get("meaning", "")
                    if mean:
                        item["hindi_meaning"] = self.llm.google_translate(mean, "en", "hi")
                        
                    writer_queue.put(item)
                    translation_queue.task_done()

            # Start 10-20 consumer threads
            num_consumers = 15
            consumers = []
            for _ in range(num_consumers):
                t = threading.Thread(target=google_translate_worker, daemon=True)
                t.start()
                consumers.append(t)

            # --- Writer Thread ---
            def cache_writer_worker():
                written_count = 0
                active_consumers_count = num_consumers
                while True:
                    item = writer_queue.get()
                    if item is None:
                        active_consumers_count -= 1
                        if active_consumers_count == 0:
                            break
                        continue
                        
                    w = item.get("word", "").lower().strip()
                    self.llm.cache[w] = item
                    written_count += 1
                    
                    if written_count % 10 == 0:
                        self.llm._save_cache(os.path.join(ROOT_DIR, "gemini_cache.json"), self.llm.cache)
                        # Avoid saving excel inside fast loop to prevent IO lockups
                        
                    writer_queue.task_done()

            writer_thread = threading.Thread(target=cache_writer_worker, daemon=True)
            writer_thread.start()

            review_items = []

            # --- Producer: Ollama ---
            batches = [new_words[i:i+self.batch_size] for i in range(0, len(new_words), self.batch_size)]
            
            for idx, batch in enumerate(batches):
                self.prog.log(f"{org_name}: Ollama Producer Batch {idx+1}/{len(batches)}...")
                try:
                    results, provider, _, _ = self.llm.translate_batch(batch)
                    if self.llm.last_review_items:
                        review_items.extend(self.llm.last_review_items)
                    
                    for item in results:
                        translation_queue.put(item)
                        
                    self.prog.log(f"  Batch {idx+1}: Queued {len(results)} valid terms via {provider}")
                except Exception as e:
                    self.prog.log(f"  Batch {idx+1} failed: {e}", "WARNING")
                
                # Intermediate full save occasionally
                if (idx + 1) % 10 == 0:
                    try:
                        with open(HINDI_CACHE_FILE, "w", encoding="utf-8") as f:
                            json.dump(hindi_cache, f, ensure_ascii=False, indent=2)
                        self._build_and_save_dict(org_name, worth, existing, source_mapping)
                    except:
                        pass
                
                self.state["orgs"][org_name]["batch_checkpoint"] = idx + 1
                self._save_state()

            if review_items:
                self._append_review_items(org_name, review_items, source_mapping, variant_mapping)

            # Wait for all queues to empty
            self.prog.log(f"Waiting for translation threads to finish remaining items...")
            
            # Send poison pills
            for _ in range(num_consumers):
                translation_queue.put(None)
                
            for t in consumers:
                t.join()
            writer_thread.join()

            # Finalize saves
            with open(HINDI_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(hindi_cache, f, ensure_ascii=False, indent=2)
            self.llm._save_cache(os.path.join(ROOT_DIR, "gemini_cache.json"), self.llm.cache)

        # ━━━━ Phase 3: Build Final Dict ━━━━
        self.state["orgs"][org_name]["phase"] = "building"
        self._save_state()
        
        final_list = self._build_and_save_dict(org_name, worth, existing, source_mapping)
        
        # ━━━━ Phase 4: Missing Words Filler ━━━━
        self.state["orgs"][org_name]["phase"] = "null_checking"
        self._save_state()
        
        pending = [item for item in final_list if 
            not item.get("hindi_word") or item.get("hindi_word") in ("", "nan") or
            not item.get("hindi_meaning") or item.get("hindi_meaning") in ("", "nan")]
        
        if pending:
            self.prog.log(f"{org_name}: Auto-filling {len(pending)} missing fields...")
            import concurrent.futures
            
            def fill_item(item):
                changed = False
                w = item.get("word", "").lower()
                m = item.get("meaning", "")
                
                if w and (not item.get("hindi_word") or item["hindi_word"] in ("", "nan")):
                    hw = self.llm.google_translate(w, "en", "hi")
                    item["hindi_word"] = hw
                    changed = True
                    
                if m and (not item.get("hindi_meaning") or item["hindi_meaning"] in ("", "nan", "__PENDING__")):
                    hm = self.llm.google_translate(m, "en", "hi")
                    item["hindi_meaning"] = hm
                    changed = True
                    
                return changed

            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
                futures = [executor.submit(fill_item, item) for item in pending]
                for future in concurrent.futures.as_completed(futures):
                    pass # just wait for all to complete
            
            # Re-save with fixes
            self.prog.log(f"{org_name}: Missing fields populated.")
            self._save_dict_list(org_name, final_list)
        
        # ━━━━ Mark Complete ━━━━
        nulls = sum(1 for item in final_list if 
            not item.get("meaning") or item.get("meaning") in ("", "nan"))
        
        self.state["orgs"][org_name]["phase"] = "complete"
        self.state["orgs"][org_name]["terms"] = len(final_list)
        self.state["orgs"][org_name]["nulls"] = nulls
        self._save_state()
        
        self.prog.log(f"{org_name}: DONE! {len(final_list)} terms, {nulls} missing meanings")

    # ━━━━━━━━━━━━ Dict Building ━━━━━━━━━━━━
    def _build_and_save_dict(self, org_name, worth_words, existing, source_mapping):
        final_dict = dict(existing)
        for w in worth_words:
            if w in self.llm.cache:
                item = dict(self.llm.cache[w])
                item["word"] = canonicalize_term(item.get("word", w))
                item["source_report"] = ", ".join(sorted(source_mapping.get(w, {"Unknown"})))
                final_dict[w] = item
        
        for w, item in final_dict.items():
            if w in self.llm.domain_cache:
                item["domain"] = self.llm.domain_cache[w]
            if not item.get("source_report") and w in source_mapping:
                item["source_report"] = ", ".join(sorted(source_mapping[w]))
        
        final_list = sorted(final_dict.values(), key=lambda x: str(x.get("word", "")).lower())
        self._save_dict_list(org_name, final_list)
        return final_list

    def _append_review_items(self, org_name, review_items, source_mapping, variant_mapping):
        existing = []
        if os.path.exists(REVIEW_QUEUE_FILE):
            try:
                with open(REVIEW_QUEUE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    if isinstance(raw, list):
                        existing = raw
            except Exception:
                existing = []

        seen = {f"{str(x.get('org', ''))}::{str(x.get('word', ''))}" for x in existing if isinstance(x, dict)}
        for item in review_items:
            word = canonicalize_term(item.get("word", ""))
            if not word:
                continue
            key = f"{org_name}::{word}"
            if key in seen:
                continue

            existing.append({
                "org": org_name,
                "word": word,
                "meaning": item.get("meaning", ""),
                "domain": item.get("domain", "OTHER"),
                "reason": item.get("reason", "needs_review"),
                "source_reports": sorted(source_mapping.get(word, [])),
                "variants": sorted(variant_mapping.get(word, [])),
                "updated_at": now_iso(),
            })
            seen.add(key)

        with open(REVIEW_QUEUE_FILE, "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)

    def _save_dict_list(self, org_name, final_list):
        dict_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
        excel_data = create_combined_dictionary(final_list)
        with open(dict_path, "wb") as f:
            f.write(excel_data)

    def _load_existing_dict(self, org_name: str):
        dict_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
        existing = {}
        if os.path.exists(dict_path):
            try:
                import pandas as pd
                df = pd.read_excel(dict_path, sheet_name="Master Dictionary").fillna("")
                cols = df.columns
                for _, row in df.iterrows():
                    word = str(row.get(cols[0], "")).strip()
                    if word and word != "nan":
                        canonical_word = canonicalize_term(word)
                        if not canonical_word:
                            continue
                        existing[canonical_word] = {
                            "word": canonical_word,
                            "hindi_word": str(row.get(cols[1], "")).strip() if len(cols) > 1 else "",
                            "meaning": str(row.get(cols[2], "")).strip() if len(cols) > 2 else "",
                            "hindi_meaning": str(row.get(cols[3], "")).strip() if len(cols) > 3 else "",
                            "domain": str(row.get(cols[4], "")).strip() if len(cols) > 4 else "OTHER",
                            "source_report": str(row.get(cols[5], "")).strip() if len(cols) > 5 else "",
                        }
            except Exception:
                pass
        return existing

    def print_status(self):
        print("\n" + "="*60)
        print("AGENT STATUS (v4 - Ollama + Google Translate)")
        print("="*60)
        print(f"Ollama: {'ONLINE' if self.llm.ollama_available else 'OFFLINE'}")
        print(f"Cache: {len(self.llm.cache)} translated, {len(self.llm.rejection_cache)} rejected")
        print(f"\nProcessing Order: {' -> '.join(ORG_ORDER)}")
        print(f"Skipping: {SKIP_ORGS}\n")
        
        for org in ORG_ORDER + [o for o in self.state.get("orgs", {}) if o not in ORG_ORDER]:
            info = self.state.get("orgs", {}).get(org, {})
            if not info:
                continue
            skip = " [SKIP]" if org in SKIP_ORGS else ""
            pdfs = sum(1 for p in self.state["pdfs"].values() if p["org"] == org)
            print(f"  {org}: {info.get('phase', '?')} | {info.get('terms', 0)} terms | {pdfs} PDFs{skip}")
        print()

    def run_daemon(self):
        self.prog.log("Agent v4 Started (Ollama + Google Translate - ZERO cloud tokens)")
        self.prog.log(f"Order: {' -> '.join(ORG_ORDER)}")
        self.prog.log(f"Skipping: {SKIP_ORGS}")
        
        while True:
            self.run_cycle()
            
            all_complete = all(
                self.state.get("orgs", {}).get(org, {}).get("phase") == "complete"
                for org in ORG_ORDER if org not in SKIP_ORGS and org in self.state.get("orgs", {})
            )
            if all_complete and self.state.get("orgs"):
                self.prog.log("ALL ORGANIZATIONS COMPLETE!")
                
            self.prog.log(f"Sleeping {self.poll_interval}s...")
            time.sleep(self.poll_interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reset-state", action="store_true")
    args = parser.parse_args()
    
    agent = Agent()
    
    if args.status:
        agent.print_status()
    elif args.reset_state:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
        print("State reset. Caches preserved.")
    elif args.once:
        agent.run_cycle()
    else:
        try:
            agent.run_daemon()
        except KeyboardInterrupt:
            print("\nShutting down cleanly...")
