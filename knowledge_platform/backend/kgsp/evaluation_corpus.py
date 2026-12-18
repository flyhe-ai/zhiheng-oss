"""Render synthetic benchmark documents through the existing native parser."""
import hashlib
from io import BytesIO

from .kb.parsers import parse


def render_case(case):
    text, extension = case['document'], case['format']
    buffer = BytesIO()
    if extension in {'md', 'txt'}:
        raw = text.encode()
    elif extension == 'docx':
        from docx import Document
        document = Document()
        document.add_paragraph(text)
        document.save(buffer)
        raw = buffer.getvalue()
    elif extension == 'xlsx':
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = '测试材料'
        workbook.active['A1'] = text
        workbook.save(buffer)
        workbook.close()
        raw = buffer.getvalue()
    elif extension == 'pptx':
        from pptx import Presentation
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.shapes.add_textbox(0, 0, 8000000, 3000000).text = text
        presentation.save(buffer)
        raw = buffer.getvalue()
    elif extension == 'pdf':
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        # Benchmark PDF is explicitly ASCII, avoiding host font dependencies.
        encoded = text.encode('ascii').replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')
        writer = PdfWriter()
        page = writer.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 10 Tf 30 750 Td (' + encoded + b') Tj ET')
        page[NameObject('/Contents')] = stream
        writer.write(buffer)
        raw = buffer.getvalue()
    else:
        raise ValueError('评测样本格式不受支持。')
    blocks = parse(case['id'] + '.' + extension, raw)
    return {'document_sha256': hashlib.sha256(raw).hexdigest(),
            'evidence': [{'evidence_id': f'e{index}', 'quote': quote, 'locator': locator}
                         for index, (locator, quote) in enumerate(blocks, 1)]}
