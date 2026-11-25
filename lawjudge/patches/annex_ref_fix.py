# Appended to analysis.law_api. "별표 2의 5.3.1" means item 5.3.1 of 별표 2, not branch annex "별표 2의5".
# A branch number is only taken when it is not followed by a dotted item number.
import re as _annex_re
ANNEX_REF = _annex_re.compile(r'별\s*표\s*(\d{1,4})(?:\s*의\s*(\d{1,2})(?![\d.]))?(?:(?:\s*의\s*|\s+)(\d+(?:\.\d+)+))?')

# httpx 0.28 replaces a URL's query string when params={} is passed, so official annex links such as
# /LSW/flDownload.do?flSeq=… were requested without flSeq and returned the "file not found" page.
_get_before_query_fix = _get

def _get(client, url, params):
    if not params and '?' in str(url):
        from urllib.parse import urlsplit, urlunsplit, parse_qsl
        parts = urlsplit(str(url))
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        url = urlunsplit(parts._replace(query=''))
    return _get_before_query_fix(client, url, params)

# A cited annex item that is missing from the official annex (e.g. "별표 2의 5.3.1" when 별표 2 has only 5.3)
# is the key fact for judging a citation fix, so it must never rest on a single, possibly incomplete extraction.
# "존재하지 않습니다" is written only when every text of the annex the API provides (the PDF extraction and the
# XML body text) is complete by the engine's own page report and numbering continuity, and none contains the item.
# Otherwise the note says the item was not found but absence is unconfirmed, which the reviewer may not use as proof.
_read_annex_before_parent_fallback = LawClient.read_annex
_ANNEX_LABEL_RE = r'별표\s*(\d{1,4})(?:\s*의\s*(\d{1,2}))?'
_TOC_LINE = _annex_re.compile(r'(?:\.{3,}|·{3,}|…+)\s*\d+\s*$')

def _annex_node(self, law_ref, annex):
    candidate = self.candidates.get(law_ref) or {}
    match = _annex_re.fullmatch(_ANNEX_LABEL_RE, annex or '')
    root = getattr(self, 'annex_root_cache', {}).get((candidate.get('api_target', 'eflaw'), candidate.get('mst'), candidate.get('effective_date')))
    if not match or root is None:
        return None
    number, branch = int(match[1]), int(match[2] or 0)
    for node in root.findall('.//별표단위'):
        raw = _text(node, '별표번호'); extra = _text(node, '별표가지번호') or '0'
        if raw.isdigit() and extra.isdigit() and int(raw) == number and int(extra) == branch and '별지' not in _text(node, '별표구분'):
            return node
    return None

def _annex_sources(self, law_ref, annex):
    """Independent texts of the annex the client already holds: the PDF extraction (with the engine's page
    report) and the XML body text the API returns alongside the PDF link."""
    node = _annex_node(self, law_ref, annex)
    if node is None:
        return []
    sources = []
    link = _text(node, '별표서식PDF파일링크')
    if link:
        cached = getattr(self, 'annex_pdf_cache', {}).get(_annex_url(link))
        if cached:
            sources.append({'name': 'PDF 추출본', 'text': _annex_blocks_text(cached[0])[0], 'parsed': cached[0]})
    xml = _text(node, '별표내용')
    if len(_annex_re.sub(r'\s+', '', xml)) >= 2000:
        sources.append({'name': '법제처 XML 본문', 'text': xml, 'parsed': None})
    return sources

def _annex_headings(text, level):
    pattern = _annex_re.compile(r'(?m)^[ \t　]*' + _annex_re.escape(level) + r'(?=[\s)（(]|$)')
    return [m for m in pattern.finditer(text) if not _TOC_LINE.search(text[m.start():(text.find('\n', m.end()) + 1 or len(text) + 1) - 1])]

