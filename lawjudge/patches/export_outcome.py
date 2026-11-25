# Appended to generation.export (after review_outcome.py). Adds the screen's three-way result
# to the per-run CSV/XLSX download: 검토 결과, 세부 판단, 담당자 확인 필요 사항 after 개정안.
_EXPORT_BASE_HEADERS = tuple(HEADERS)
_EXPORT_NEW = ('검토 결과', '세부 판단', '담당자 확인 필요 사항', '규제확률', '비규제로 보는 판단', '규제로 보는 판단')
HEADERS = _EXPORT_BASE_HEADERS[:4] + _EXPORT_NEW + _EXPORT_BASE_HEADERS[4:]
_export_original_rows = rows

def classifier_cells(r):
    """(규제확률, 비규제로 보는 판단, 규제로 보는 판단) as on the result screen: both grounds where the classifier
    did not decide; otherwise the final reason under the side that was decided."""
    norm = _rv_norm(r)
    link = norm.get('classifier') or {}
    prob = link.get('probability') if link.get('status') == 'scored' else None
    percent = ''
    if isinstance(prob, (int, float)):
        value = round(prob * 100, 1)
        percent = ('%.1f' % value if 0 < value < 10 and value != round(value) else '%d' % round(value)) + '%'
    def text(side, kind=None, label=None, why=None):
        parts = [str(side.get('reason') or '').strip()]
        if side.get('section'):
            parts.append('근거: 판단기준서 ' + str(side['section']).strip())
        if kind and label:
            parts.append('비대상 유형 %s: %s' % (kind, label) + (' (' + why + ')' if why else ''))
        return '\n'.join(p for p in parts if p)
    sides = link.get('both_sides') or {}
    if sides:
        non, reg = sides.get('non_regulation') or {}, sides.get('regulation') or {}
        return percent, text(non, non.get('non_target_type'), non.get('non_target_type_label'), non.get('non_target_type_reason')), text(reg)
    review = norm.get('regulation_review') or {}
    reason = '\n'.join(line for line in str(review.get('regulation_reason') or '').split('\n') if not line.startswith('[분류모델]'))
    reason = _rv_re.sub(r'^AI 심사관 의견:\s*', '', reason.strip())
    reg = _rv_get(r, 'is_administrative_regulation')
    if reg == 'no':
        return percent, text({'reason': reason}, norm.get('non_target_type'), norm.get('non_target_type_label'), norm.get('non_target_type_reason')), ''
    if reg == 'yes':
        return percent, '', reason
    return percent, '', ''

def rows(results):
    results = list(results)
    for review, row in zip(results, _export_original_rows(results)):
        result, detail = review_outcome(review)
        row = list(row)
        yield (row[:4] + [safe_cell(result), safe_cell(detail), safe_cell(hold_checks(review))]
               + [safe_cell(v) for v in classifier_cells(review)] + row[4:])

_EXPORT_WIDTHS = {'법령명': 24, '조문': 14, '검토 결과': 16, '세부 판단': 24, '담당자 확인 필요 사항': 60, '검토상태': 14,
                  '규제확률': 10, '비규제로 보는 판단': 50, '규제로 보는 판단': 50}
_EXPORT_FILLS = {'규제심사 대상': 'FDE7CF', '규제심사 비대상': 'DDEFE5', '판단 보류': 'F5E1DC', '검토 필요': 'F5E1DC',
                 '행정규제 해당': 'FDE7CF', '행정규제 미해당': 'DDEFE5'}

def export_xlsx(results):
    from openpyxl.utils import get_column_letter
    book = Workbook()
    ws = book.active
    ws.title = '규제심사 사전검토'
    ws.append(list(HEADERS))
    for row in rows(results):
        if any(len(str(v)) > 32767 for v in row):
            raise ValueError('엑셀 셀 길이 한도 초과: CSV 또는 JSON으로 다운로드하세요')
        ws.append(row)
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.font = Font(color='FFFFFF', bold=True)
        cell.fill = PatternFill('solid', fgColor='176B62')
    for index, name in enumerate(HEADERS, start=1):
        ws.column_dimensions[get_column_letter(index)].width = _EXPORT_WIDTHS.get(name, 65)
    result_column = HEADERS.index('검토 결과') + 1
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical='top')
        fill = _EXPORT_FILLS.get(str(row[result_column - 1].value or ''))
        if fill:
            row[result_column - 1].fill = PatternFill('solid', fgColor=fill)
            row[result_column - 1].font = Font(bold=True)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
