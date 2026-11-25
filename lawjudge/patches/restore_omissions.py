# Restores the proposed text of a 신구조문대비표 row from its current (left) column.
# In the proposed column a run of dashes (----) and "(현행과 같음)" stand for the
# current text at that position; only changed or added words are written out.
# Lines of the two columns are aligned first, then each proposed line is aligned
# to its current line word by word (words are also split at brackets and quotes):
# a placeholder takes one or more whole current words, written words are kept
# exactly, and a written word that shares its start or ending with the current word
# next to it replaces that word (6955에 → 8102-2에, 이내 → 이상). When a written word
# touching a placeholder is only the first part of the current word (광역시 / 광역시의),
# the rest of the current word stays. Where a purely inserted phrase could sit at more
# than one place the line is reported as uncertain instead of guessed.
# "가) ∼ 라) (현행과 같음)" takes the whole block of current items 가)…라). Text the
# current column itself omits, "(생 략)", cannot be restored here and is reported.
import re as _ro_re

_RO_PLACEHOLDER = _ro_re.compile(r'[-‐‑–—―─━]{3,}|\(\s*현\s*행\s*과\s*같\s*음\s*\)')
_RO_OMITTED = _ro_re.compile(r'\(\s*생\s*략\s*\)')
_RO_DASH = _ro_re.compile(r'[-‐‑–—―─━]{3,}')
_RO_RANGE = _ro_re.compile(r'^\s*(\S+?)\s*[∼~～]\s*(\S+?)\s*\(\s*현\s*행\s*과\s*같\s*음\s*\)\s*$')
# Split points inside a written word: around an opening bracket/quote, after a closing
# one, and before trailing sentence punctuation.
_RO_SPLIT = _ro_re.compile(r'(?<=\S)(?=[(\[「『“‘<〈])|(?<=[(\[「『“‘<〈])(?=\S)|(?<=[)\]」』”’>〉])(?=\S)|(?<=[^.,:;\s])(?=[.,:;]+$)')
# A written word costs more than a current word it replaces, so current words next to
# a written change are treated as replaced only when the two words visibly correspond.
_RO_INS, _RO_DEL = 3.0, 1.0


def _ro_words(text):
    """[(token, attached_to_previous)] — words split further at brackets, quotes and final punctuation."""
    out = []
    for m in _ro_re.finditer(r'\S+', text):
        for k, part in enumerate(p for p in _RO_SPLIT.split(m.group(0)) if p):
            out.append((part, k > 0))
    return out


def _ro_tokens(line):
    """Proposed line → ('P', glued_left, glued_right) placeholders and ('L', word, attached) written words."""
    tokens, pos = [], 0
    for m in _RO_PLACEHOLDER.finditer(line):
        before = line[pos:m.start()]
        for k, (w, attached) in enumerate(_ro_words(before)):
            glued = k == 0 and pos > 0 and not before[:1].isspace()
            tokens.append(('L', w, attached or glued))
        glued_left = m.start() > 0 and not line[m.start() - 1].isspace()
        glued_right = m.end() < len(line) and not line[m.end()].isspace()
        tokens.append(('P', glued_left, glued_right))
        pos = m.end()
    rest = line[pos:]
    for k, (w, attached) in enumerate(_ro_words(rest)):
        glued = k == 0 and pos > 0 and not rest[:1].isspace()
        tokens.append(('L', w, attached or glued))
    return tokens


def _ro_affix(written, current):
    pre = 0
    while pre < min(len(written), len(current)) and written[pre] == current[pre]:
        pre += 1
    suf = 0
    while suf < min(len(written), len(current)) - pre and written[-1 - suf] == current[-1 - suf]:
        suf += 1
    return pre, suf


def _ro_sub_cost(written, current):
    """Cost of a written word replacing a current word; None when they do not correspond."""
    if written == current:
        # Identical words anchor the alignment: preferring them keeps a placeholder from
        # swallowing a word the proposed column wrote out unchanged.
        return -0.5
    pre, suf = _ro_affix(written, current)
    if pre + suf == 0:
        return None
    return max(0.5, min(2.9, _RO_INS * (1 - (pre + suf) / max(len(written), len(current)))))