def _annex_children(text, parent):
    """Numbers of the items directly under `parent` ('' = top level) that appear as headings."""
    if parent:
        pattern = r'(?m)^[ \t　]*' + _annex_re.escape(parent) + r'\.(\d{1,3})(?=[\s)（(])'
    else:  # "17 장애인용, …": a short line of a number, a space, then a word (not a table cell, formula or measurement)
        found = set()
        for line in text.splitlines():
            line = line.strip(' \t　')
            match = _annex_re.match(r'(\d{1,3})[ \t　]+[가-힣]', line)
            if match and '|' not in line and len(line) <= 80:
                found.add(int(match[1]))
        return sorted(found)
    return sorted({int(m[1]) for m in _annex_re.finditer(pattern, text)})

def _annex_source_problems(source):
    """Reasons an extraction may be incomplete (empty when the engine reports every page complete)."""
    parsed = source.get('parsed')
    if parsed is None:
        return []  # the XML body is the registry's own text, not an extraction
    problems = []
    if parsed.get('ocrLines'):
        problems.append('PDF를 OCR로 판독해 번호를 잘못 읽었을 수 있음')
    quality = parsed.get('qualitySummary') or {}
    pages = parsed.get('pageQuality') or []
    total = int(parsed.get('pageCount') or quality.get('totalPages') or 0)
    if not quality or not pages:
        problems.append('PDF 추출의 쪽별 품질 보고가 없음')
        return problems
    if total and len({p.get('page') for p in pages}) < total:
        problems.append('쪽별 품질 보고가 %d쪽 중 %d쪽만 있음' % (total, len(pages)))
    empty = [p.get('page') for p in pages if not p.get('textChars')]
    if empty:
        problems.append('글자가 추출되지 않은 쪽: ' + ', '.join(map(str, empty[:10])))
    if quality.get('needsOcr') or quality.get('ocrCandidatePages') or any(p.get('needsOcr') for p in pages):
        problems.append('문자층이 불완전해 OCR이 필요한 쪽이 있음')
    broken = [p.get('page') for p in pages if (p.get('replacementCharRatio') or 0) > 0.01 or (p.get('puaRatio') or 0) > 0.05
              or (p.get('controlCharRatio') or 0) > 0.01]
    if broken:
        problems.append('깨진 글자 비율이 높은 쪽: ' + ', '.join(map(str, broken[:10])))
    return problems

def _check_absence(self, law_ref, annex, section):
    """('present', source) when some text has the item; ('confirmed', basis) when every available text is complete
    and none has it; ('unconfirmed', reasons) otherwise."""
    sources = _annex_sources(self, law_ref, annex)
    if not sources:
        return 'unconfirmed', ['별표 원문 텍스트를 확보하지 못함']
    levels = [section]
    while '.' in levels[-1]:
        levels.append(levels[-1].rsplit('.', 1)[0])
    problems, basis = [], []
    for source in sources:
        text = source['text']
        if _annex_headings(text, section):
            return 'present', source
        problems += [source['name'] + ': ' + p for p in _annex_source_problems(source)]
        ancestor = next((level for level in levels[1:] if _annex_headings(text, level)), '')
        children = _annex_children(text, ancestor)
        where = ancestor or '최상위'
        gaps = [n for n in range(1, max(children) + 1) if n not in children] if children else []
        if gaps:
            problems.append('%s: %s 아래 번호가 연속되지 않음(%s 없음) — 추출 중 누락 가능' % (source['name'], where, ', '.join(map(str, gaps[:5]))))
        elif ancestor and not children:
            basis.append('%s: %s에 하위 번호 항목 없음' % (source['name'], ancestor))
        elif children:
            basis.append('%s: %s 아래 번호 %d~%d 연속' % (source['name'], where, children[0], children[-1]))
        if source.get('parsed') is not None and not _annex_source_problems(source):
            pages = source['parsed'].get('pageQuality') or []
            basis.append('%s: %d쪽 모두 문자층에서 추출(OCR 불필요)' % (source['name'], len(pages)))
    if problems:
        return 'unconfirmed', problems
    if len(sources) == 1:
        basis.append('대조할 두 번째 원문(XML 본문)은 제공되지 않음')
    return 'confirmed', basis

