import io
import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

DOMAIN_LEGEND = {
    "OS": "Ocean Science",
    "MET": "Meteorology & Climate",
    "GEO": "Geoscience & Seismology",
    "TECH": "Technology & Instruments",
    "ADM": "Administration & Policy",
    "ENV": "Environment & Ecology",
    "OTHER": "Other Technical Terms",
}

def create_combined_dictionary(terms_list):
    """
    terms_list is a list of dictionaries:
    [
        {"word": "...", "hindi_word": "...", "meaning": "...", "hindi_meaning": "...", "domain": "..."}
    ]
    """
    wb = openpyxl.Workbook()
    
    if wb.active:
        ws = wb.active
        ws.title = "Master Dictionary"
    else:
        ws = wb.create_sheet("Master Dictionary")

    # Styles
    hdr_font = Font(name="Calibri", bold=True, size=12, color="FFFFFF")
    hdr_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    hdr_align = Alignment(horizontal="center", vertical="center", wrap_text=True)

    word_font = Font(name="Calibri", size=10)
    hindi_font = Font(name="Mangal", size=10)
    meaning_font = Font(name="Calibri", size=10)
    hindi_meaning_font = Font(name="Mangal", size=10)
    wrap = Alignment(vertical="top", wrap_text=True)
    thin = Border(left=Side(style="thin"), right=Side(style="thin"), top=Side(style="thin"), bottom=Side(style="thin"))

    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 55
    ws.column_dimensions["D"].width = 55
    ws.column_dimensions["E"].width = 15
    ws.column_dimensions["F"].width = 25

    # Header
    headers = ["English Term", "Hindi Term (हिंदी शब्द)", "Definition (English)", "Definition (परिभाषा)", "Domain Code", "Source Report"]
    for col, title in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=title)
        c.font = hdr_font
        c.fill = hdr_fill
        c.alignment = hdr_align
        c.border = thin

    sorted_results = sorted(terms_list, key=lambda x: str(x.get("word", "")).lower())
    for i, item in enumerate(sorted_results):
        row = i + 2
        meaning = item.get("meaning", "")
        hindi_meaning = item.get("hindi_meaning", "")

        ca = ws.cell(row=row, column=1, value=str(item.get("word", "") or ""))
        ca.font = word_font
        ca.alignment = wrap
        ca.border = thin

        cb = ws.cell(row=row, column=2, value=str(item.get("hindi_word", "") or ""))
        cb.font = hindi_font
        cb.alignment = wrap
        cb.border = thin

        cc = ws.cell(row=row, column=3, value=str(meaning or ""))
        cc.font = meaning_font
        cc.alignment = wrap
        cc.border = thin

        cd = ws.cell(row=row, column=4, value=str(hindi_meaning or ""))
        cd.font = hindi_meaning_font
        cd.alignment = wrap
        cd.border = thin

        ce = ws.cell(row=row, column=5, value=str(item.get("domain", "") or ""))
        ce.font = word_font
        ce.alignment = wrap
        ce.border = thin

        cf = ws.cell(row=row, column=6, value=str(item.get("source_report", "") or ""))
        cf.font = word_font
        cf.alignment = wrap
        cf.border = thin

        max_len = max(len(meaning), len(hindi_meaning))
        ws.row_dimensions[row].height = max(22, (max_len // 50 + 1) * 18)

    if len(sorted_results) > 0:
        ws.auto_filter.ref = f"A1:F{len(sorted_results) + 1}"

    # Domain Legend sheet
    ws2 = wb.create_sheet("Domain Legend")
    ws2.column_dimensions["A"].width = 12
    ws2.column_dimensions["B"].width = 35

    legend_hdr_fill = PatternFill(start_color="2E75B6", end_color="2E75B6", fill_type="solid")
    legend_hdr_font = Font(name="Calibri", bold=True, size=11, color="FFFFFF")

    ws2.cell(row=1, column=1, value="Code").font = legend_hdr_font
    ws2.cell(row=1, column=1).fill = legend_hdr_fill
    ws2.cell(row=1, column=1).border = thin
    ws2.cell(row=1, column=2, value="Domain Name").font = legend_hdr_font
    ws2.cell(row=1, column=2).fill = legend_hdr_fill
    ws2.cell(row=1, column=2).border = thin

    for r, (code, name) in enumerate(DOMAIN_LEGEND.items(), 2):
        ws2.cell(row=r, column=1, value=code).font = Font(name="Calibri", bold=True, size=10)
        ws2.cell(row=r, column=1).border = thin
        ws2.cell(row=r, column=2, value=name).font = Font(name="Calibri", size=10)
        ws2.cell(row=r, column=2).border = thin

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
