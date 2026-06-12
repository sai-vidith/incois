import streamlit as st
import os
import sys
import hashlib
import threading
import time
import pandas as pd
import re
import shutil
from streamlit.runtime.scriptrunner import add_script_run_ctx

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# Import the new modularized handlers
from core.pdf_handler import load_spacy_model, extract_text_by_page, get_candidate_words_for_pdf
from ui.llm_handler import get_api_key, process_with_llm, load_gemini_cache, save_gemini_cache, GEMINI_MODEL, process_domain_only_with_llm, load_domain_cache, save_domain_cache
from core.excel_handler import create_combined_dictionary, DOMAIN_LEGEND

# Tab 2 specific imports
from langchain_ollama import OllamaLLM
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.vectorstores import Chroma
from dotenv import load_dotenv

load_dotenv(os.path.join(ROOT_DIR, ".env"), override=True)

# ━━━━━━━━━━━━━━━━  CONSTANTS  ━━━━━━━━━━━━━━━━
DICTIONARIES_DIR = os.path.join(ROOT_DIR, "dictionaries")
os.makedirs(DICTIONARIES_DIR, exist_ok=True)

# ━━━━━━━━━━━━━━━━  HELPER FUNCTIONS  ━━━━━━━━━━━━━━━━

def get_existing_orgs():
    """Scan the dictionaries/ folder and return a list of organization names that have saved dictionaries."""
    orgs = []
    if os.path.exists(DICTIONARIES_DIR):
        for f in os.listdir(DICTIONARIES_DIR):
            if f.endswith("_Dictionary.xlsx"):
                org = f.replace("_Dictionary.xlsx", "")
                orgs.append(org)
    return sorted(orgs)

def get_org_dict_path(org_name):
    """Get the file path for an organization's persistent dictionary."""
    safe_name = re.sub(r'[^\w\s\-]', '', org_name).strip()
    return os.path.join(DICTIONARIES_DIR, f"{safe_name}_Dictionary.xlsx")

def load_org_dictionary(org_name):
    """Load the organization's dictionary from disk into a DataFrame. Returns None if not found."""
    path = get_org_dict_path(org_name)
    if os.path.exists(path):
        try:
            df = pd.read_excel(path, sheet_name="Master Dictionary")
            return df.fillna("")
        except Exception:
            try:
                df = pd.read_excel(path)
                return df.fillna("")
            except Exception:
                return None
    return None

def save_org_dictionary(org_name, excel_bytes):
    """Save the generated Excel bytes to the organization's persistent dictionary file."""
    path = get_org_dict_path(org_name)
    with open(path, "wb") as f:
        f.write(excel_bytes)
    return path

def detect_org_name_from_pdf(pdf_bytes, api_key):
    """Uses Gemini Vision to extract the organization/subsidiary name from the first page of a PDF."""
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
        return name if len(name) <= 50 and len(name) > 1 else ""
    except Exception as e:
        print(f"Org detection error: {e}")
        return ""

def detect_org_name_from_glossary_filename(filename):
    """Try to extract org name from glossary filename like 'INCOIS Glossary.xlsx'."""
    name = os.path.splitext(filename)[0]
    for suffix in ["glossary", "dictionary", "terms", "master", "combined", "completed", "_"]:
        name = re.sub(rf'\s*{suffix}\s*', ' ', name, flags=re.IGNORECASE)
    # Remove trailing numbers in parens like "(2)"
    name = re.sub(r'\s*\(\d+\)\s*$', '', name)
    name = name.strip().strip('_').strip('-').strip()
    return name if len(name) > 1 else ""

