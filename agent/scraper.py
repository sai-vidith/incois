"""
scraper.py — Annual Report Downloader for MoES Organizations

Usage:
    python scraper.py                  # Download all available reports
    python scraper.py --org NIO        # Download reports for specific org
    python scraper.py --list           # List available orgs and status
"""

import os
import re
import sys
import json
import time
import hashlib
import argparse
import requests
from urllib.parse import urljoin
from pathlib import Path

# Fix Windows console encoding for emojis
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ━━━━━━━━━━━━  CONFIGURATION  ━━━━━━━━━━━━

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INBOX_DIR = os.path.join(ROOT_DIR, "report_pdfs")
SCRAPER_STATE_FILE = os.path.join(ROOT_DIR, ".scraper_state.json")

# Known direct PDF links per organization (curated from web research)
ORG_REPORT_SOURCES = {
    "NIO": {
        "full_name": "National Institute of Oceanography (CSIR)",
        "reports": {
            "NIO_AR_2024-25": "https://www.nio.res.in/files/view/4de3a58d9277729",
            "NIO_AR_2023-24": "https://www.nio.res.in/files/view/a080a5bb026246f",
            "NIO_AR_2022-23": "https://www.nio.res.in/files/view/bed316c3e2dce61",
            "NIO_AR_2021-22": "https://www.nio.res.in/files/view/c20438e703c4abb",
            "NIO_AR_2020-21": "https://www.nio.res.in/files/view/2a21a8891b197a9",
            "NIO_AR_2019-20": "https://www.nio.res.in/files/view/c3ac1229c7b560e",
            "NIO_AR_2018-19": "https://www.nio.res.in/files/view/1112ec98887a523",
            "NIO_AR_2017-18": "https://www.nio.res.in/files/view/28f340d51e40e6b",
        }
    },
    "IITM": {
        "full_name": "Indian Institute of Tropical Meteorology",
        "reports_page": "https://www.tropmet.res.in/Annual%20Reports-201-Page",
        "reports": {}  # Will be scraped from page
    },
    "NCPOR": {
        "full_name": "National Centre for Polar and Ocean Research",
        "reports_page": "https://ncpor.res.in/annualreports",
        "reports": {}
    },
    "IMD": {
        "full_name": "India Meteorological Department",
        "reports_page": "https://www.imd.gov.in",
        "reports": {}
    },
    "NIOT": {
        "full_name": "National Institute of Ocean Technology",
        "reports_page": "https://www.niot.res.in",
        "reports": {}
    },
    "NCCR": {
        "full_name": "National Centre for Coastal Research",
        "reports_page": "https://www.nccr.gov.in",
        "reports": {}
    },
    "NCESS": {
        "full_name": "National Centre for Earth Science Studies",
        "reports_page": "https://ncess.gov.in",
        "reports": {}
    },
    "NCS": {
        "full_name": "National Centre for Seismology",
        "note": "NCS reports are part of MoES Annual Report — no standalone report",
        "reports_page": "https://seismo.gov.in",
        "reports": {}
    },
    "CMLRE": {
        "full_name": "Centre for Marine Living Resources and Ecology",
        "reports_page": "https://cmlre.gov.in",
        "reports": {}
    },
    "NCMRWF": {
        "full_name": "National Centre for Medium Range Weather Forecasting",
        "reports_page": "https://www.ncmrwf.gov.in",
        "reports": {}
    },
}


def load_state():
    if os.path.exists(SCRAPER_STATE_FILE):
        try:
            with open(SCRAPER_STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"downloaded": {}}


