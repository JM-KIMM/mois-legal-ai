
# Appended to local_app.service after ai_provider_service.py. A CSV upload (the server passes it on as
# "<name>.csv.txt") is reviewed row by row; the flow depends on the columns:
#   - 현행 and 개정안 columns ('paired'): each row is an amendment, reviewed like a 신구조문대비표 row;
#   - only an 개정안 column ('proposed'): the current text of each article is read from the National Law
#     Information API and the row is then reviewed as an amendment. An article the current law does not have
#     is reviewed as new (현행 없음). When the current text cannot be read, the row is judged on the proposed
#     text alone (input_mode 'proposed_only'): not a regulation → 비대상 whatever the direction; otherwise held;
#   - only a provision-text column ('provision', e.g. a law's article list): each row is one provision, judged
#     as it stands for whether it is an administrative regulation (input_mode 'regulation_only').
import csv as _csv_mod
import io as _csv_io
import re as _csv_re

_CSV_TEXT = ('조문원문', '조문내용', '조문 내용', '내용', '본문', '원문', '조문', 'text', 'content')
_CSV_OLD = ('현행', '현행조문', '현행 조문', '현행규정', 'old_text', 'current_text')
_CSV_NEW = ('개정안', '개정조문', '개정 조문', '개정규정', '개정안조문', '개정안 조문', 'new_text', 'proposed_text')
_CSV_ID = ('조문번호', '조문 번호', '조번호', 'article_id', '번호', '조문')
_CSV_TITLE = ('조문제목', '조문 제목', '제목', 'article_title')
_CSV_LAW = ('법령명', '법령', '법률명', 'law_name')
_CSV_MAX_ROWS = 1000
_CSV_ARTICLE = _csv_re.compile(r'제\s*\d+\s*조(?:\s*의\s*\d+)?')
_CSV_MODE_TEXT = {'paired': '현행·개정안 대비로', 'proposed': '개정안과 국가법령정보센터 현행 조문의 대비로',
                  'provision': '조문 자체의 행정규제 해당 여부로'}

def _csv_column(header, names, exclude=()):
    folded = {str(h).strip().lower(): h for h in header if h is not None}
    for name in names:
        column = folded.get(name.lower())
        if column is not None and column not in exclude:
            return column
    return None

def _csv_rows(data):
    for encoding in ('utf-8-sig', 'cp949'):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('CSV 파일의 글자 인코딩을 읽지 못했습니다. UTF-8 또는 CP949(엑셀 기본)로 저장해 주세요.')
    try:
        dialect = _csv_mod.Sniffer().sniff(text[:4096], delimiters=',\t;')
    except _csv_mod.Error:
        dialect = _csv_mod.excel
    reader = _csv_mod.DictReader(_csv_io.StringIO(text), dialect=dialect)
    return list(reader.fieldnames or []), list(reader)

def csv_items(data, filename):
    """(Amendment rows, mode) from a CSV upload; mode is 'paired', 'proposed' or 'provision'."""
    from core.models import Amendment
    header, rows = _csv_rows(data)
    if not rows:
        raise ValueError('CSV 파일에 데이터 행이 없습니다.')
    if len(rows) > _CSV_MAX_ROWS:
        raise ValueError('CSV 행이 너무 많습니다(%d행). %d행 이하로 나누어 올려 주세요.' % (len(rows), _CSV_MAX_ROWS))
    old_col, new_col = _csv_column(header, _CSV_OLD), _csv_column(header, _CSV_NEW)
    mode = 'paired' if old_col and new_col else 'proposed' if new_col else 'provision'
    text_col = _csv_column(header, _CSV_TEXT) if mode == 'provision' else None
    if mode == 'provision' and text_col is None:
        raise ValueError('CSV에서 조문 내용 열을 찾지 못했습니다. 조문 목록이면 "조문원문" 또는 "내용", 개정안이면 "개정안", '
                         '신구 대비라면 "현행"과 "개정안"으로 열 이름을 정해 주세요. (현재 열: ' + ', '.join(map(str, header))[:200] + ')')
    used = {c for c in (old_col, new_col, text_col) if c}
    id_col, title_col, law_col = _csv_column(header, _CSV_ID, used), _csv_column(header, _CSV_TITLE, used), _csv_column(header, _CSV_LAW, used)
    items, seen = [], {}
    for number, row in enumerate(rows, start=2):
        get = lambda col: str(row.get(col) or '').strip() if col else ''
        if mode == 'paired':
            old, new = get(old_col), get(new_col)
        elif mode == 'proposed':
            old, new = '', get(new_col)
        else:
            old = new = get(text_col)
        if not old and not new:
            continue
        article = get(id_col) or '%d행' % number
        if get('구분') == '부칙' and not article.startswith('부칙'):
            article = '부칙 ' + article
        seen[article] = seen.get(article, 0) + 1
        items.append([article, row, old, new, number])
    if not items:
        raise ValueError('CSV에서 조문 내용이 있는 행을 찾지 못했습니다.')
    result = []
    for article, row, old, new, number in items:
        get = lambda col: str(row.get(col) or '').strip() if col else ''
        if seen[article] > 1:  # e.g. 현행 and 시행예정 editions of the same article
            label = ' '.join(v for v in (get('판본구분'), get('시행예정_일자')) if v and v != '현행') or '%d행' % number
            article = '%s (%s)' % (article, label.replace('_', ' '))
        context = {'source': {'kind': 'csv', 'row': number, 'file': filename}}
        if mode == 'provision':
            context['input_mode'] = 'regulation_only'
        elif mode == 'proposed':
            context['current_lookup'] = {'status': 'pending'}
        result.append(Amendment(law_name=get(law_col) or None, article_id=article, article_title=get(title_col) or None,
                                old_text=old, new_text=new, source_file=filename,
                                source_section='CSV %d행' % number, matching_issues=[], document_context=context))
    return _csv_attach_related(result), mode