def _ro_align(old_words, tokens, late):
    """Word alignment. `late` flips every tie so that two runs reveal ambiguous placements.
    Returns (cost, per-token alignment): P → (i, j) span of current words, L → index of the
    replaced current word or None when inserted."""
    n, INF = len(old_words), float('inf')
    better = (lambda a, b: a <= b + 1e-9) if late else (lambda a, b: a < b - 1e-9)
    prev = [j * _RO_DEL for j in range(n + 1)]
    back = []
    for tok in tokens:
        cur, ptr = [INF] * (n + 1), [None] * (n + 1)
        if tok[0] == 'P':
            best, arg = INF, None
            for j in range(1, n + 1):
                if better(prev[j - 1], best):
                    best, arg = prev[j - 1], j - 1
                cur[j], ptr[j] = best, ('w', arg)
        else:
            word = tok[1]
            cur[0], ptr[0] = prev[0] + _RO_INS, ('ins', 0)
            for j in range(1, n + 1):
                best = (prev[j] + _RO_INS, ('ins', j))
                o = (cur[j - 1] + _RO_DEL, ('del', j - 1))
                if better(o[0], best[0]):
                    best = o
                sub = _ro_sub_cost(word, old_words[j - 1][0])
                if sub is not None and better(prev[j - 1] + sub, best[0]):
                    best = (prev[j - 1] + sub, ('sub', j - 1))
                cur[j], ptr[j] = best
        back.append(ptr)
        prev = cur
    end, best = None, INF
    for j in range(n + 1):
        v = prev[j] + (n - j) * _RO_DEL
        if better(v, best):
            end, best = j, v
    if end is None or best == INF:
        return INF, None
    align, j = [None] * len(tokens), end
    for t in range(len(tokens) - 1, -1, -1):
        if back[t][j] is None:
            return INF, None
        kind, i = back[t][j]
        while kind == 'del':
            j = i
            kind, i = back[t][j]
        if kind == 'w':
            if i is None:
                return INF, None
            align[t] = (i, j)
        elif kind == 'sub':
            align[t] = i
        j = i
    return best, align


def _ro_render(old_words, tokens, align):
    """Returns (text, fills, broken): broken when a filled stretch begins or ends in the middle
    of something the current column wrote as one piece (군 + (郡)) but its neighbour there is
    no longer that current word — a sign the written words were read as replacing text that
    they were actually inserted in front of."""
    parts, fills, broken = [], [], False  # parts: [text, attached]
    n = len(old_words)
    for t, tok in enumerate(tokens):
        if tok[0] == 'L':
            parts.append([tok[1], tok[2]])
            continue
        i, j = align[t]
        covered = [list(w) for w in old_words[i:j]]
        # A placeholder written directly against text (glued) may legitimately split a word.
        if i > 0 and old_words[i][1] and not tok[1] and not (parts and parts[-1][0] == old_words[i - 1][0]):
            broken = True
        if j < n and old_words[j][1] and not tok[2] and not (
                t + 1 < len(tokens) and tokens[t + 1][0] == 'L' and tokens[t + 1][1] == old_words[j][0]):
            broken = True
        # A written word glued in front of this placeholder that is only the first part of
        # the current word it replaced keeps the rest of that word (광역시 + 의).
        if t > 0 and tokens[t - 1][0] == 'L' and tok[1] and isinstance(align[t - 1], int):
            written, current = tokens[t - 1][1], old_words[align[t - 1]][0]
            if current.startswith(written) and len(current) > len(written):
                covered.insert(0, [current[len(written):], True])
        # Likewise a written word glued after the placeholder that is only the end of the
        # current word keeps its start.
        if t + 1 < len(tokens) and tokens[t + 1][0] == 'L' and tok[2] and isinstance(align[t + 1], int):
            written, current = tokens[t + 1][1], old_words[align[t + 1]][0]
            if current.endswith(written) and len(current) > len(written):
                covered.append([current[:-len(written)], False])
        fills.append(' '.join(w for w, _ in covered))
        parts.extend(covered)
    out = ''
    for text, attached in parts:
        out += text if (attached or not out) else ' ' + text
    return out, fills, broken


def _ro_line_cost(old, new):
    """Word-level cost of pairing a proposed line with a current line (used to align lines)."""
    cost, _ = _ro_align(_ro_words(old), _ro_tokens(new), False)
    return cost


def _ro_line(old, new):
    """Restores one proposed line from its paired current line. Returns (restored line, fills, ambiguous)."""
    if not _RO_PLACEHOLDER.search(new):
        return new, [], False
    old_words, tokens = _ro_words(old), _ro_tokens(new)
    _, align = _ro_align(old_words, tokens, False)
    if align is None:
        return new, [], False
    text, fills, broken = _ro_render(old_words, tokens, align)
    _, late = _ro_align(old_words, tokens, True)
    ambiguous = late is not None and _ro_render(old_words, tokens, late)[0] != text
    # Dash length says nothing about how much current text it stands for, so it is not used.
    ambiguous = ambiguous or broken
    return _ro_re.match(r'\s*', new).group(0) + text, fills, ambiguous


def _ro_label(line):
    m = _ro_re.match(r'\s*(\S+?[.)])', line)
    return m.group(1) if m else ''


def _ro_expand_ranges(old_lines, new_lines):
    """"가) ∼ 라) (현행과 같음)" → the current lines from item 가) up to the end of item 라)."""
    labels = [_ro_label(l) for l in old_lines]
    out = []
    for line in new_lines:
        m = _RO_RANGE.match(line)
        first, last = (m.group(1), m.group(2)) if m else ('', '')
        if m and first in labels and last in labels and labels.index(first) <= labels.index(last):
            a, b = labels.index(first), labels.index(last)
            # Item 라) runs until the next line that starts an item of the same kind.
            kind = _ro_re.sub(r'[^.)]', '', last)
            b += 1
            while b < len(old_lines) and not (labels[b] and _ro_re.sub(r'[^.)]', '', labels[b]) == kind):
                if _ro_re.match(r'\s*<\s*[신삭]\s*[설제]\s*>', old_lines[b]):
                    break
                b += 1
            out.append(('block', old_lines[a:b], line))
        else:
            out.append(('line', line, line))
    return out


