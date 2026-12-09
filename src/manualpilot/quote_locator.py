"""Conservative PDF quote coordinates. No semantic certification or source modification."""
import hashlib
import math
import re


def normalized(text):
    value, offsets = [], []
    for word in re.finditer(r'\S+', text):
        if value:
            value.append(' '); offsets.append(word.start()-1)
        value.extend(word.group()); offsets.extend(range(word.start(),word.end()))
    return ''.join(value), offsets


def locate(page, source_text, quote, char_start=None, char_end=None):
    import pymupdf
    base={'coordinate_system':'rotated_physical_pdf_page_points','rectangles':[],
          'page_width':page.rect.width,'page_height':page.rect.height,
          'source_text_sha256':hashlib.sha256(source_text.encode()).hexdigest(),
          'semantic_support_verified':False,'source_modified':False}
    def unavailable(reason,**extra):
        return {**base,'status':'unavailable','reason':reason,**extra}
    extracted=page.get_text('text',sort=True)
    if extracted!=source_text:
        return unavailable('pdf_text_differs_from_indexed_page')
    target=' '.join(quote.split())
    if not target:
        return unavailable('empty_quote')
    if char_start is not None or char_end is not None:
        if (type(char_start) is not int or type(char_end) is not int
                or not 0<=char_start<char_end<=len(source_text)
                or ' '.join(source_text[char_start:char_end].split())!=target):
            return unavailable('source_span_mismatch')
        start,end=char_start,char_end
    else:
        text,offsets=normalized(source_text)
        first=text.find(target)
        if first<0:
            return unavailable('quote_not_in_page')
        if text.find(target,first+1)>=0:
            return unavailable('ambiguous_quote_requires_source_span')
        start,end=offsets[first],offsets[first+len(target)-1]+1
    raw=page.get_text('rawdict',sort=True,flags=pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    glyphs=[]
    for b,block in enumerate(raw['blocks']):
        for l,line in enumerate(block.get('lines',[])):
            for span in line['spans']:
                for char in span['chars']:
                    for c in char['c']:
                        if not c.isspace():
                            glyphs.append((c,char['bbox'],(b,l)))
    source_indices=[i for i,c in enumerate(source_text) if not c.isspace()]
    if ''.join(g[0] for g in glyphs)!=''.join(source_text[i] for i in source_indices):
        return unavailable('layout_character_order_not_verified')
    lines={}
    for i,(_,bbox,line_id) in zip(source_indices,glyphs):
        if start<=i<end:
            rect=pymupdf.Rect(bbox)*page.rotation_matrix
            if not all(math.isfinite(v) for v in rect) or rect.is_empty:
                return unavailable('invalid_glyph_coordinates')
            lines[line_id]=lines[line_id]|rect if line_id in lines else rect
    if not lines or len(lines)>300:
        return unavailable('unsupported_quote_geometry')
    rectangles=[]
    for rect in lines.values():
        if rect.x0<-.5 or rect.y0<-.5 or rect.x1>page.rect.width+.5 or rect.y1>page.rect.height+.5:
            return unavailable('quote_outside_rendered_page')
        rectangles.append(list(rect))
    return {**base,'status':'located','reason':None,'rectangles':rectangles,
            'char_start':start,'char_end':end,'raw_quote':source_text[start:end]}