# Same-law context for each row (a row is otherwise read alone): the main article 제N조 of a branch article
# 제N조의M, the other branch articles 제N조의k, and the articles of this law the row cites. These are context
# for the reviewer only; whether the row is a regulation is still judged from its own text.
_CSV_REF = _csv_re.compile(r'제\s*\d+\s*조(?:\s*의\s*\d+)?')
# Text just before a citation that makes it another law's: 「정부조직법」 제2조, 같은 법 제33조, and the later
# numbers of a run such as 「형법」 제129조부터 제132조까지 / 「형법」 제355조 또는 제356조.
_CSV_FOREIGN = _csv_re.compile(r'(「[^」]{1,60}」|같은\s*법(?:\s*시행령)?|동법)\s*'
                               r'(?:제\s*\d+\s*조(?:\s*의\s*\d+)?(?:\s*제\s*\d+\s*[항호])*\s*(?:부터|,|ㆍ|·|및|또는|와|과)\s*)*$')
_CSV_RELATED_CHARS = 30000

def _csv_key(article_id):
    """('부칙'|'', N, M) for '제N조의M' / '부칙 제N조', or None."""
    m = _csv_re.match(r'\s*(부칙\s*)?제\s*(\d+)\s*조(?:\s*의\s*(\d+))?', str(article_id or ''))
    return ('부칙' if m.group(1) else '', int(m.group(2)), int(m.group(3) or 0)) if m else None

def _csv_cited(text):
    keys = []
    for m in _CSV_REF.finditer(text or ''):
        if _CSV_FOREIGN.search(text[max(0, m.start() - 40):m.start()]):
            continue  # 「정부조직법」 제2조, 같은 법 제33조: another law
        key = _csv_key(m.group(0))
        if key and key not in keys:
            keys.append(key)
    return keys

def _csv_attach_related(items):
    by_key = {}
    for item in items:
        key = _csv_key(item.article_id)
        if key:
            by_key.setdefault(key, []).append(item)
    def edition(key, like):
        # Of several editions (현행 / 시행예정) take the one labelled like the row being reviewed.
        group = by_key.get(key) or []
        suffix = like.article_id[len(like.article_id.split(' (')[0]):]
        return next((g for g in group if g.article_id.endswith(suffix)), group[0] if group else None)
    result = []
    for item in items:
        key = _csv_key(item.article_id)
        if not key:
            result.append(item)
            continue
        own_text = item.new_text or item.old_text
        wanted = []
        if key[2]:
            wanted.append(((key[0], key[1], 0), '본조'))
        wanted += [(k, '이 조문이 인용하는 조문') for k in _csv_cited(own_text) if k != key]
        wanted += [(k, '같은 조 번호의 가지조문' if k[2] else '본조') for k in sorted(by_key) if k[:2] == key[:2] and k != key]
        related, seen, total = [], set(), 0
        for k, relation in wanted:
            other = edition(k, item)
            if other is None or k in seen or (k[0] != key[0] and relation != '이 조문이 인용하는 조문'):
                continue
            seen.add(k)
            text = other.new_text or other.old_text
            if total + len(text) > _CSV_RELATED_CHARS:
                related.append({'article_id': other.article_id, 'relation': relation, 'text': '(분량 한도로 생략)'})
                continue
            total += len(text)
            related.append({'article_id': other.article_id, 'article_title': other.article_title or '', 'relation': relation, 'text': text})
        if related:
            item = item.model_copy(update={'document_context': dict(item.document_context or {}, same_law_articles=related)})
        result.append(item)
    return result

def _csv_count_articles(client, candidate, number, branch, jo):
    """How many articles numbered 제{number}조의{branch} the version holds (read_article only says 'not exactly one')."""
    root = client._request('lawService.do', {'target': 'eflaw', 'MST': candidate['mst'], 'efYd': candidate['effective_date'], 'JO': jo})
    if root.find('.//기본정보') is None and not root.findall('.//조문단위'):
        raise ValueError('법령 본문 응답을 확인하지 못했습니다.')
    count = 0
    for node in root.findall('.//조문단위'):
        kind = ''.join((node.findtext('조문여부') or '').split())
        raw, extra = (node.findtext('조문번호') or '').strip(), (node.findtext('조문가지번호') or '0').strip() or '0'
        if kind in ('', '조문') and raw.isdigit() and extra.isdigit() and int(raw) == number and int(extra) == branch:
            count += 1
    return count

