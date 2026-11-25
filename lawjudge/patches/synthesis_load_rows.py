def load_rows(service, ids):
    from ingestion.preprocess import group_existing_rows
    rows=[]
    for run_id in run_ids(ids):
        saved=service.saved_result(run_id)
        for index,item in group_existing_rows(saved['results']):
            rows.append({'id':f'R{len(rows)+1:04d}','run_id':run_id,'index':index,
                         'filename':saved['filename'],'review':item})
    if not rows:raise ValueError('종합할 조문 본문이 없습니다.')
    return rows