def _annex_cut(text, section):
    matches = _annex_headings(text, section)
    if len(matches) != 1:
        return ''
    start = matches[0]; end = len(text)
    for heading in _annex_re.finditer(r'(?m)^[ \t　]*(\d+(?:\.\d+)+)(?=\s|[)（(])', text[start.end():]):
        if not heading[1].startswith(section + '.'):
            end = start.end() + heading.start(); break
    return text[start.start():end].strip()

def _annex_record(self, law_ref, annex, section, excerpt, method, note=''):
    candidate = self.candidates[law_ref]
    match = _annex_re.fullmatch(_ANNEX_LABEL_RE, annex)
    record = {**candidate, 'record_id': 'L%03d' % (len(self.documents) + 1), 'article': annex + ' ' + section,
              'article_title': '', 'reference_kind': 'annex', 'annex_number': int(match[1]), 'annex_branch': int(match[2] or 0),
              'annex_section': section, 'resolved_annex_section': '', 'retrieval_note': note,
              'version_notes': list(candidate.get('selection_issues', [])), 'original_excerpt': excerpt,
              'retrieved_at': dt.datetime.now(dt.timezone.utc).isoformat(),
              'content_sha256': hashlib.sha256(excerpt.encode()).hexdigest(), 'extraction_method': method,
              'source_url': ('https://www.law.go.kr/LSW/admRulInfoP.do?' + urlencode({'admRulSeq': candidate['mst']})
                             if candidate.get('api_target') == 'admrul' else
                             'https://www.law.go.kr/LSW/lsInfoP.do?' + urlencode({'lsiSeq': candidate['mst'], 'efYd': candidate['effective_date']}))}
    self.documents[record['record_id']] = record
    return record

def _absence_note(annex, section, status, detail):
    if status == 'confirmed':
        return ('국가법령정보센터 공식 %s 현행 원문을 조회한 결과, 인용된 항목 %s은(는) 존재하지 않습니다.' % (annex, section),
                ' 확인 근거: ' + '; '.join(detail) + '.')
    return ('국가법령정보센터 공식 %s 원문 추출본에서 인용된 항목 %s을(를) 찾지 못했으나, 원문 추출이 완전한지 확인되지 않아 '
            '존재하지 않는다고 확정하지 않았습니다.' % (annex, section),
            ' 미확정 사유: ' + '; '.join(detail) + '. 담당자가 원문 PDF에서 직접 확인해야 합니다.')

