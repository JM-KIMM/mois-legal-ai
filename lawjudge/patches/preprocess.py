"""HWPX -> source-preserving JSON -> selected legal provisions.

No regulation classification or dash reconstruction is performed here.
Review opinions are archived separately and never given to the judgment LLM.
"""
import hashlib
import json
import re
import sys
import subprocess
import tempfile
import os
from pathlib import Path
from ingestion.parsers import parse_document, safe_zip, SafeET, DocumentError
from core.models import Amendment,ParsedDocument,Table,Cell
from local_app.cancellation import check, report
from analysis.references import input_context,legal_date_hints

BOUNDARY = re.compile(r'(?m)^\s*(제\d+조(?:의\d+)?)(?=[\s(（])|^\s*(\d+(?:\.\d+){1,})(?=\s)')
ANNEX_HEADING = re.compile(r'^\s*\[?별표\s*\d+(?:의\s*\d+)?\s*\]?[^\n]*$')
GROUPING_VERSION = 'annex-context-v1'

def group_existing_rows(entries):
    """Regroup legacy saved rows, retaining original indices for syntheses."""
    import copy
    def title_only(row):
        old,new=(str(row.get(k) or '').strip() for k in ('old_text','new_text'))
        identity=str(row.get('article_id') or '')
        if header(old)==header(new)=='부칙' and header(identity)=='부칙':return True
        return (not identity or bool(ANNEX_HEADING.fullmatch(identity.strip()))) and bool(old or new) and all(
            not text or ANNEX_HEADING.fullmatch(text) for text in (old,new)) and (not old or not new or header(old)==header(new))
    def section(row):return row.get('document_context',{}).get('source',{}).get('section') or row.get('source_section','')
    output=[];caption=None
    for index,entry in enumerate(entries):
        row=entry.model_dump() if hasattr(entry,'model_dump') else entry
        if title_only(row):caption=row;continue
        if caption and ((section(caption) and section(row) and section(caption)!=section(row)) or
                not re.match(r'^(?:\d+(?:\.\d+)+|제\s*\d+조)',str(row.get('article_id') or ''))):caption=None
        if caption:
            row=copy.deepcopy(row)
            lengths={side:len(row.get(side) or '') for side in ('old_text','new_text')}
            for side in ('old_text','new_text'):
                text,heading=row.get(side),caption.get(side)
                if text and heading and not text.lstrip().startswith(heading.strip()):row[side]=heading.strip()+'\n'+text
            title=(caption.get('new_text') or caption.get('old_text')).strip()
            if title not in (row.get('article_title') or ''):row['article_title']=' · '.join(filter(None,[title,row.get('article_title')]))
            context=row.setdefault('document_context',{})
            source=context.setdefault('source',{})
            prior=caption.get('document_context',{}).get('source',{})
            for side in ('old_text','new_text'):_shift_old_colors(source,prior,len(row.get(side) or '')-lengths[side],side)
            source['rows']=sorted(set(prior.get('rows',[])+source.get('rows',[])))
            source['cells']=prior.get('cells',[])+source.get('cells',[])
            source.update(annex_heading=title,grouping_version='annex-context-compat-v1')
        output.append((index,row))
    return output

def engine_directory():
    base = Path(sys._MEIPASS).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[2]
    return base/'local-model/document-engine'

