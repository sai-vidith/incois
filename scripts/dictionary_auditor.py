import os
import sys
import re
import pandas as pd
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

DICTIONARIES_DIR = os.path.join(ROOT_DIR, "dictionaries")
AUDIT_LOG_FILE = os.path.join(ROOT_DIR, "audit_report.txt")

# ━━━ Universal Deterministic Firewall ━━━
GENERIC_WORDS = {
    "women", "men", "workers", "worker", "people", "person", "number", 
    "data", "value", "year", "table", "report", "fig", "committee", "level", 
    "system", "figure", "appendix", "page", "chapter", "section", "document"
}

ORG_SUBSTRINGS = [
    "news", "channel", " tv", "institute", "university", "department", 
    "ministry", "association", "bank", "academy", "college", "secretariat",
    "society", "council", "commission", "corporation", "committee", "bureau",
    "foundation", "fund", "network", "organization", "organisation",
    "programme", "television", "workshop", "symposium", "conference",
    "board", "tribunal", "parliament", "assembly", "court", "mission"
]

GEOPOLITICAL_ENTITIES = {
    "india", "usa", "uk", "china", "japan", "germany", "france", "australia",
    "canada", "russia", "brazil", "italy", "south korea", "spain", "mexico", 
    "indonesia", "netherlands", "saudi arabia", "turkey", "switzerland", "tajikistan",
    "taiwan", "poland", "sweden", "belgium", "thailand", "iran", "austria", "united states",
    "united kingdom", "united provinces", "egypt", "uganda", "nigeria", "kenya", "south africa",
    "sri lanka", "bangladesh", "pakistan", "nepal", "bhutan", "myanmar", "maldives",
    "afghanistan", "kerala", "tamil nadu", "karnataka", "andhra pradesh", "telangana",
    "maharashtra", "gujarat", "rajasthan", "punjab", "haryana", "uttar pradesh",
    "madhya pradesh", "bihar", "west bengal", "odisha", "jharkhand", "chhattisgarh",
    "assam", "meghalaya", "tripura", "mizoram", "manipur", "nagaland", "arunachal pradesh",
    "sikkim", "himachal pradesh", "uttarakhand", "goa", "hyderabad", "delhi", "mumbai",
    "chennai", "kolkata", "bengaluru", "bangalore", "pune", "ahmedabad", "jaipur", "surat",
    "lucknow", "kanpur", "nagpur", "indore", "thane", "bhopal", "trivandrum", "kochi",
    "visakhapatnam", "patna", "vadodara", "ghaziabad", "ludhiana", "agra", "nashik",
    "faridabad", "meerut", "rajkot", "kalyan", "vasai", "varanasi", "srinagar", "aurangabad",
    "dhanbad", "amritsar", "navi mumbai", "allahabad", "ranchi", "howrah", "coimbatore",
    "jabalpur", "gwalior", "vijayawada", "jodhpur", "madurai", "raipur", "kota", "guwahati",
    "chandigarh", "solapur", "hubli", "dharwad", "bareilly", "moradabad", "mysore",
    "gurgaon", "aligarh", "jalandhar", "tiruchirappalli", "bhubaneswar", "salem", "mira",
    "warangal", "thiruvananthapuram", "bhiwandi", "saharanpur", "guntur", "amravati",
    "bikaner", "noida", "jamshedpur", "bhilai", "cuttack", "firozabad", "bhavnagar",
    "dehradun", "durgapur", "asansol", "nanded", "kolhapur", "ajmer", "gulbarga",
    "jamnagar", "ujjain", "loni", "siliguri", "jhansi", "ulhasnagar", "nellore",
    "jammu", "sangli", "belgaum", "mangalore", "ambattur", "tirunelveli", "malegaon",
    "gaya", "jalgaon", "udaipur", "maheshtala"
}

ROMAN_REGEX = re.compile(r"^(?=[mdclxvi])m*(c[md]|d?c*)(x[cl]|l?x*)(i[xv]|v?i*)$", re.IGNORECASE)

def detect_violations(word, meaning):
    violations = []
    
    # 1. Null Meaning Checks
    if pd.isna(meaning):
         violations.append("Null/Empty meaning cell")
    else:
        m_str = str(meaning).strip().lower()
        if len(m_str) < 5:
            violations.append("Meaning too short (less than 5 letters)")
            
        junk_phrases = ["not found", "no definition", "could not find", "__pending__", "not a valid term"]
        for phrase in junk_phrases:
            if phrase in m_str:
                violations.append(f"Bad LLM Response ('{phrase}')")
                break

    # 2. General Term / Noise Checks
    word_str = str(word).strip().lower()
    
    if len(word_str) <= 1:
        violations.append("Gibberish (1 letter)")
        
    if word_str in GENERIC_WORDS:
        violations.append(f"Generic Stopword")
        
    if word_str in GEOPOLITICAL_ENTITIES:
        violations.append(f"Matched Country/City")
        
    if ROMAN_REGEX.match(word_str):
        violations.append(f"Matched Roman Numeral")
        
    for org in ORG_SUBSTRINGS:
        if org in word_str:
            violations.append(f"Organizational Noise ('{org}')")
            break
            
    return violations

def run_audit():
    print("====================================")
    print(" INCOIS Dictionary Passive Auditor")
    print("====================================")
    
    if not os.path.exists(DICTIONARIES_DIR):
        print("No dictionaries directory found.")
        return
        
    files = [f for f in os.listdir(DICTIONARIES_DIR) if f.endswith(".xlsx")]
    if not files:
        print("No Excel files found to audit.")
        return

    report_lines = [f"INCOIS Dictionary Audit Report - {datetime.now().isoformat()[:10]}", "="*60, ""]
    total_violations = 0
    
    for filename in files:
        filepath = os.path.join(DICTIONARIES_DIR, filename)
        print(f"Auditing [{filename}]...")
        
        try:
            df = pd.read_excel(filepath).fillna("")
            cols = df.columns
            if len(cols) < 3:
                report_lines.append(f"[{filename}] Warning: Not enough columns detected.")
                continue
                
            file_has_violations = False
            for i, row in df.iterrows():
                # pandas excel row numbers are 0-indexed data arrays, so Excel row is i + 2 (+1 for 0-index, +1 for header)
                excel_row_coord = i + 2   
                word = row.get(cols[0], "")
                meaning = row.get(cols[2], "")
                
                violations = detect_violations(word, meaning)
                if violations:
                    if not file_has_violations:
                        report_lines.append(f"[{filename}]\n" + "-"*50)
                        file_has_violations = True
                    
                    violations_str = " | ".join(violations)
                    report_lines.append(f"Row {excel_row_coord:>4} | Word: '{word}' -> {violations_str}")
                    total_violations += 1
            
            if file_has_violations:
                 report_lines.append("") # padding element
                 
        except Exception as e:
            print(f"Failed to read {filename}: {e}")
            
    # File Generation
    with open(AUDIT_LOG_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(report_lines))
        f.write(f"\n====================================\nAudit Complete: Detected {total_violations} total violations requiring human review.\n")

    print(f"\n[Success] Audit complete. Found {total_violations} violations flagged across {len(files)} dictionaries.")
    print(f"Open '{AUDIT_LOG_FILE}' to see exactly which row and cell is broken.")

if __name__ == "__main__":
    run_audit()
