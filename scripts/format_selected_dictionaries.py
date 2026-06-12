import sys
import os
sys.stdout.reconfigure(encoding='utf-8')

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from pathlib import Path
import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

DOMAIN_LEGEND = {
    'OS': 'Ocean Science',
    'MET': 'Meteorology & Climate',
    'GEO': 'Geoscience & Seismology',
    'TECH': 'Technology & Instruments',
    'ADM': 'Administration & Policy',
    'ENV': 'Environment & Ecology',
    'OTHER': 'Other Technical Terms',
}

HEADERS = [
    'English Term',
    'Hindi Term (हिंदी शब्द)',
    'Definition (English)',
    'Definition (परिभाषा)',
    'Domain Code',
    'Source Report',
]


def apply_format(ws):
    hdr_font = Font(name='Calibri', bold=True, size=12, color='FFFFFF')
    hdr_fill = PatternFill(start_color='1F4E79', end_color='1F4E79', fill_type='solid')
    hdr_align = Alignment(horizontal='center', vertical='center', wrap_text=True)

    word_font = Font(name='Calibri', size=10)
    hindi_font = Font(name='Mangal', size=10)
    meaning_font = Font(name='Calibri', size=10)
    hindi_meaning_font = Font(name='Mangal', size=10)
    wrap = Alignment(vertical='top', wrap_text=True)

    thin = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin'),
    )

    ws.column_dimensions['A'].width = 28
    ws.column_dimensions['B'].width = 28
    ws.column_dimensions['C'].width = 55
    ws.column_dimensions['D'].width = 55
    ws.column_dimensions['E'].width = 15
    ws.column_dimensions['F'].width = 25

    # Ensure header row and style
    for col, title in enumerate(HEADERS, 1):
        c = ws.cell(row=1, column=col, value=title)
        c.font = hdr_font
        c.fill = hdr_fill
        c.alignment = hdr_align
        c.border = thin

    # Body style
    max_row = ws.max_row
    for row in range(2, max_row + 1):
        c1 = ws.cell(row=row, column=1)
        c2 = ws.cell(row=row, column=2)
        c3 = ws.cell(row=row, column=3)
        c4 = ws.cell(row=row, column=4)
        c5 = ws.cell(row=row, column=5)
        c6 = ws.cell(row=row, column=6)

        c1.font = word_font
        c2.font = hindi_font
        c3.font = meaning_font
        c4.font = hindi_meaning_font
        c5.font = word_font
        c6.font = word_font

        for c in (c1, c2, c3, c4, c5, c6):
            c.alignment = wrap
            c.border = thin

        meaning = str(c3.value or '')
        hindi_meaning = str(c4.value or '')
        max_len = max(len(meaning), len(hindi_meaning))
        ws.row_dimensions[row].height = max(22, (max_len // 50 + 1) * 18)

    if max_row >= 2:
        ws.auto_filter.ref = f'A1:F{max_row}'
    ws.freeze_panes = 'A2'


def ensure_domain_legend_sheet(wb):
    if 'Domain Legend' in wb.sheetnames:
        ws2 = wb['Domain Legend']
        # Clear existing content
        ws2.delete_rows(1, ws2.max_row)
    else:
        ws2 = wb.create_sheet('Domain Legend')

    thin = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin'),
    )

    ws2.column_dimensions['A'].width = 12
    ws2.column_dimensions['B'].width = 35

    legend_hdr_fill = PatternFill(start_color='2E75B6', end_color='2E75B6', fill_type='solid')
    legend_hdr_font = Font(name='Calibri', bold=True, size=11, color='FFFFFF')

    a1 = ws2.cell(row=1, column=1, value='Code')
    a1.font = legend_hdr_font
    a1.fill = legend_hdr_fill
    a1.border = thin

    b1 = ws2.cell(row=1, column=2, value='Domain Name')
    b1.font = legend_hdr_font
    b1.fill = legend_hdr_fill
    b1.border = thin

    row = 2
    for code, name in DOMAIN_LEGEND.items():
        c1 = ws2.cell(row=row, column=1, value=code)
        c1.font = Font(name='Calibri', bold=True, size=10)
        c1.border = thin

        c2 = ws2.cell(row=row, column=2, value=name)
        c2.font = Font(name='Calibri', size=10)
        c2.border = thin
        row += 1



def format_workbook(path: Path) -> dict:
    wb = openpyxl.load_workbook(path)
    ws = wb.active

    apply_format(ws)
    ensure_domain_legend_sheet(wb)

    out_path = path
    try:
        wb.save(path)
    except PermissionError:
        out_path = path.with_name(path.stem + '.formatted.xlsx')
        wb.save(out_path)
    finally:
        wb.close()

    # Verify
    vb = openpyxl.load_workbook(out_path)
    vws = vb.active
    summary = {
        'file': str(out_path),
        'rows': vws.max_row - 1,
        'sheets': vb.sheetnames,
        'autofilter': vws.auto_filter.ref,
        'freeze': str(vws.freeze_panes),
    }
    vb.close()
    return summary


if __name__ == '__main__':
    orgs = ['IMD', 'IITM', 'NCESS']
    if len(sys.argv) > 1:
        orgs = [x.strip().upper() for x in sys.argv[1:] if x.strip()]

    for org in orgs:
        path = Path(ROOT_DIR) / 'dictionaries' / f'{org}_Dictionary.xlsx'
        if not path.exists():
            print(f'{org}: missing')
            continue
        try:
            result = format_workbook(path)
            print(f'{org}: {result}')
        except PermissionError as e:
            print(f'{org}: locked -> {e}')
        except Exception as e:
            print(f'{org}: error -> {e}')