def run_engine(data, suffix, mode='text'):
    directory = engine_directory()
    with tempfile.TemporaryDirectory(prefix='lawjudge-document-') as folder:
        source, output = Path(folder)/('input'+suffix), Path(folder)/'result.json'
        source.write_bytes(data)
        env = dict(os.environ, KORDOC_OFFLINE='1', KORDOC_MODEL_CACHE=str(directory/'models'))
        process = subprocess.Popen([str(directory/'node.exe'),str(directory/'extract.mjs'),str(source),str(output),mode],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            import time
            start=time.monotonic()
            while True:
                check()
                try:
                    out, err=process.communicate(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic()-start>120:
                        raise DocumentError('문서 추출 시간 제한을 초과했습니다.')
            if process.returncode or not output.is_file():
                raise DocumentError('kordoc 문서 추출에 실패했습니다. 문서 형식과 로컬 엔진 설치 상태를 확인해 주세요.')
            return json.loads(output.read_text(encoding='utf-8'))
        finally:
            if process.poll() is None:process.kill()
            process.communicate()

def apply_engine_tables(doc, data, parsed):
    by_id={}
    with safe_zip(data) as archive:
        for name in sorted(n for n in archive.namelist() if re.fullmatch(r'Contents/section\d+\.xml',n)):
            root=SafeET.fromstring(archive.read(name))
            for index, table in enumerate(root.findall('.//{*}tbl'),1):
                by_id[table.get('id')]=f'{name}/표{index}'
    mapped=0
    for block in parsed['blocks']:
        table=block.get('table')
        if not table:continue
        section=by_id.get(table.get('sourceId'))
        target=next((t for t in doc.tables if t.section==section),None)
        if target is None:continue
        rows=sorted({c.row for c in target.cells})
        if len(table['cells'])!=len(rows):
            rows=[r for r in rows if any(c.text.strip() for c in target.cells if c.row==r)]
        if len(table['cells'])!=len(rows):
            raise DocumentError('원본과 추출 표의 행 위치가 일치하지 않습니다.')
        row_map={row:index for index,row in enumerate(rows)}
        for cell in target.cells:
            if cell.row not in row_map:
                continue
            try:source=table['cells'][row_map[cell.row]][cell.col]
            except IndexError:raise DocumentError('원본과 추출 표의 셀 위치가 일치하지 않습니다.')
            cell.text=source.get('text','')
        mapped+=1
    if mapped!=len(doc.tables):
        raise DocumentError('일부 표를 원본 셀 위치에 연결하지 못했습니다.')

def header(text):
    return re.sub(r'\s+', '', text)

def layout(table):
    for row in sorted({c.row for c in table.cells}):
        cells = [c for c in table.cells if c.row == row]
        old = next((c.col for c in cells if header(c.text) in {'현행','현행규정','현행원문'}), None)
        new = next((c.col for c in cells if header(c.text) in {'개정안','제정안','개정규정','개정안원문','제정안원문'}), None)
        if new is not None:
            return row, old, new
    return None

def ocr_image(data, suffix):
    result=run_engine(data,suffix,'ocr')
    lines=[line for page in result.get('ocrLines',[]) for line in page.get('lines',[])]
    text='\n'.join(line['text'] for line in lines) or result.get('markdown','').strip()
    if not text:
        raise DocumentError('이미지에서 조문을 읽지 못했습니다. 텍스트가 포함된 HWPX를 사용해 주세요.')
    return {'engine':'kordoc-ppocr-v5-korean','text':text,'lines':lines,'pages':result.get('ocrLines',[])}

def document_from_ir(parsed,filename):
    tables=[]
    def visit(blocks):
        for block in blocks:
            raw=block.get('table')
            if not raw:continue
            section=f'kordoc/block-table-{len(tables)+1}';cells=[]
            for row_no,row in enumerate(raw.get('cells',[])):
                for col_no,cell in enumerate(row):
                    if cell.get('colSpan',1)==0 or cell.get('rowSpan',1)==0:continue
                    cells.append(Cell(row=row_no,col=col_no,text=cell.get('text',''),row_span=cell.get('rowSpan',1),col_span=cell.get('colSpan',1)))
            tables.append(Table(section=section,cells=cells))
            for row in raw.get('cells',[]):
                for cell in row:visit(cell.get('blocks',[]))
    visit(parsed.get('blocks',[]))
    warnings=[w.get('message',str(w)) if isinstance(w,dict) else str(w) for w in parsed.get('warnings',[])]
    return ParsedDocument(source_file=filename,text=parsed.get('markdown',''),tables=tables,warnings=warnings)


def prepare(data, filename, data_dir):
    check()
    digest=hashlib.sha256(data).hexdigest()
    report('extracting',filename=filename,detail='문서의 본문과 표를 추출하고 있습니다.')
    is_hwpx=filename.lower().endswith('.hwpx')
    if is_hwpx:
        doc = parse_document(data, filename, 'example')
        parsed=run_engine(data,'.hwpx')
        apply_engine_tables(doc,data,parsed)
    else:
        parsed=run_engine(data,'.hwp')
        doc=document_from_ir(parsed,filename)
    source_colors=_extract_source_colors(data,doc) if is_hwpx else {}
    tables = [t for t in doc.tables if layout(t)]
    if not tables:
        raise DocumentError('현행·개정안 또는 제정안 표를 찾지 못했습니다. 조문이 들어 있는 표를 확인해 주세요.')
    ocr = []
    # Map every picture back to its source cell before processing. A figure in
    # the cover sheet is irrelevant to the judgment and is never OCR'd.
    if is_hwpx:
        with safe_zip(data) as archive:
            for name in sorted(n for n in archive.namelist() if re.fullmatch(r'Contents/section\d+\.xml',n)):
                check()
                root = SafeET.fromstring(archive.read(name))
                for index, xml_table in enumerate(root.findall('.//{*}tbl'),1):
                    section = f'{name}/표{index}'
                    table = next((t for t in tables if t.section == section),None)
                    if table is None:
                        continue
                    _, old_col, new_col = layout(table)
                    for cell in xml_table.findall('./{*}tr/{*}tc'):
                        addr = cell.find('./{*}cellAddr')
                        if addr is None:
                            continue
                        row, col = int(addr.get('rowAddr','0')), int(addr.get('colAddr','0'))
                        if col not in {old_col,new_col}:
                            continue
                        target = next((c for c in table.cells if c.row==row and c.col==col),None)
                        for picture in cell.findall('.//{*}pic'):
                            image = picture.find('.//{*}img')
                            ref = image.get('binaryItemIDRef') if image is not None else None
                            member = next((n for n in archive.namelist() if n.startswith('BinData/') and Path(n).stem == ref),None)
                            if member is None or target is None:
                                raise DocumentError('조문 표에 연결을 확인할 수 없는 이미지가 있습니다.')
                            report('extracting',detail='문서 이미지에서 글자를 인식하고 있습니다.')
                            image_bytes=archive.read(member)
                            result = ocr_image(image_bytes,Path(member).suffix)
                            target.text += '\n'+result['text']
                            ocr.append(dict(section=section,row=row,col=col,image=member,image_sha256=hashlib.sha256(image_bytes).hexdigest(),**result))
    report('aligning',detail='현행·개정안과 조문 번호를 정리하고 있습니다.')
    law_name = filename.rsplit('.',1)[0]
    for table in doc.tables:
        label = next((c for c in table.cells if header(c.text)=='1.법령명'),None)
        if label:
            value = next((c.text for c in table.cells if c.row == label.row and c.col>label.col),None)
            if value:
                law_name = value
                break
    selected, excluded, items = [], [], []
    for table in tables:
        first, old_col, new_col = layout(table)
        group = None
        annex_context = None
        annex_used = False
        def flush():
            nonlocal group
            if not group:
                return
            old, new = '\n'.join(group['old']).strip(), '\n'.join(group['new']).strip()
            # A shared structural caption alone does not supply a missing
            # current/proposed provision in a one-sided row.
            if group.get('annex_title') and group['id']!=group['annex_title'] and annex_context:
                if annex_context['old'].strip() and header(old)==header(annex_context['old']):old=''
                if annex_context['new'].strip() and header(new)==header(annex_context['new']):new=''
            if old or new:
                source_cells=[{'section':table.section,'row':c.row,'col':c.col,
                    'row_span':c.row_span,'col_span':c.col_span,'side':'old_text' if c.col==old_col else 'new_text'}
                    for c in table.cells if c.row in group['rows'] and c.col in {old_col,new_col}]
                images=[o for o in ocr if o['section']==table.section and o['row'] in group['rows'] and o['col'] in {old_col,new_col}]
                confidences=[line['confidence'] for image in images for line in image.get('lines',[]) if isinstance(line.get('confidence'),(float,int))]
                source_info={'file':filename,'sha256':digest,'section':table.section,'rows':group['rows'],'cells':source_cells,
                    'grouping_version':GROUPING_VERSION,'annex_heading':group.get('annex_title',''),
                    'extraction_method':'text_with_image_ocr' if images else 'text',
                    'ocr_image_count':len(images),'ocr_min_confidence':min(confidences) if confidences else None,
                    'ocr_confidence_is_legal_accuracy':False}
                context=input_context(law_name,group['id'],old,new,source_info)
                source_info['formatting']={side:_group_source_colors(text,source_info,source_colors,side) for side,text in [('old_text',old),('new_text',new)]}
                context['source']=source_info
                if confidences and min(confidences)<.9:
                    context['quality_notes']=['OCR 인식 신뢰도가 낮은 구간이 있습니다. 조문·항·호 번호와 부정·예외 문구를 원본과 대조해야 합니다.']
                entry = {'article_id':group['id'],'article_title':group.get('annex_title',''),'old_text':old or None,'new_text':new or None,
                         'source_section':table.section,'source_rows':group['rows'],'document_context':context}
                selected.append(entry)
                items.append(Amendment(law_name=law_name,article_id=group['id'],article_title=group.get('annex_title',''),old_text=old or None,
                    new_text=new or None,source_file=filename,source_section=table.section,document_context=context))
            group = None
        def preserve_unattached_heading():
            nonlocal group
            if annex_context and not annex_used and header(annex_context['old'])!=header(annex_context['new']):
                group={'id':annex_context['title'],'annex_title':annex_context['title'],
                       'old':[annex_context['old']] if annex_context['old'] else [],
                       'new':[annex_context['new']] if annex_context['new'] else [],
                       'rows':[annex_context['row']]}
                flush()
        for row in sorted({c.row for c in table.cells if c.row>first}):
            check()
            cells = [c for c in table.cells if c.row==row]
            old = next((c.text for c in cells if c.col==old_col),'')
            new = next((c.text for c in cells if c.col==new_col),'')
            for c in cells:
                if c.col not in {old_col,new_col} and c.text:
                    excluded.append({'section':table.section,'row':row,'col':c.col,'text':c.text})
            # An annex caption is context for the provisions below it, not a
            # comparison of two identical titles. Keep its source row on each
            # child provision; never take context from the opinion column.
            if ((ANNEX_HEADING.fullmatch((new or old).strip()) or header(new or old)=='부칙')
                    and all(not text.strip() or ANNEX_HEADING.fullmatch(text.strip()) or header(text)=='부칙' for text in (old,new))):
                flush()
                preserve_unattached_heading()
                annex_context={'old':old,'new':new,'row':row,'title':(new or old).strip()}
                annex_used = False
                continue
            # New enactments may store the whole bill in a single cell.
            if old_col is None:
                positions = list(BOUNDARY.finditer(new))
                if positions:
                    flush()
                    for i, match in enumerate(positions):
                        part = new[match.start():positions[i+1].start() if i+1<len(positions) else len(new)]
                        group={'id':match.group(1) or match.group(2),'old':[],
                               'new':([annex_context['new']] if annex_context and annex_context['new'] else [])+[part],
                               'rows':([annex_context['row']] if annex_context else [])+[row],
                               'annex_title':annex_context['title'] if annex_context else ''}
                        if annex_context:annex_used = True
                        flush()
                    continue
            start = BOUNDARY.match(new) or BOUNDARY.match(old)
            annex = re.match(r'^\[?별표\s*\d+',new or old)
            if start or annex:
                flush()
            if group is None:
                if not old.strip() and not new.strip():
                    continue
                group={'id':(start.group(1) or start.group(2)) if start else (new or old).split('\n')[0][:70],
                       'old':[annex_context['old']] if annex_context and annex_context['old'] else [],
                       'new':[annex_context['new']] if annex_context and annex_context['new'] else [],
                       'rows':[annex_context['row']] if annex_context else [],
                       'annex_title':annex_context['title'] if annex_context else ''}
                if annex_context:annex_used = True
            group['old'].append(old)
            group['new'].append(new)
            group['rows'].append(row)
        flush()
        preserve_unattached_heading()
    if not items:
        raise DocumentError('표에서 분석할 조문을 찾지 못했습니다.')
    check()
    directory = Path(data_dir)/'preprocessed'
    directory.mkdir(parents=True,exist_ok=True)
    artifact = directory/(digest+'.json')
    document = {'version':3,'grouping_version':GROUPING_VERSION,'source_file':filename,'source_sha256':digest,
        'method':('kordoc-hwpx-with-local-ocr' if ocr else 'kordoc-hwpx') if is_hwpx else 'kordoc-hwp',
        'engine':{'name':'kordoc','version':parsed.get('tool',{}).get('version','4.22.15'),'offline':True},
        'document_tools':{'operations':parsed.get('tool',{}).get('operations',['parse']),
                          'source_chunks':len(parsed.get('chunks',[])),'selected_legal_units':len(items),
                          'llm_access':'current_and_proposed_columns_only'},
        'raw_parse':parsed,
        'law_name':law_name,'tables':[t.model_dump() for t in doc.tables],
        'ocr':ocr,'warnings':doc.warnings,
        'document_date_hints':legal_date_hints(doc.text),
        'date_hint_policy':'명시된 시행·공포 날짜 후보만 보관합니다. 파일 수정일이나 개정 주석의 최대 날짜를 시행일로 사용하지 않습니다.',
        'excluded_review_opinions':excluded,'llm_input':selected,
        'notes':['줄표와 생략 표시는 원문 그대로 보존하며 LLM이 현행 조문과 함께 읽습니다.',
                 '작성자 검토의견과 표지의 분류·담당자 정보는 판단 LLM에 전달하지 않습니다.']}
    temporary = artifact.with_suffix('.tmp')
    temporary.write_text(json.dumps(document,ensure_ascii=False,indent=2),encoding='utf-8')
    check()
    temporary.replace(artifact)
    return doc, items, {'method':document['method'],'path':str(artifact),'articles':len(items),'ocr_images':len(ocr)}
