# Appended to ingestion.preprocess. Review only provisions whose proposed
# (개정안) text carries an original blue mark in the source HWPX.
# Documents without any blue mark in the proposed column are reviewed in full.
_prepare_before_blue_only = prepare

def _blue_context(item):
    context = getattr(item, 'document_context', None)
    if hasattr(context, 'model_dump'):
        context = context.model_dump()
    return context if isinstance(context, dict) else {}

def _has_proposed_blue(item):
    context = _blue_context(item)
    source = context.get('source') or {}
    formatting = (source.get('formatting') or {}).get('new_text') or {}
    if formatting.get('provenance') != 'hwpx_charPrIDRef':
        return False
    text = str(getattr(item, 'new_text', None) or '')
    cutoff = 0
    heading = str(source.get('annex_heading') or '').strip()
    # A blue annex caption copied in front of each child provision does not
    # mark the child itself, unless the row is the caption on its own.
    if heading and str(getattr(item, 'article_id', '') or '').strip() != heading:
        at = text.find(heading)
        if at != -1 and not text[:at].strip():
            cutoff = at + len(heading)
    return any(str(span.get('text') or '').strip() and int(span.get('end', 0)) > cutoff
               for span in formatting.get('ranges') or [])

def _attach_unreviewed_context(kept, skipped, limit=4000):
    """Articles left out of review stay available as reference context for the reviewed ones."""
    for item in kept:
        context = getattr(item, 'document_context', None)
        if not isinstance(context, dict):
            continue
        referenced = {str(r.get('article') or '') for r in context.get('references') or [] if isinstance(r, dict)}
        text = str(getattr(item, 'old_text', None) or '') + '\n' + str(getattr(item, 'new_text', None) or '')
        supplied, used = [], 0
        for other in skipped:
            key = str(getattr(other, 'article_id', '') or '').split()[0] if getattr(other, 'article_id', '') else ''
            if not key or not (key in referenced or re.search(r'(?<![\d.])' + re.escape(key) + r'(?![\d])', text)):
                continue
            size = len(other.old_text or '') + len(other.new_text or '')
            if used + size > limit:
                continue
            supplied.append({'law_name': other.law_name, 'article_id': other.article_id, 'old_text': other.old_text,
                             'new_text': other.new_text, 'origin': 'same_document_not_reviewed_no_blue_mark'})
            used += size
        if supplied:
            context['unreviewed_document_articles'] = supplied

def prepare(data, filename, data_dir):
    document, items, info = _prepare_before_blue_only(data, filename, data_dir)
    flags = [_has_proposed_blue(item) for item in items]
    info = dict(info)
    if any(flags):
        kept = [item for item, flag in zip(items, flags) if flag]
        _attach_unreviewed_context(kept, [item for item, flag in zip(items, flags) if not flag])
        skipped = [str(getattr(item, 'article_id', '') or '') for item, flag in zip(items, flags) if not flag]
        info['blue_filter'] = {'applied': True, 'total': len(items), 'kept': len(kept), 'skipped': len(skipped),
                               'skipped_articles': skipped[:300],
                               'rule': '개정안 열에 원본 파란 글자가 있는 조문만 검토'}
        info['articles'] = len(kept)
        items = kept
    else:
        info['blue_filter'] = {'applied': False, 'total': len(items), 'kept': len(items), 'skipped': 0,
                               'rule': '개정안 열에서 파란 글자를 찾지 못해 전체 조문을 검토'}
    return document, items, info
