# Appended to local_app.synthesis (after review_outcome.py). Adds 검토 결과 / 세부 판단 columns
# (규제심사 대상·비대상·판단 보류, as on the result screen) before 규제 여부 in the 종합 CSV.
_synthesis_original_raw_csv = raw_csv

def raw_csv(service, ids):
    data = _synthesis_original_raw_csv(service, ids)
    import csv as _csv, io as _io
    table = list(_csv.reader(_io.StringIO(data.decode('utf-8-sig'))))
    reviews = [row.get('review') or {} for row in load_rows(service, ids)]
    if not table or len(table) - 1 != len(reviews) or '규제 여부' not in table[0]:
        return data  # unexpected shape: keep the original file rather than misalign columns
    at = table[0].index('규제 여부')
    out = _io.StringIO(newline='')
    writer = _csv.writer(out)
    writer.writerow(table[0][:at] + ['검토 결과', '세부 판단'] + table[0][at:])
    for review, line in zip(reviews, table[1:]):
        result, detail = review_outcome(review)
        writer.writerow(line[:at] + [result, detail] + line[at:])
    return ('﻿' + out.getvalue()).encode('utf-8')
