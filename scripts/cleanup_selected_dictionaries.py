import sys
sys.stdout.reconfigure(encoding='utf-8')

from collections import Counter
from copy import copy
from pathlib import Path
import os

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import openpyxl
import pycountry
from nltk.stem import PorterStemmer

from core.term_quality import canonicalize_term, is_noisy_term, has_invalid_meaning


COUNTRY_NAMES = set()
for country in pycountry.countries:
    COUNTRY_NAMES.add(country.name.lower())
    official = getattr(country, 'official_name', None)
    common = getattr(country, 'common_name', None)
    if official:
        COUNTRY_NAMES.add(str(official).lower())
    if common:
        COUNTRY_NAMES.add(str(common).lower())
COUNTRY_NAMES.update({
    'usa', 'u.s.a.', 'us', 'uk', 'u.k.', 'uae', 'u.a.e.', 'sri lanka',
    'north korea', 'south korea', 'czech republic', 'russia', 'iran'
})

MEANING_GENERIC_MARKERS = {
    'located in', 'residential', 'academic', 'campus', 'project', 'not recognized',
    'not a recognized', 'not valid', 'not found', 'scientific literature', 'not there',
    'unable to process', 'invalid term', 'city', 'district', 'state', 'country',
    'institution', 'university', 'college', 'school', 'government', 'management system',
    'administrative', 'office', 'organization', 'organisation', 'person', 'people',
}

TECH_DOMAIN_CODES = {'OS', 'MET', 'GEO', 'TECH', 'ENV'}

stemmer = PorterStemmer()


def stem_key(text: str) -> str:
    parts = []
    for raw in text.split():
        token = ''.join(ch for ch in raw.lower() if ch.isalpha())
        if not token:
            continue
        if token.endswith(('ics', 'us', 'is', 'ss')):
            parts.append(token)
        else:
            parts.append(stemmer.stem(token))
    key = ' '.join(parts).strip()
    return key or canonicalize_term(text)


def normalize_word(text: str) -> str:
    return canonicalize_term(stem_key(text))


def is_country_like(text: str) -> bool:
    return text.lower().strip() in COUNTRY_NAMES


def has_generic_or_placeish_meaning(meaning: str) -> bool:
    low = meaning.lower()
    return any(marker in low for marker in MEANING_GENERIC_MARKERS)


def score_row(word: str, meaning: str, domain: str) -> int:
    score = 0
    if domain in TECH_DOMAIN_CODES:
        score += 2
    if len(meaning.strip()) >= 8 and not has_invalid_meaning(meaning)[0]:
        score += 1
    if not is_noisy_term(word):
        score += 1
    if any(tok in meaning.lower() for tok in MEANING_GENERIC_MARKERS):
        score -= 2
    if is_country_like(word):
        score -= 4
    return score


def clean_dictionary(org: str) -> dict:
    input_path = Path(ROOT_DIR) / 'dictionaries' / f'{org}_Dictionary.xlsx'
    temp_path = Path(ROOT_DIR) / 'dictionaries' / f'{org}_Dictionary.cleaned.xlsx'

    if not input_path.exists():
        return {'org': org, 'status': 'missing'}

    workbook = openpyxl.load_workbook(input_path)
    source_sheet = workbook.active

    kept_by_key = {}
    drop_counts = Counter()

    for row_index, row in enumerate(source_sheet.iter_rows(min_row=2, values_only=True), start=2):
        english = str(row[0]).strip() if row and row[0] is not None else ''
        hindi = row[1] if len(row) > 1 else None
        meaning = str(row[2]).strip() if len(row) > 2 and row[2] is not None else ''
        hindi_meaning = row[3] if len(row) > 3 else None
        domain = str(row[4]).strip().upper() if len(row) > 4 and row[4] is not None else ''
        source = row[5] if len(row) > 5 else None

        if not english:
            drop_counts['empty'] += 1
            continue

        normalized_word = normalize_word(english)
        if not normalized_word:
            drop_counts['empty'] += 1
            continue

        if is_noisy_term(normalized_word):
            drop_counts['noise'] += 1
            continue

        bad_meaning, _ = has_invalid_meaning(meaning)
        if bad_meaning:
            drop_counts['bad_meaning'] += 1
            continue

        if is_country_like(normalized_word):
            drop_counts['country'] += 1
            continue

        if has_generic_or_placeish_meaning(meaning):
            drop_counts['generic_meaning'] += 1
            continue

        score = score_row(normalized_word, meaning, domain)
        existing = kept_by_key.get(normalized_word)
        if existing is None or score > existing['score']:
            kept_by_key[normalized_word] = {
                'row': [normalized_word, hindi, meaning, hindi_meaning, domain, source],
                'score': score,
                'source_row': row_index,
            }
        else:
            drop_counts['canonical_duplicate'] += 1

    cleaned_rows = [item['row'] for key, item in sorted(kept_by_key.items(), key=lambda kv: kv[0])]

    output_workbook = openpyxl.Workbook()
    output_sheet = output_workbook.active
    output_sheet.title = source_sheet.title

    for col_idx, cell in enumerate(source_sheet[1], start=1):
        new_cell = output_sheet.cell(row=1, column=col_idx, value=cell.value)
        if cell.has_style:
            new_cell.font = copy(cell.font)
            new_cell.fill = copy(cell.fill)
            new_cell.border = copy(cell.border)
            new_cell.alignment = copy(cell.alignment)
            new_cell.number_format = copy(cell.number_format)
            new_cell.protection = copy(cell.protection)

    for row in cleaned_rows:
        output_sheet.append(row)

    for key, dim in source_sheet.column_dimensions.items():
        output_sheet.column_dimensions[key].width = dim.width
    output_sheet.freeze_panes = source_sheet.freeze_panes
    output_sheet.auto_filter.ref = f'A1:F{output_sheet.max_row}'

    if temp_path.exists():
        temp_path.unlink()
    output_workbook.save(temp_path)
    output_workbook.close()
    workbook.close()

    verified = openpyxl.load_workbook(temp_path)
    verified_rows = verified.active.max_row - 1
    verified.close()

    status = 'updated'
    replace_error = None
    try:
        os.replace(temp_path, input_path)
    except PermissionError as e:
        status = 'locked'
        replace_error = str(e)

    result = {
        'org': org,
        'status': status,
        'input_rows': source_sheet.max_row - 1,
        'kept_rows': len(cleaned_rows),
        'verified_rows': verified_rows,
        'drop_counts': dict(drop_counts),
    }
    if replace_error:
        result['error'] = replace_error
    return result


def main() -> None:
    orgs = ['IMD', 'IITM', 'NCESS']
    if len(sys.argv) > 1:
        orgs = [x.strip().upper() for x in sys.argv[1:] if x.strip()]

    for org in orgs:
        res = clean_dictionary(org)
        print(f"=== {org} ===")
        print(res)


if __name__ == '__main__':
    main()
