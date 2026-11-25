# Shared by the export extensions: the three outcomes the result screen shows
# (app.js reviewOutcome) — 규제심사 대상 / 규제심사 비대상 / 판단 보류 — plus, for 판단 보류,
# the concrete items the reviewer has to check (app.js holdItems).
import re as _rv_re

_RV_NOISE = _rv_re.compile(r'^(참조 원문 보관량 한도|직접·간접 인용 \d+개를 확인하지 못했습니다|일부 인용이 원문과 일치하지 않아'
                           r'|별표 PDF|참조 원문 \d+개는 보관했지만)')
_RV_LABELS = {'변경유형 판단에 필요한 원문': '필요한 원문', '변경 부분 확인 필요': '변경 부분',
              '현행 칸도 생략되어 비교 불가': '비교 불가'}

def _rv_get(r, key, default=None):
    value = r.get(key, default) if isinstance(r, dict) else getattr(r, key, default)
    value = default if value is None else value
    return getattr(value, 'value', value)

def _rv_norm(r):
    norm = _rv_get(r, 'norm_analysis') or {}
    if not isinstance(norm, dict):
        norm = norm.model_dump() if hasattr(norm, 'model_dump') else {}
    return norm

def review_outcome(r):
    """(result, detail) — 규제심사 대상 / 규제심사 비대상 / 판단 보류; for a CSV of provisions 행정규제 해당 / 미해당 / 판단 보류."""
    hold = ('판단 보류', '담당자 확인 필요')
    if _rv_get(r, 'model') == 'not_connected':
        return hold
    norm = _rv_norm(r)
    if norm.get('identical_text'):
        # 2026-11-19: current and proposed texts are the same -> nothing changed (no classifier, no AI review).
        return ('규제심사 비대상', '현행과 개정안 동일 → 검토 생략')
    change, reg = _rv_get(r, 'change_type'), _rv_get(r, 'is_administrative_regulation')
    if norm.get('input_mode') == 'regulation_only':
        # A provision judged as it stands (CSV of articles): 행정규제 해당 / 미해당 / 판단 보류.
        if reg == 'yes':
            return ('행정규제 해당', '조문 자체 판단')
        if reg == 'no':
            kind, label = norm.get('non_target_type'), norm.get('non_target_type_label')
            return ('행정규제 미해당', '조문 자체 판단' + (' · 비대상 유형 %s: %s' % (kind, label) if kind and label else ''))
        link = norm.get('classifier') or {}
        if link.get('review_needed'):
            # Neither the classifier nor the reviewer can settle it: both are shown side by side.
            return ('검토 필요', str(link.get('review_label') or ''))
        return hold
    lookup = norm.get('current_lookup') or {}
    if norm.get('input_mode') == 'proposed_only':
        # Proposed text only (current text not read): 비대상 when it is not a regulation, otherwise held.
        if reg == 'no' and not norm.get('hold_reason') and _rv_get(r, 'review_scope') == 'non_target':
            kind, label = norm.get('non_target_type'), norm.get('non_target_type_label')
            return ('규제심사 비대상', '현행 미확인 · 개정안 규제 미해당' + (' · 비대상 유형 %s: %s' % (kind, label) if kind and label else ''))
        return hold
    if norm.get('change_subtype') == 'unclear' or norm.get('hold_reason') or _rv_get(r, 'review_scope') == 'uncertain' or reg not in ('yes', 'no'):
        return hold
    reg_text = '규제 해당' if reg == 'yes' else '규제 미해당'
    if change in ('new', 'strengthened'):
        outcome = ('규제심사 대상', '신설·강화 · 규제 해당') if reg == 'yes' else ('규제심사 비대상', '신설·강화 · 규제 미해당')
    elif change in ('relaxed', 'abolished'):
        outcome = ('규제심사 비대상', '폐지·완화 · ' + reg_text)
    elif change in ('editorial', 'unchanged', 'not_applicable'):
        outcome = ('규제심사 비대상', '실질 변경 없음')
    else:
        return hold
    kind = norm.get('non_target_type')
    if outcome[0] == '규제심사 비대상' and kind and norm.get('non_target_type_label'):
        # 국조실 판단사례 비대상 유형
        outcome = (outcome[0], outcome[1] + ' · 비대상 유형 %s: %s' % (kind, norm['non_target_type_label']))
    elif outcome[0] == '규제심사 비대상' and 'non_target_type' in norm:
        outcome = (outcome[0], outcome[1] + ' · 비대상 유형: 해당 유형 없음')
    source = {'found': ' · 현행: 국가법령정보 조회본', 'absent': ' · 현행에 없는 조문(신설)'}.get(lookup.get('status'))
    return (outcome[0], outcome[1] + source) if source else outcome

def hold_checks(r):
    """For 판단 보류: the hold reason and the specific items to check, one per line."""
    if review_outcome(r)[0] not in ('판단 보류', '검토 필요'):
        return ''
    items, seen = [], set()
    def add(label, text):
        text = _rv_re.sub(r'\s+', ' ', str(text or '')).strip()
        if text and text not in seen:
            seen.add(text)
            items.append(('[' + label + '] ' if label else '') + text)
    for line in str(_rv_norm(r).get('hold_reason') or '').split('\n'):
        add('보류 사유', _rv_re.sub(r'^판단 보류 사유:\s*', '', line.strip()))
    for raw in _rv_get(r, 'missing_information') or []:
        text = _rv_re.sub(r'\s+', ' ', str(raw or '')).strip()
        if not text or _RV_NOISE.search(text):
            continue
        m = _rv_re.match(r'^\[([^\]]+)\]\s*(.*)$', text)
        add(_RV_LABELS.get(m.group(1), m.group(1)) if m else '확인 사항', m.group(2) if m else text)
    if not items:
        add('', 'AI 판단을 확정하지 못했습니다. 판단 사유와 원문을 대조해 주세요.')
    return '\n'.join('· ' + i for i in items)  # not "-": the export's formula guard would prefix it with '