def load_org_dict_as_records(org_name):
    """Load org dictionary from disk as a list of record dicts (for merging/updating)."""
    df = load_org_dictionary(org_name)
    if df is None:
        return {}
    
    records = {}
    cols = df.columns
    for _, row in df.iterrows():
        word = str(row.get(cols[0], "")).strip()
        if not word or word == "nan":
            continue
        
        hindi_word = str(row.get(cols[1], "")).strip() if len(cols) > 1 else ""
        meaning = str(row.get(cols[2], "")).strip() if len(cols) > 2 else ""
        hindi_meaning = str(row.get(cols[3], "")).strip() if len(cols) > 3 else ""
        domain = str(row.get(cols[4], "")).strip() if len(cols) > 4 else "OTHER"
        source_report = str(row.get(cols[5], "")).strip() if len(cols) > 5 else ""
        
        for field_val in [hindi_word, meaning, hindi_meaning, domain, source_report]:
            if field_val == "nan":
                field_val = ""
        
        hindi_word = "" if hindi_word == "nan" else hindi_word
        meaning = "" if meaning == "nan" else meaning
        hindi_meaning = "" if hindi_meaning == "nan" else hindi_meaning
        domain = "OTHER" if domain in ["nan", ""] else domain
        source_report = "" if source_report == "nan" else source_report
        
        w_lower = word.lower()
        records[w_lower] = {
            "word": word,
            "hindi_word": hindi_word,
            "meaning": meaning,
            "hindi_meaning": hindi_meaning,
            "domain": domain,
            "source_report": source_report
        }
    return records


# ━━━━━━━━━━━━━━━━  STREAMLIT UI  ━━━━━━━━━━━━━━━━

st.set_page_config(page_title="Master Tech Dictionary", page_icon="📚", layout="wide")

# ── Initialize Session State ──
if "detected_org_name" not in st.session_state:
    st.session_state["detected_org_name"] = ""
if "active_chat_file" not in st.session_state:
    st.session_state["active_chat_file"] = ""
if "vector_store" not in st.session_state:
    st.session_state["vector_store"] = None
if "chat_history" not in st.session_state:
    st.session_state["chat_history"] = []

# ── SIDEBAR: Organization Selection ──
existing_orgs = get_existing_orgs()

with st.sidebar:
    st.header("🏢 Organization")
    
    if existing_orgs:
        # Show existing orgs as a selectbox + option to add new
        org_options = existing_orgs + ["➕ New Organization (auto-detect from PDF)"]
        selected_org_option = st.selectbox(
            "Select Organization",
            org_options,
            index=0,
            help="Choose an existing organization or add a new one by uploading PDFs."
        )
        
        if selected_org_option == "➕ New Organization (auto-detect from PDF)":
            is_new_org = True
            detected_name = st.session_state.get("detected_org_name", "")
            if detected_name:
                st.success(f"🔍 Detected: **{detected_name}**")
            else:
                st.info("Upload PDFs in Tab 1 to auto-detect the new organization name.")
            
            company_name_override = st.text_input(
                "Or type the name manually",
                value="",
                placeholder="e.g. ISRO, DRDO...",
            )
            company_name = company_name_override.strip() if company_name_override.strip() else detected_name if detected_name else "Organization"
        else:
            is_new_org = False
            company_name = selected_org_option
    else:
        # No existing orgs — first time setup
        is_new_org = True
        detected_name = st.session_state.get("detected_org_name", "")
        if detected_name:
            st.success(f"🔍 Detected: **{detected_name}**")
        else:
            st.info("Upload PDFs in Tab 1 to auto-detect the organization name.")
        
        company_name_override = st.text_input(
            "Or type the name manually",
            value="",
            placeholder="e.g. INCOIS, ISRO, DRDO...",
        )
        company_name = company_name_override.strip() if company_name_override.strip() else detected_name if detected_name else "Organization"
    
    st.divider()
    
    # Show org dictionary status
    org_dict_path = get_org_dict_path(company_name)
    if os.path.exists(org_dict_path) and company_name != "Organization":
        file_size_mb = os.path.getsize(org_dict_path) / (1024 * 1024)
        st.success(f"📗 **{company_name}** dictionary found ({file_size_mb:.1f} MB)")
    elif company_name != "Organization":
        st.warning(f"📕 No dictionary yet for **{company_name}**")
    
    st.caption(f"Active: **{company_name}**")
    st.divider()
    st.markdown("**💡 How it works:**")
    st.markdown("- Select an existing org → instant dictionary search")
    st.markdown("- Upload PDFs → auto-detect & build new org dictionary")
    st.markdown("- Glossary upload is **optional**")
    st.markdown("- All dictionaries auto-saved to `dictionaries/`")

