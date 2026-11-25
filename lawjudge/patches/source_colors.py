# Included in ingestion.preprocess. Text colors are presentation metadata,
# never model-generated change classifications.
def _is_source_blue(value):
    if not isinstance(value,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',value):return False
    red,green,blue=(int(value[i:i+2],16) for i in (1,3,5))
    return blue>=128 and blue-red>=60 and blue-green>=30

def _xml_cell_colors(cell,styles,target_text):
    chars=[]
    def visit(node,color=None):
        name=node.tag.rsplit('}',1)[-1]
        if name=='tbl':return
        if name=='run':color=styles.get(node.get('charPrIDRef'),'')
        if name=='t':
            def text_value(part):
                if part.text:chars.extend((ch,color) for ch in part.text)
                for child in part:
                    kind=child.tag.rsplit('}',1)[-1]
                    if kind in {'tab','lineBreak','br'}:chars.append(('\t' if kind=='tab' else '\n',color))
                    else:text_value(child)
                    if child.tail:chars.extend((ch,color) for ch in child.tail)
            text_value(node);return
        for child in node:visit(child,color)
    for paragraph in cell.findall('./{*}subList/{*}p'):
        if chars:chars.append(('\n',None))
        visit(paragraph)
    original=''.join(ch for ch,color in chars)
    source_positions=[i for i,ch in enumerate(original) if not ch.isspace()]
    target_positions=[i for i,ch in enumerate(target_text) if not ch.isspace()]
    if ''.join(original[i] for i in source_positions)!=''.join(target_text[i] for i in target_positions):
        return {'ranges':[],'status':'unmapped','offset_unit':'unicode_codepoints'}
    projected=dict(zip(source_positions,target_positions));ranges=[];start=0
    while start<len(chars):
        color=chars[start][1]
        if not _is_source_blue(color):start+=1;continue
        end=start+1
        while end<len(chars) and chars[end][1]==color:end+=1
        indices=[projected[i] for i in range(start,end) if i in projected]
        if indices:
            left,right=indices[0],indices[-1]+1
            ranges.append({'start':left,'end':right,'text':target_text[left:right],'color':color.upper()})
        start=end
    return {'ranges':ranges,'status':'mapped','offset_unit':'unicode_codepoints','provenance':'hwpx_charPrIDRef'}

def _extract_source_colors(data,doc):
    cells={}
    with safe_zip(data) as archive:
        if 'Contents/header.xml' not in archive.namelist():return cells
        root=SafeET.fromstring(archive.read('Contents/header.xml'))
        styles={node.get('id'):node.get('textColor','') for node in root.findall('.//{*}charPr')}
        targets={t.section:t for t in doc.tables}
        for name in sorted(n for n in archive.namelist() if re.fullmatch(r'Contents/section\d+\.xml',n)):
            root=SafeET.fromstring(archive.read(name))
            for index,table in enumerate(root.findall('.//{*}tbl'),1):
                section=f'{name}/표{index}';target=targets.get(section)
                if target is None:continue
                lookup={(c.row,c.col):c for c in target.cells}
                for cell in table.findall('./{*}tr/{*}tc'):
                    addr=cell.find('./{*}cellAddr')
                    if addr is None:continue
                    row,col=int(addr.get('rowAddr','0')),int(addr.get('colAddr','0'))
                    current=lookup.get((row,col))
                    if current is not None:
                        cells[(section,row,col)]={'text':current.text,**_xml_cell_colors(cell,styles,current.text)}
    return cells

def _project_group_colors(text,cells):
    joined='\n'.join(cell['text'] for cell in cells);ranges=[];offset=0
    for cell in cells:
        for span in cell.get('ranges',[]):ranges.append({**span,'start':span['start']+offset,'end':span['end']+offset})
        offset+=len(cell['text'])+1
    source_indices=[i for i,ch in enumerate(joined) if not ch.isspace()]
    target_indices=[i for i,ch in enumerate(text) if not ch.isspace()]
    if ''.join(joined[i] for i in source_indices)!=''.join(text[i] for i in target_indices):return {'ranges':[],'status':'unmapped','offset_unit':'unicode_codepoints'}
    mapping=dict(zip(source_indices,target_indices));output=[]
    for span in ranges:
        indices=[mapping[i] for i in range(span['start'],span['end']) if i in mapping]
        if indices:
            start,end=indices[0],indices[-1]+1
            output.append({**span,'start':start,'end':end,'text':text[start:end]})
    return {'ranges':output,'status':'mapped' if all(c.get('status')=='mapped' for c in cells) else 'partial',
            'offset_unit':'unicode_codepoints','provenance':'hwpx_charPrIDRef'}

def _group_source_colors(text,source,cells,side='old_text'):
    selected=[]
    for cell in source.get('cells',[]):
        if cell.get('side')!=side:continue
        value=cells.get((cell['section'],cell['row'],cell['col']))
        if value is not None:selected.append(value)
    return _project_group_colors(text,selected) if selected else {'ranges':[],'status':'unavailable','offset_unit':'unicode_codepoints'}

def attach_saved_source_colors(value,data_dir):
    """Read exact-hash color sidecars without rewriting saved judgments."""
    if not value:return value
    import copy
    result=copy.deepcopy(value)
    cache={}
    for row in result.get('results',[])+result.get('amendments',[]):
        source=row.get('document_context',{}).get('source',{})
        if all(source.get('formatting',{}).get(side,{}).get('provenance')=='hwpx_charPrIDRef' for side in ('old_text','new_text')):continue
        digest=source.get('sha256','')
        if not re.fullmatch(r'[0-9a-f]{64}',digest):continue
        path=engine_directory().parent/'source-formatting'/(digest+'.json')
        if not path.is_file():continue
        if digest not in cache:cache[digest]=json.loads(path.read_text(encoding='utf-8'))
        saved=cache[digest]
        if saved.get('source_sha256')!=digest:continue
        cells={(c['section'],c['row'],c['col']):c for c in saved.get('cells',[])}
        for side in ('old_text','new_text'):
            if source.get('formatting',{}).get(side,{}).get('provenance')!='hwpx_charPrIDRef':
                source.setdefault('formatting',{})[side]=_group_source_colors(row.get(side) or '',source,cells,side)
    return result

def _shift_old_colors(source,heading_source,shift,side='old_text'):
    if shift<=0:return
    current=source.get('formatting',{}).get(side,{})
    heading=heading_source.get('formatting',{}).get(side,{})
    if current.get('provenance')!='hwpx_charPrIDRef' and heading.get('provenance')!='hwpx_charPrIDRef':return
    source.setdefault('formatting',{})[side]={**current,'provenance':'hwpx_charPrIDRef','offset_unit':'unicode_codepoints',
        'ranges':heading.get('ranges',[])+[{**r,'start':r['start']+shift,'end':r['end']+shift} for r in current.get('ranges',[])]}