def save_state(state):
    with open(SCRAPER_STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def download_pdf(url, save_path, timeout=120):
    """Download a PDF from URL with progress display."""
    print(f"  📥 Downloading: {os.path.basename(save_path)}")
    print(f"     URL: {url}")
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    
    try:
        response = requests.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=True)
        response.raise_for_status()
        
        # Check if it's actually a PDF
        content_type = response.headers.get('content-type', '')
        total_size = int(response.headers.get('content-length', 0))
        
        if total_size > 0:
            print(f"     Size: {total_size / (1024*1024):.1f} MB")
        
        downloaded = 0
        with open(save_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        pct = downloaded / total_size * 100
                        mb = downloaded / (1024*1024)
                        print(f"\r     Progress: {mb:.1f} MB ({pct:.0f}%)", end="", flush=True)
        
        print(f"\n  ✅ Saved: {save_path}")
        
        # Verify it's a valid PDF
        with open(save_path, 'rb') as f:
            header = f.read(5)
        if header != b'%PDF-':
            print(f"  ⚠️  Warning: File may not be a valid PDF (header: {header})")
            # It could be an HTML redirect page — keep it and let the user verify
        
        return True
        
    except requests.exceptions.Timeout:
        print(f"\n  ❌ Timeout after {timeout}s — server too slow. Try manual download.")
        return False
    except requests.exceptions.ConnectionError:
        print(f"\n  ❌ Connection failed — server may be blocking automated access.")
        return False
    except Exception as e:
        print(f"\n  ❌ Error: {e}")
        return False


def scrape_iitm_reports():
    """Try to scrape IITM annual report page for PDF links."""
    print("  🔍 Scraping IITM annual reports page...")
    try:
        url = "https://www.tropmet.res.in/Annual%20Reports-201-Page"
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        
        # Find PDF links in the HTML
        pdf_links = re.findall(r'href=["\']([^"\']*\.pdf[^"\']*)["\']', resp.text, re.IGNORECASE)
        annual_links = [l for l in pdf_links if 'annual' in l.lower() or 'ar' in l.lower() or re.search(r'\d{4}', l)]
        
        reports = {}
        for link in annual_links:
            full_url = urljoin("https://www.tropmet.res.in/", link)
            # Extract year from filename
            year_match = re.search(r'(\d{4}[-_]\d{2,4})', link)
            if year_match:
                year = year_match.group(1)
                name = f"IITM_AR_{year}"
            else:
                name = f"IITM_report_{hashlib.md5(link.encode()).hexdigest()[:8]}"
            reports[name] = full_url
        
        if reports:
            print(f"  ✅ Found {len(reports)} IITM report links")
        else:
            print(f"  ⚠️  No PDF links found on IITM page. May need manual download.")
        return reports
    except Exception as e:
        print(f"  ❌ IITM scraping failed: {e}")
        return {}


def download_org_reports(org_code, max_reports=3):
    """Download annual reports for a specific organization."""
    os.makedirs(INBOX_DIR, exist_ok=True)
    state = load_state()
    
    if org_code not in ORG_REPORT_SOURCES:
        print(f"❌ Unknown org: {org_code}. Available: {', '.join(ORG_REPORT_SOURCES.keys())}")
        return
    
    org = ORG_REPORT_SOURCES[org_code]
    reports = dict(org.get("reports", {}))
    
    # Try dynamic scraping for orgs without hardcoded links
    if not reports and org_code == "IITM":
        reports = scrape_iitm_reports()
    
    if not reports:
        print(f"\n⚠️  No direct PDF links available for {org_code} ({org['full_name']})")
        if "note" in org:
            print(f"   Note: {org['note']}")
        print(f"   Please manually download reports from: {org.get('reports_page', 'N/A')}")
        print(f"   Save PDFs to: {INBOX_DIR}")
        return
    
    print(f"\n{'='*60}")
    print(f"📂 {org_code} — {org['full_name']}")
    print(f"   Available reports: {len(reports)}")
    print(f"   Downloading latest {max_reports}")
    print(f"{'='*60}")
    
    # Sort by year (latest first) and limit
    sorted_reports = sorted(reports.items(), key=lambda x: x[0], reverse=True)[:max_reports]
    
    for name, url in sorted_reports:
        save_path = os.path.join(INBOX_DIR, f"{name}.pdf")
        
        # Skip if already downloaded
        if name in state.get("downloaded", {}) and os.path.exists(save_path):
            print(f"  ⏩ Already downloaded: {name}.pdf")
            continue
        
        success = download_pdf(url, save_path)
        if success:
            state.setdefault("downloaded", {})[name] = {
                "url": url,
                "path": save_path,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "org": org_code
            }
            save_state(state)
        
        time.sleep(2)  # Be polite to servers


def list_orgs():
    """Print status of all organizations."""
    state = load_state()
    downloaded_by_org = {}
    for name, info in state.get("downloaded", {}).items():
        org = info.get("org", "Unknown")
        downloaded_by_org.setdefault(org, []).append(name)
    
    print("\n" + "="*70)
    print("📊 Organization Annual Report Status")
    print("="*70)
    
    for code, org in ORG_REPORT_SOURCES.items():
        n_available = len(org.get("reports", {}))
        n_downloaded = len(downloaded_by_org.get(code, []))
        status = "✅" if n_downloaded > 0 else ("🟡" if n_available > 0 else "❌")
        
        print(f"  {status} {code:8s} | {org['full_name'][:45]:45s} | {n_downloaded}/{n_available} reports")
        if "note" in org:
            print(f"           | ℹ️  {org['note']}")
    
    # Check inbox for manually dropped files
    if os.path.exists(INBOX_DIR):
        manual_pdfs = [f for f in os.listdir(INBOX_DIR) if f.endswith('.pdf') and f not in [f"{n}.pdf" for n in state.get("downloaded", {})]]
        if manual_pdfs:
            print(f"\n  📁 Manually added PDFs in inbox/:")
            for f in manual_pdfs:
                size_mb = os.path.getsize(os.path.join(INBOX_DIR, f)) / (1024*1024)
                print(f"     📄 {f} ({size_mb:.1f} MB)")
    
    print()


def main():
    parser = argparse.ArgumentParser(description="Download annual reports for MoES organizations")
    parser.add_argument("--org", type=str, help="Specific org code (e.g., NIO, IITM)")
    parser.add_argument("--list", action="store_true", help="List all orgs and download status")
    parser.add_argument("--max", type=int, default=3, help="Max reports per org (default: 3)")
    parser.add_argument("--all", action="store_true", help="Download for all orgs with available links")
    args = parser.parse_args()
    
    if args.list:
        list_orgs()
        return
    
    if args.org:
        download_org_reports(args.org.upper(), max_reports=args.max)
    elif args.all:
        for code in ORG_REPORT_SOURCES:
            if ORG_REPORT_SOURCES[code].get("reports"):
                download_org_reports(code, max_reports=args.max)
    else:
        # Default: download NIO reports (the only org with confirmed links)
        print("🚀 Starting annual report download...")
        print("   (Use --all to download all, --org CODE for specific org, --list to check status)")
        download_org_reports("NIO", max_reports=args.max)
        
        # Show what other orgs need
        print("\n" + "="*60)
        print("📋 MANUAL DOWNLOAD NEEDED for these organizations:")
        print("   Drop PDFs into: " + INBOX_DIR)
        print("="*60)
        for code, org in ORG_REPORT_SOURCES.items():
            if not org.get("reports") and code != "NIO":
                page = org.get("reports_page", "N/A")
                print(f"  • {code:8s} — {org['full_name']}")
                print(f"    Download from: {page}")
        print()


if __name__ == "__main__":
    main()