def _read_annex_with_parent(self, law_ref, annex, section=''):
    try:
        return _read_annex_before_parent_fallback(self, law_ref, annex, section)
    except LawAPIError as error:
        if not section or '하위 항목 번호를 확인하지 못했습니다' not in str(error):
            raise
        section = str(section)
        status, detail = _check_absence(self, law_ref, annex, section)
        if status == 'present':
            # The PDF extraction missed it but another official text has it: answer with that text.
            excerpt = _annex_cut(detail['text'], section)
            if excerpt:
                node = _annex_node(self, law_ref, annex)
                title = _text(node, '별표제목') if node is not None else ''
                note = 'PDF 추출본에서는 찾지 못해 %s에서 항목 %s의 원문을 가져왔습니다.' % (detail['name'], section)
                return _annex_record(self, law_ref, annex, section, '[조회 안내] ' + note + '\n' + annex + ' ' + title + '\n' + excerpt,
                                     'official_annex_xml_text', note)
            raise
        head, tail = _absence_note(annex, section, status, detail)
        parent = section
        while parent.count('.') >= 1:
            parent = parent.rsplit('.', 1)[0]
            if '.' not in parent:
                break
            try:
                record = _read_annex_before_parent_fallback(self, law_ref, annex, parent)
            except LawAPIError:
                continue
            excerpt = str(record.get('original_excerpt') or '') if isinstance(record, dict) else ''
            note = head + ' 상위 항목 %s의 원문을 아래에 제공합니다.' % parent
            if status == 'confirmed' and not _annex_re.search(r'(?m)^\s*' + _annex_re.escape(parent) + r'\.\d', excerpt):
                note += ' 공식 원문의 %s에는 하위 번호 항목(%s.1, %s.2 등)이 없습니다.' % (parent, parent, parent)
            note += tail
            if isinstance(record, dict):
                record['retrieval_note'] = note
                record['absence_status'] = status
                record['resolved_annex_section'] = parent
                record['annex_section'] = section  # the requested item is answered; stop re-requesting it
                record['original_excerpt'] = '[조회 안내] ' + note + '\n' + excerpt
            return record
        note = head
        if status == 'confirmed':
            levels = [section]
            while '.' in levels[-1]:
                levels.append(levels[-1].rsplit('.', 1)[0])
            note += ' %s 원문 전체에서 %s 중 어느 번호의 항목도 찾을 수 없습니다.' % (annex, ', '.join(levels))
            heads = []
            text = _annex_sources(self, law_ref, annex)[0]['text']
            for number in _annex_children(text, ''):
                line = _annex_re.search(r'(?m)^[ \t　]*%d[ \t　]+([가-힣][^\n|]{1,40})$' % number, text)
                heads.append('%d %s' % (number, line[1].strip()) if line else str(number))
            if heads:
                note += ' 공식 원문의 최상위 항목은 %s~%s입니다: %s.' % (heads[0].split()[0], heads[-1].split()[0], ' / '.join(heads))
        note += tail
        record = _annex_record(self, law_ref, annex, section, '[조회 안내] ' + note,
                               'official_annex_item_absent' if status == 'confirmed' else 'official_annex_item_unconfirmed', note)
        record['absence_status'] = status
        return record

LawClient.read_annex = _read_annex_with_parent

# A long text PDF with a few figure-only pages reports SKIPPED_IMAGE. That is not a missing text layer:
# OCR of a 200-page annex exceeds the engine time limit and the whole annex was lost. OCR only when the
# text layer is missing or sparse; otherwise keep the text (read_annex notes that figures may be unread).
def _pdf_annex_extract(self, data):
    from ingestion.preprocess import run_engine
    from ingestion.parsers import DocumentError
    digest = hashlib.sha256(data).hexdigest(); directory = self.data_dir / 'law-annexes'; directory.mkdir(parents=True, exist_ok=True)
    raw_path = directory / (digest + '.pdf'); parsed_path = directory / (digest + '.kordoc-v1.json')
    if parsed_path.is_file():
        return json.loads(parsed_path.read_text(encoding='utf-8')), digest
    def save(path, value):
        temporary = path.with_suffix(path.suffix + '.tmp'); temporary.write_bytes(value); check(); temporary.replace(path)
    save(raw_path, data)
    try:
        parsed = run_engine(data, '.pdf', 'text')
        warnings = json.dumps(parsed.get('warnings', []), ensure_ascii=False)
        text, pages, _ = _annex_blocks_text(parsed)
        page_count = max(int(parsed.get('pageCount') or 0), len(pages), 1)
        sparse = len(_annex_re.sub(r'\s+', '', text)) < 150 * page_count
        if (not text.strip() or _annex_re.search(r'NEEDS_OCR|OCR_REQUIRED', warnings, _annex_re.I)
                or (sparse and _annex_re.search(r'SKIPPED_IMAGE', warnings, _annex_re.I))):
            parsed = run_engine(data, '.pdf', 'ocr')
    except DocumentError as exc:
        raise LawAPIError('별표 PDF의 텍스트·표 또는 OCR을 읽지 못했습니다. ' + str(exc)) from None
    save(parsed_path, json.dumps(parsed, ensure_ascii=False).encode('utf-8'))
    return parsed, digest