def restore_proposed(old, new, max_pairs=1_000_000):
    """Returns {'text', 'restored', 'fills', 'uncertain', 'unresolved', 'notes'}; text == new when nothing to restore."""
    old, new = str(old or ''), str(new or '')
    result = {'text': new, 'restored': False, 'fills': [], 'uncertain': [], 'unresolved': [], 'notes': [], 'lines': []}
    if not old.strip() or not _RO_PLACEHOLDER.search(new):
        return result
    if len(old.split()) * len(new.split()) > max_pairs:
        result['notes'].append('조문이 길어 줄표·(현행과 같음)을 현행 문구로 복원하지 못했습니다.')
        return result
    old_lines = old.split('\n')
    items = _ro_expand_ranges(old_lines, new.split('\n'))
    A, B = len(items), len(old_lines)
    memo = {}
    def pair(a, b):
        if (a, b) not in memo:
            memo[(a, b)] = _ro_line_cost(old_lines[b], items[a][1])
        return memo[(a, b)]
    def add_cost(a):
        kind, value, _ = items[a]
        if kind == 'block':
            return 10 ** 6
        return len(value.split()) * _RO_INS + (10 ** 6 if _RO_PLACEHOLDER.search(value) else 0)
    def drop_cost(b):
        return max(1, len(old_lines[b].split())) * _RO_DEL
    INF = float('inf')
    D = [[INF] * (B + 1) for _ in range(A + 1)]
    P = [[None] * (B + 1) for _ in range(A + 1)]
    D[0][0] = 0
    for b in range(1, B + 1):
        D[0][b], P[0][b] = D[0][b - 1] + drop_cost(b - 1), 'drop'
    for a in range(1, A + 1):
        D[a][0], P[a][0] = D[a - 1][0] + add_cost(a - 1), 'add'
        kind, value, _ = items[a - 1]
        for b in range(1, B + 1):
            options = [(D[a - 1][b] + add_cost(a - 1), 'add'), (D[a][b - 1] + drop_cost(b - 1), 'drop')]
            if kind == 'block':
                if b >= len(value) and old_lines[b - len(value):b] == value:
                    options.append((D[a - 1][b - len(value)], 'pair'))
            else:
                options.append((D[a - 1][b - 1] + pair(a - 1, b - 1), 'pair'))
            D[a][b], P[a][b] = min(options, key=lambda o: o[0])
    lines, sources, a, b = [], [], A, B
    while a > 0:
        step = P[a][b]
        if step == 'drop':
            b -= 1
            continue
        kind, value, written = items[a - 1]
        if step == 'add':
            text = value if kind == 'line' else written
            if _RO_PLACEHOLDER.search(text):
                result['unresolved'].append('대응하는 현행 문구를 찾지 못한 줄: ' + text.strip())
                text = _RO_PLACEHOLDER.sub('[현행 문구 확인 필요]', text)
            lines.append(text)
            sources.append((written if kind == 'block' else value, None))
            a -= 1
            continue
        if kind == 'block':
            lines.append('\n'.join(value))
            sources.append((written, '\n'.join(value)))
            result['fills'].append('\n'.join(value))
            b -= len(value)
        else:
            text, fills, ambiguous = _ro_line(old_lines[b - 1], value)
            result['fills'].extend(f for f in fills if f.strip())
            if _RO_PLACEHOLDER.search(text):
                result['unresolved'].append('대응하는 현행 문구를 찾지 못한 줄: ' + value.strip())
                text = _RO_PLACEHOLDER.sub('[현행 문구 확인 필요]', text)
            elif ambiguous:
                # Do not hand over a guessed placement: keep the written line and show its current line.
                result['uncertain'].append({'current': old_lines[b - 1].strip(), 'proposed': value.strip()})
                text = value + ' 〔새 문구 위치 확인 필요 · 이 줄의 현행: ' + old_lines[b - 1].strip() + '〕'
            lines.append(text)
            sources.append((value, old_lines[b - 1]))
            b -= 1
        a -= 1
    lines.reverse()
    sources.reverse()
    result['lines'] = [{'text': t, 'written': w, 'current': c} for t, (w, c) in zip(lines, sources)]
    result['fills'].reverse()
    result['uncertain'].reverse()
    text = '\n'.join(lines)
    for line in text.split('\n'):
        if _RO_OMITTED.search(line):
            result['unresolved'].append('현행 칸에도 생략된 부분: ' + line.strip())
    result.update(text=text, restored=True)
    if result['uncertain']:
        result['notes'].append('새로 끼워 넣은 문구의 위치가 하나로 정해지지 않는 줄이 있습니다. 해당 줄은 현행·개정안 원문을 직접 대조해야 합니다.')
    if any(u.startswith('현행 칸에도') for u in result['unresolved']):
        result['notes'].append('현행 칸에도 "(생 략)"으로 되어 있어 복원하지 못한 부분이 있습니다(공식 원문 확인 필요).')
    return result