st.title(f"📚 {company_name} Master Dictionary & Local QA")
st.caption("Build combined dictionaries, search terms, OR Chat securely locally")

tab1, tab2, tab3, tab4 = st.tabs(["📖 Build Master Dictionary", "🔍 Dictionary Search", "💬 Document QA", "✨ Auto-Fill Missing Data"])

# ── TAB 1: BUILD DICTIONARY ──
with tab1:
    st.markdown("### Generate Combined Master Dictionary")
    
    # Check if org already has a dictionary — offer to extend it
    has_existing_dict = os.path.exists(get_org_dict_path(company_name)) and company_name != "Organization"
    
    if has_existing_dict:
        st.success(f"✅ **{company_name}** already has a saved dictionary. Upload new PDFs to extend it, or upload a new glossary to rebuild.")
        use_existing = st.checkbox(f"Use existing {company_name} dictionary as base (instead of uploading glossary)", value=True, key="use_existing_base")
    else:
        use_existing = False
    
    glossary_file = st.file_uploader(f"1) Upload {company_name} Glossary (Excel) — *Optional*", type=["xlsx"], key="glossary_ul")
    uploaded_files = st.file_uploader("2) Upload new PDFs for term extraction", type=["pdf"], accept_multiple_files=True, key="t1_pdf")
    
    st.write("---")
    st.info("💡 **Smart Extraction Enabled:** PDFs will be automatically analyzed. Standard text gets advanced markdown parsing, and scanned image pages automatically fall back to OCR. No checkboxes needed.")
    
    if st.button("🚀 Process & Build Dictionary", type="primary"):
        if not glossary_file and not uploaded_files and not use_existing:
            st.error("Please upload at least a Glossary Excel OR some PDF reports!")
            st.stop()
            
        api_key = get_api_key()
        if not api_key:
            st.stop()

        # ── Auto-detect organization name from uploads ──
        if not st.session_state.get("detected_org_name") and company_name == "Organization":
            detected = ""
            if glossary_file:
                detected = detect_org_name_from_glossary_filename(glossary_file.name)
            if not detected and uploaded_files:
                with st.spinner("🔍 Auto-detecting organization name from PDF..."):
                    detected = detect_org_name_from_pdf(uploaded_files[0].getvalue(), api_key)
            if detected:
                st.session_state["detected_org_name"] = detected
                st.toast(f"🏢 Detected Organization: **{detected}**", icon="✅")
                st.rerun()

        # Step 0: Load existing dictionary as base
        existing_terms_dict = {}
        total_glossary_rows = 0
        
        # Priority: 1) Use existing saved dictionary, 2) Use uploaded glossary, 3) Start from scratch
        if use_existing and has_existing_dict:
            with st.spinner(f"Loading existing {company_name} dictionary..."):
                existing_terms_dict = load_org_dict_as_records(company_name)
                total_glossary_rows = len(existing_terms_dict)
            st.success(f"✓ Loaded {total_glossary_rows} existing terms from {company_name} dictionary.")
        elif glossary_file:
            with st.spinner(f"Reading {company_name} Glossary..."):
                xls_dict = pd.read_excel(glossary_file, sheet_name=None)
                
                for sheet_name, df in xls_dict.items():
                    if df.empty or len(df.columns) == 0:
                        continue
                    
                    for _, row in df.iterrows():
                        word = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
                        if not word or word.lower() == "nan":
                            continue
                            
                        total_glossary_rows += 1
                            
                        hindi_word = str(row.iloc[1]).strip() if len(df.columns) > 1 and pd.notna(row.iloc[1]) else ""
                        meaning    = str(row.iloc[2]).strip() if len(df.columns) > 2 and pd.notna(row.iloc[2]) else ""
                        hindi_meaning = str(row.iloc[3]).strip() if len(df.columns) > 3 and pd.notna(row.iloc[3]) else ""
                        
                        if hindi_word.lower() == "nan": hindi_word = ""
                        if meaning.lower()    == "nan": meaning = ""
                        if hindi_meaning.lower()== "nan": hindi_meaning = ""
                        
                        w_lower = word.lower()
                        if w_lower not in existing_terms_dict:
                            existing_terms_dict[w_lower] = {
                                "word": word,
                                "hindi_word": hindi_word,
                                "meaning": meaning,
                                "hindi_meaning": hindi_meaning,
                                "domain": "OTHER",
                                "source_report": ""
                            }
                        else:
                            if not existing_terms_dict[w_lower]["hindi_word"] and hindi_word:
                               existing_terms_dict[w_lower]["hindi_word"] = hindi_word
                            if not existing_terms_dict[w_lower]["meaning"] and meaning:
                               existing_terms_dict[w_lower]["meaning"] = meaning
                            if not existing_terms_dict[w_lower]["hindi_meaning"] and hindi_meaning:
                               existing_terms_dict[w_lower]["hindi_meaning"] = hindi_meaning
            
            st.success(f"✓ Parsed {total_glossary_rows} total rows, found {len(existing_terms_dict)} UNIQUE words from Glossary.")
        else:
            st.info("ℹ️ No glossary or existing dictionary — building dictionary from scratch using PDFs only.")

        global_unique_words = set()
        source_mapping = {}
        
        # Step 1: Extract & Filter PDFs locally (if provided)
        if uploaded_files:
            nlp = load_spacy_model()
            nlp_cache_hits = 0
            step1_timing_rows = []
            
            with st.spinner(f"📖 Extracting text & running NLP filters on {len(uploaded_files)} PDFs …"):
                for file in uploaded_files:
                    pdf_bytes = file.getvalue()
                    start_time = time.perf_counter()
                    word_pages, nlp_cache_hit = get_candidate_words_for_pdf(pdf_bytes, nlp)
                    elapsed_sec = time.perf_counter() - start_time
                    if nlp_cache_hit:
                        nlp_cache_hits += 1
                    
                    pdf_name = os.path.splitext(file.name)[0]
                    
                    for w in word_pages.keys():
                        global_unique_words.add(w)
                        if w not in source_mapping:
                            source_mapping[w] = set()
                        source_mapping[w].add(pdf_name)
                    
                    step1_timing_rows.append({
                        "PDF": file.name,
                        "Step 1 Time (s)": round(elapsed_sec, 2),
                        "Source": "NLP cache" if nlp_cache_hit else "Fresh extract + NLP"
                    })
                    
            st.write(f"✓ Found {len(global_unique_words)} candidate words from PDFs.")
            if step1_timing_rows:
                total_step1_sec = sum(row["Step 1 Time (s)"] for row in step1_timing_rows)
                st.caption(f"⏱️ PDF Extraction time: {total_step1_sec:.2f}s")
                st.dataframe(step1_timing_rows, use_container_width=True, hide_index=True)
                
            # Background embeddings for Document QA
            def background_embed(files_dict):
                try:
                    embeddings = OllamaEmbeddings(model="nomic-embed-text")
                    for file_name, file_bytes in files_dict.items():
                        pdf_hash = hashlib.md5(file_bytes).hexdigest()
                        persist_dir = os.path.join(".chroma_cache", pdf_hash)
                        if not os.path.exists(persist_dir) or len(os.listdir(persist_dir)) == 0:
                            pages_text = extract_text_by_page(file_bytes)
                            text = "\n\n".join(pages_text.values())
                            text_splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=150)
                            chunks = text_splitter.split_text(text)
                            db = Chroma(persist_directory=persist_dir, embedding_function=embeddings)
                            for c in chunks:
                                db.add_texts([c])
                            if hasattr(db, "persist"):
                                db.persist()
                except Exception:
                    pass
            files_bytes_dict = {file.name: file.getvalue() for file in uploaded_files}
            bg_thread = threading.Thread(target=background_embed, args=(files_bytes_dict,))
            add_script_run_ctx(bg_thread)
            bg_thread.start()
            st.toast("⚡ Started local 'nomic-embed-text' embeddings in the background!", icon="🚀")

        # Step 2 & 3: Full Translation for NEW words
        cache = load_gemini_cache()
        domain_cache = load_domain_cache()
        
        # New words: in PDFs but NOT in existing dictionary
        new_pdf_words = [w for w in global_unique_words if w not in existing_terms_dict]
        words_to_translate = [w for w in new_pdf_words if w not in cache]
        words_to_translate = sorted(words_to_translate)
        
        if len(new_pdf_words) > 0:
            st.write(f"⚡ Found {len(new_pdf_words)} new words not in dictionary. Only translating {len(words_to_translate)} uncached words.")

        # Define a callback to live-build the output excel and offer a download button
        download_container = st.empty()
        
        def update_excel_live():
            with st.spinner("⏳ Compiling partial Excel..."):
                current_dictionary = list(existing_terms_dict.values())
                for ww in new_pdf_words:
                    if ww in cache:
                        tmp_item = dict(cache[ww])
                        tmp_item["source_report"] = ", ".join(sorted(list(source_mapping.get(ww, ["Unknown Report"]))))
                        current_dictionary.append(tmp_item)
                
                for current_item in current_dictionary:
                    w_key = current_item.get("word", "").lower()
                    if w_key in domain_cache:
                        current_item["domain"] = domain_cache[w_key]
                        
                current_dictionary = sorted(current_dictionary, key=lambda x: str(x.get("word", "")).lower())
                ex_data = create_combined_dictionary(current_dictionary)
                
                import base64
                b64 = base64.b64encode(ex_data).decode()
                href = f'''
                <a href="data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64,{b64}" 
                   download="{company_name}_Partial_Dictionary.xlsx" 
                   style="display: inline-block; padding: 0.5em 1em; color: white; background-color: #2E75B6; text-decoration: none; border-radius: 4px; font-weight: bold; margin: 10px 0;">
                   📥 Safe Download: Partial Dictionary (No interruptions!)
                </a>
                '''
                download_container.markdown(href, unsafe_allow_html=True)

        if words_to_translate:
            progress_bar = st.progress(0)
            status_text = st.empty()
            new_results, tok_in, tok_out = process_with_llm(
                words_to_translate, api_key, progress_bar, status_text, cache, callback=update_excel_live, company_name=company_name
            )
            status_text.text("✅ New Word Translation Complete!")
            st.info(f"**Tokens Used (Full Translation):** Input: {tok_in:,} | Output: {tok_out:,}")

        # Step 4: Add Domain for words needing domain
        glossary_words_needing_domain = []
        for w, item in existing_terms_dict.items():
            if w in domain_cache:
                item["domain"] = domain_cache[w]
            else:
                glossary_words_needing_domain.append(item["word"])
                
        if glossary_words_needing_domain:
            st.write(f"🌐 Fetching Domain only for {len(glossary_words_needing_domain)} words... (Token Optimized)")
            progress_bar_d = st.progress(0)
            status_text_d = st.empty()
            
            _, d_tok_in, d_tok_out = process_domain_only_with_llm(
                glossary_words_needing_domain, api_key, progress_bar_d, status_text_d, domain_cache, callback=update_excel_live
            )
            status_text_d.text("✅ Domain Fetching Complete!")
            st.info(f"**Tokens Used (Domains Only):** Input: {d_tok_in:,} | Output: {d_tok_out:,}")
            
            for w, item in existing_terms_dict.items():
                if w in domain_cache:
                    item["domain"] = domain_cache[w]

        # Combine Everything!
        final_dictionary_list = list(existing_terms_dict.values())
        for w in new_pdf_words:
            if w in cache:
                item = dict(cache[w])
                item["source_report"] = ", ".join(sorted(list(source_mapping.get(w, ["Unknown Report"]))))
                final_dictionary_list.append(item)
                
        # Fill source_report for base items
        for item in final_dictionary_list:
            w = item.get("word", "").lower()
            if "source_report" in item and item["source_report"] == "":
                if w in source_mapping:
                     item["source_report"] = ", ".join(sorted(list(source_mapping[w])))
                else:
                     item["source_report"] = ""
                     
        # Sort Alphabetically
        final_dictionary_list = sorted(final_dictionary_list, key=lambda x: str(x.get("word", "")).lower())
        
        # Generate Excel
        with st.spinner("📊 Building Combined Master Dictionary Excel …"):
            excel_data = create_combined_dictionary(final_dictionary_list)

        # ── AUTO-SAVE to persistent dictionary store ──
        if company_name != "Organization":
            saved_path = save_org_dictionary(company_name, excel_data)
            st.toast(f"💾 Auto-saved to: {os.path.basename(saved_path)}", icon="✅")

        st.success(f"🎉 **Dictionary Built Successfully! Total Terms: {len(final_dictionary_list)}**")
        st.download_button(
            label=f"📥 Download {company_name}_Combined_Dictionary.xlsx",
            data=excel_data,
            file_name=f"{company_name}_Combined_Dictionary.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

# ── TAB 2: DICTIONARY SEARCH ──
with tab2:
    st.markdown("### 🔍 Dictionary Search")
    
    # Auto-load the active org's dictionary from disk
    org_df = load_org_dictionary(company_name)
    
    if org_df is not None and company_name != "Organization":
        st.success(f"📗 Loaded **{company_name}** dictionary automatically ({len(org_df)} terms)")
        
        search_query = st.text_input("🔍 Search for a word, meaning, or domain:", value="", key="search_auto")
        
        if search_query:
            mask = pd.Series([False] * len(org_df))
            for col in org_df.columns:
                mask = mask | org_df[col].astype(str).str.contains(search_query, case=False, na=False)
            
            filtered_df = org_df[mask]
            st.success(f"Found {len(filtered_df)} matches!")
            st.dataframe(filtered_df, use_container_width=True, hide_index=True)
        else:
            st.dataframe(org_df, use_container_width=True, hide_index=True)
    else:
        st.info("No saved dictionary found for the active organization. Either select an existing org from the sidebar, or build one in Tab 1.")
        
        # Fallback: manual upload
        st.markdown("---")
        st.markdown("**Or upload a dictionary file manually:**")
        dict_file = st.file_uploader("Upload Combined Dictionary", type=["xlsx"], key="dict_ul")
        
        if dict_file:
            try:
                df = pd.read_excel(dict_file, sheet_name="Master Dictionary")
                df = df.fillna("")
                
                search_query = st.text_input("🔍 Search for a word, meaning, or domain:", value="", key="search_manual")
                
                if search_query:
                    mask = (
                        df["English Term"].astype(str).str.contains(search_query, case=False, na=False) |
                        df["Hindi Term (हिंदी शब्द)"].astype(str).str.contains(search_query, case=False, na=False) |
                        df["Definition (English)"].astype(str).str.contains(search_query, case=False, na=False) |
                        df["Domain Code"].astype(str).str.contains(search_query, case=False, na=False)
                    )
                    filtered_df = df[mask]
                    st.success(f"Found {len(filtered_df)} matches!")
                    st.dataframe(filtered_df, use_container_width=True, hide_index=True)
                else:
                    st.dataframe(df, use_container_width=True, hide_index=True)
                    
            except Exception as e:
                st.error(f"Error reading dictionary: {e}")

# ── TAB 3: LOCAL DOCUMENT QA ──
with tab3:
    uploaded_files_qa = st.file_uploader("Upload your PDFs for QA Chat", type=["pdf"], accept_multiple_files=True, key="t2_pdf")
    if uploaded_files_qa:
        uploaded_files = uploaded_files_qa
        st.markdown("### 💬 Local Document QA with Gemini (Token Optimized)")
        
        # User must pick which PDF to chat with
        options = ["-- All Reports Combined (Global KB) --"] + [f.name for f in uploaded_files]
        selected_file_name = st.selectbox("Select a report to chat with:", options)
        
        # We need state arrays tied to the specific file to prevent cross-contamination
        if "active_chat_file" not in st.session_state or st.session_state["active_chat_file"] != selected_file_name:
            st.session_state["active_chat_file"] = selected_file_name
            st.session_state["vector_store"] = None
            st.session_state["chat_history"] = []
            
        if st.button("🔄 Process Selected PDF for Chat", type="secondary", key="process_chat_btn"):
            with st.spinner("Preparing Document QA (Local RAG)..."):
                embeddings = OllamaEmbeddings(model="nomic-embed-text")
                if selected_file_name == "-- All Reports Combined (Global KB) --":
                    st.session_state["vector_store"] = "ALL"
                    st.session_state["chat_history"] = []
                    st.success("✅ Connected to all active background embeddings! Global Knowledge Base is ready.")
                else:
                    active_file = next(f for f in uploaded_files if f.name == selected_file_name)
                    pdf_bytes = active_file.getvalue()
                    
                    # Check for cached vector db
                    pdf_hash = hashlib.md5(pdf_bytes).hexdigest()
                    persist_dir = os.path.join(".chroma_cache", pdf_hash)
                    
                    if os.path.exists(persist_dir) and len(os.listdir(persist_dir)) > 0:
                        st.success("⚡ Found cached embeddings for this document! Loading instantly...")
                        vector_db = Chroma(persist_directory=persist_dir, embedding_function=embeddings)
                        st.session_state["vector_store"] = vector_db
                        st.session_state["chat_history"] = []
                    else:
                        st.warning("⚠️ Background embedding is still processing this file (or it hasn't started)! Please run extraction in Tab 1 first to embed it.")
                
        # Existing Chat Interface Elements
        if st.session_state["vector_store"] is not None:
            # Display chat history on rerun
            for message in st.session_state["chat_history"]:
                with st.chat_message(message["role"]):
                    st.markdown(message["content"])
                    
            if prompt_input := st.chat_input(f"Ask something about {selected_file_name}..."):
                st.session_state["chat_history"].append({"role": "user", "content": prompt_input})
                with st.chat_message("user"):
                    st.markdown(prompt_input)
                    
                with st.chat_message("assistant"):
                    with st.spinner("Thinking (Gemini 2.5 Flash - Lightning Fast!)..."):
                        api_key = get_api_key()
                        if not api_key:
                            st.stop()
                            
                        # Retrieve relevant documents manually
                        if st.session_state["vector_store"] == "ALL":
                            embeddings = OllamaEmbeddings(model="nomic-embed-text")
                            all_docs_with_scores = []
                            import glob
                            for d in glob.glob(".chroma_cache/*"):
                                vector_db = Chroma(persist_directory=d, embedding_function=embeddings)
                                docs = vector_db.similarity_search_with_score(prompt_input, k=3)
                                all_docs_with_scores.extend(docs)
                                
                            all_docs_with_scores.sort(key=lambda x: x[1])
                            best_docs = all_docs_with_scores[:5]
                            context_text = "\n\n".join([doc.page_content for doc, _ in best_docs])
                        else:
                            docs = st.session_state["vector_store"].similarity_search(prompt_input, k=4)
                            context_text = "\n\n".join([doc.page_content for doc in docs])
                            
                        from google import genai
                        client = genai.Client(api_key=api_key)
                        
                        prompt = f"""Use this context to answer the question: {context_text}\n\nQuestion: {prompt_input}"""
                        
                        response = client.models.generate_content(
                            model=GEMINI_MODEL,
                            contents=prompt
                        )
                        st.markdown(response.text)
                        st.session_state["chat_history"].append({"role": "assistant", "content": response.text})

# ── TAB 4: AUTO-FILL MISSING DATA ──
with tab4:
    st.markdown("### ✨ Auto-Fill Missing Meanings & Translations")
    
    # Auto-load existing org dictionary if available
    has_org_dict = os.path.exists(get_org_dict_path(company_name)) and company_name != "Organization"
    
    if has_org_dict:
        st.success(f"📗 **{company_name}** dictionary detected. Click below to auto-fill any missing data in it directly.")
        use_org_dict = st.checkbox(f"Use saved {company_name} dictionary", value=True, key="use_org_dict_fix")
    else:
        use_org_dict = False
        st.info("Upload your Excel Dictionary. The app will find rows missing data and use the LLM to complete them.")
    
    fix_file = st.file_uploader("Upload Excel Dictionary to Fix (or leave blank to use saved dictionary)", type=["xlsx"], key="fix_ul")
    
    if st.button("🪄 Auto-Fill Missing Data", type="primary"):
        api_key = get_api_key()
        if not api_key:
            st.stop()
        
        # Determine which file to use
        if fix_file:
            source_label = fix_file.name
        elif use_org_dict and has_org_dict:
            source_label = f"{company_name} saved dictionary"
        else:
            st.error("Please upload an Excel dictionary or select an existing org with a saved dictionary!")
            st.stop()
            
        with st.spinner(f"Analyzing dictionary data from {source_label}..."):
            try:
                if fix_file:
                    try:
                        df_fix = pd.read_excel(fix_file, sheet_name="Master Dictionary")
                    except Exception:
                        df_fix = pd.read_excel(fix_file)
                else:
                    df_fix = pd.read_excel(get_org_dict_path(company_name), sheet_name="Master Dictionary")
            except Exception as e:
                st.error(f"Cannot read file: {e}")
                st.stop()
            
            records = []
            words_to_fix = set()
            
            cols = df_fix.columns
            for _, row in df_fix.iterrows():
                eng = str(row.get(cols[0], "")).strip()
                if not eng or eng == "nan": continue
                
                hin = str(row.get(cols[1], "")).strip() if len(cols) > 1 else ""
                eng_def = str(row.get(cols[2], "")).strip() if len(cols) > 2 else ""
                hin_def = str(row.get(cols[3], "")).strip() if len(cols) > 3 else ""
                dom = str(row.get(cols[4], "")).strip() if len(cols) > 4 else ""
                
                hin = "" if hin == "nan" else hin
                eng_def = "" if eng_def == "nan" else eng_def
                hin_def = "" if hin_def == "nan" else hin_def
                dom = "OTHER" if dom in ["nan", "", "OTHER"] else dom
                
                rec = {"word": eng, "hindi_word": hin, "meaning": eng_def, "hindi_meaning": hin_def, "domain": dom}
                records.append(rec)
                
                if not hin or not eng_def or not hin_def or dom == "OTHER":
                    words_to_fix.add(eng)
                    
        if not words_to_fix:
            st.success("✅ Your dictionary is already 100% complete! No missing data found.")
            st.stop()
            
        st.warning(f"Found {len(words_to_fix)} words with missing columns. Querying LLM on high-speed optimized settings...")
        
        words_list = list(words_to_fix)
        progress_bar = st.progress(0)
        status_text = st.empty()
        
        cache = load_gemini_cache()
        domain_cache = load_domain_cache()
        
        new_results, tok_in, tok_out = process_with_llm(words_list, api_key, progress_bar, status_text, cache, is_auto_fill=True, company_name=company_name)
        
        llm_results_dict = {item['word'].lower(): item for item in new_results}
        
        for rec in records:
            w_lower = rec['word'].lower()
            if w_lower in llm_results_dict:
                new_data = llm_results_dict[w_lower]
                
                if not rec['hindi_word'] and new_data.get('hindi_word'):
                    rec['hindi_word'] = new_data['hindi_word']
                if not rec['meaning'] and new_data.get('meaning'):
                    rec['meaning'] = new_data['meaning']
                if not rec['hindi_meaning'] and new_data.get('hindi_meaning'):
                    rec['hindi_meaning'] = new_data['hindi_meaning']
                if rec['domain'] == "OTHER" and new_data.get('domain'):
                    rec['domain'] = new_data['domain']
                    domain_cache[w_lower] = new_data['domain']

        save_domain_cache(domain_cache)
        
        status_text.text("✅ Missing Data Auto-Filled!")
        st.info(f"**Tokens Used to fix {len(words_to_fix)} words:** Input: {tok_in:,} | Output: {tok_out:,}")
        
        with st.spinner("📊 Rebuilding 100% Complete Master Dictionary Excel …"):
            excel_data = create_combined_dictionary(records)

        # ── AUTO-SAVE back to persistent dictionary ──
        if company_name != "Organization":
            saved_path = save_org_dictionary(company_name, excel_data)
            st.toast(f"💾 Auto-saved completed dictionary to: {os.path.basename(saved_path)}", icon="✅")

        st.success(f"🎉 **Dictionary Missing Fields Filled Successfully!**")
        st.download_button(
            label=f"📥 Download {company_name}_Completed_Dictionary.xlsx",
            data=excel_data,
            file_name=f"{company_name}_Completed_Dictionary.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
