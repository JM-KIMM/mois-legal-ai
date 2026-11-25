# Appended to analysis.law_traversal.
# In an uploaded annex row ("[별표 22] 엘리베이터 안전기준 / 17.3.5.7 …"), a bare item number such as
# "19.3.5.1에 따른" cites an item of the same annex. It is followed exactly like "별표 22의 19.3.5.1":
# the official annex is fetched and the cited item (or, if absent, the note that it is absent) reaches the AI.
# Only the user's own amendment texts are scanned this way; fetched official texts are not, so the
# lookup stays bounded to what the amendment itself cites.
import contextvars as _sa_contextvars
import re as _sa_re

_SA_CAPTION = _sa_re.compile(r'^\s*[\[［]\s*별\s*표\s*(\d{1,4})(?:\s*의\s*(\d{1,2}))?\s*[\]］]')
# Three or more levels (17.3.5.1): two-level numbers are too easily decimals or measurements.
_SA_ITEM = _sa_re.compile(r'(?<![\d.])(\d{1,3}(?:\.\d{1,3}){2,})(?![\d.])')
# "KS B ISO 22559-1의 5.3.1" cites a clause of a standard, not of this annex.
_SA_STANDARD_BEFORE = _sa_re.compile(r'(?:KS|ISO|IEC|EN|JIS|ASME|IEEE|NFPA|UL|ANSI|BS|DIN)\b[^\n。.]{0,30}$')
_SA_MAX_ITEMS = 12
_sa_input = _sa_contextvars.ContextVar('lawjudge_same_annex_input', default=None)

_sa_annex_references_before = annex_references

def _sa_same_annex_items(text, law_name, caption, own_item, taken):
    number = str(int(caption[1])); branch = str(int(caption[2])) if caption[2] else ''
    label = '별표 ' + number + ('의' + branch if branch else '')
    result = []
    for match in _SA_ITEM.finditer(text):
        item = match[1]
        if item == own_item or any(s < match.end() and match.start() < e for s, e in taken):
            continue
        line_start = text.rfind('\n', 0, match.start()) + 1
        before = text[line_start:match.start()]
        if not before.strip():
            continue  # a heading that defines the item, not a citation
        if _SA_STANDARD_BEFORE.search(before) or _sa_re.search(r'별\s*표\s*\d', before[-20:]):
            continue
        result.append({'law_name': law_name, 'article': label, 'paragraph': '', 'item': item,
                       'annex_number': number, 'annex_branch': branch, 'reference_kind': 'annex',
                       'reference_text': item, 'start': match.start(), 'end': match.end(),
                       'resolution': 'same_annex_item'})
    return result

def annex_references(text, law_name, aliases=None):
    found = _sa_annex_references_before(text, law_name, aliases)
    state = _sa_input.get()
    if not state or not text or text not in state['texts'] or state['count'] >= _SA_MAX_ITEMS:
        return found
    caption = _SA_CAPTION.match(text) or state['caption']
    if not caption:
        return found
    taken = [(r['start'], r['end']) for r in found]
    seen = {r.get('item') for r in found}
    for ref in _sa_same_annex_items(text, law_name, caption, state['own'], taken):
        if ref['item'] in seen or ref['item'] in state['items']:
            continue
        if state['count'] >= _SA_MAX_ITEMS:
            break
        seen.add(ref['item']); state['items'].add(ref['item']); state['count'] += 1
        found.append(ref)
    return found

# Fetched annex excerpts begin with lines the app writes itself: an optional "[조회 안내] …" note and the
# "별표 22 엘리베이터 안전기준(제4조제1호 관련)" caption. Citations in those lines (the annex's own number, the
# article that delegates it) are not citations made by the provision and must not be chased.
_SA_GENERATED = _sa_re.compile(r'^(?:\[조회 안내\][^\n]*(?:\n|$))?(?:별표 \d{1,4}(?:의\d{1,2})? [^\n]*(?:\n|$))?')

def _sa_drop_generated(text, refs):
    state = _sa_input.get()
    if not text or (state and text in state['texts']):
        return refs
    end = _SA_GENERATED.match(text).end()
    return [r for r in refs if not (isinstance(r.get('start'), int) and r['start'] < end)] if end else refs

_sa_citation_refs_before = citation_refs

def citation_refs(text, law_name, aliases=None):
    return _sa_drop_generated(text, _sa_citation_refs_before(text, law_name, aliases))

_sa_annex_references_with_items = annex_references

def annex_references(text, law_name, aliases=None):
    return _sa_drop_generated(text, _sa_annex_references_with_items(text, law_name, aliases))

_sa_retrieve_before = retrieve

def retrieve(provider, client, amendment, context, hints, limits):
    old, new = amendment.old_text or '', amendment.new_text or ''
    texts = {t for t in (old, new, context.get('related_old_text', ''), context.get('related_new_text', '')) if t}
    caption = _SA_CAPTION.match(old) or _SA_CAPTION.match(new)
    own = (amendment.article_id or '').split()[0] if amendment.article_id else ''
    token = _sa_input.set({'texts': texts, 'caption': caption, 'own': own, 'items': set(), 'count': 0})
    try:
        return _sa_retrieve_before(provider, client, amendment, context, hints, limits)
    finally:
        _sa_input.reset(token)