def current_lookup(client, law_name, article_id, searches=None):
    """(status, current text, details) for one proposed row: status 'found', 'absent' (the current law has no
    such article: a new article) or 'failed' (the current text could not be read; details['reason'] says why)."""
    from analysis.law_api import LawAPIError, article_parts
    searches = {} if searches is None else searches
    def failed(reason):
        return 'failed', '', {'status': 'failed', 'reason': reason}
    if not client.available:
        return failed('국가법령정보 API(OC 인증값)가 설정되어 있지 않습니다.')
    if not law_name:
        return failed('CSV에 법령명 열이 없어 현행 조문을 조회할 수 없습니다.')
    article_id = str(article_id or '')
    if article_id.startswith('부칙'):
        return failed('부칙은 개정안의 부칙이라 현행 법령의 조문과 대응하지 않아 조회하지 않았습니다.')
    match = _CSV_ARTICLE.search(article_id)
    if not match:
        return failed('조문번호(%s)를 "제N조" 형식으로 읽지 못해 현행 조문을 조회할 수 없습니다.' % article_id[:40])
    try:
        number, branch, label, jo = article_parts(match.group(0).replace(' ', ''))
        if law_name not in searches:
            searches[law_name] = client.search(law_name)
        rows = [r for r in searches[law_name] if r.get('name_match') != 'unconfirmed']
        if not rows:
            return failed('국가법령정보센터에서 법령명 "%s"을(를) 찾지 못했습니다.' % law_name)
        if len({r['law_id'] for r in rows}) > 1:
            return failed('법령명 "%s"에 해당하는 법령이 여러 개라 하나로 정하지 못했습니다.' % law_name)
        candidate = rows[0]
        details = {'law_name': candidate.get('law_name'), 'article': label, 'effective_date': candidate.get('effective_date'),
                   'review_date': candidate.get('review_date'), 'mst': candidate.get('mst'),
                   'source_url': 'https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=%s&efYd=%s' % (candidate.get('mst'), candidate.get('effective_date'))}
        try:
            record = client.read_article(candidate['law_ref'], label)
        except LawAPIError as error:
            if '하나로 확인하지 못했습니다' not in str(error):
                raise
            if _csv_count_articles(client, candidate, number, branch, jo):
                raise
            return 'absent', '', dict(details, status='absent')
        return 'found', record['original_excerpt'], dict(details, status='found', record_id=record.get('record_id'),
                                                          content_sha256=record.get('content_sha256'))
    except Exception as error:  # API error, network failure, unexpected response (a cancel is a BaseException)
        return failed('국가법령정보센터 조회 실패: ' + (str(error) or type(error).__name__)[:200])

def fill_current(items, data_dir, client=None, progress=None):
    """Proposed-only rows: put the current text read from the National Law Information API into each row."""
    from analysis.law_api import LawClient
    client = client or LawClient(data_dir)
    searches, filled = {}, []
    pending = [i for i, a in enumerate(items) if (a.document_context or {}).get('current_lookup', {}).get('status') == 'pending']
    for count, index in enumerate(pending, start=1):
        item = items[index]
        if progress:
            progress(count, len(pending), item)
        status, text, details = current_lookup(client, item.law_name, item.article_id, searches)
        context = dict(item.document_context or {}, current_lookup=details)
        if status == 'failed':
            context['input_mode'] = 'proposed_only'
        items[index] = item.model_copy(update={'old_text': text, 'document_context': context})
        filled.append(status)
    return items, {s: filled.count(s) for s in ('found', 'absent', 'failed') if s in filled}

_ServiceBeforeCSV = Service

class Service(_ServiceBeforeCSV):
    def upload(self, data, filename):
        name = str(filename or '')
        if not name.lower().endswith('.csv.txt'):
            return super().upload(data, filename)
        from local_app.cancellation import check, report
        from ui.workflow import analyze_items
        self.require_model()
        filename = name[:-4]
        report('extracting', filename=filename, detail='CSV 파일의 행을 읽고 있습니다.')
        items, mode = csv_items(data, filename)
        check()
        if mode == 'proposed':
            def progress(count, total, item):
                check()
                report('extracting', filename=filename,
                       detail='국가법령정보센터에서 현행 조문을 불러오고 있습니다 (%d/%d · %s).' % (count, total, item.article_id))
            items, counts = fill_current(items, self.settings.data_dir, progress=progress)
            check()
            report('extracting', filename=filename,
                   detail='현행 조문 조회: 찾음 %d · 현행에 없음(신설) %d · 조회 실패 %d (실패한 조문은 개정안만으로 판단)'
                          % (counts.get('found', 0), counts.get('absent', 0), counts.get('failed', 0)))
        report('extracting', filename=filename, detail='CSV %d행을 %s 검토합니다.' % (len(items), _CSV_MODE_TEXT[mode]))
        analyze_items(self.state, items, self.store, self.provider, self.settings, None, filename)
        check()
        return self.snapshot()
