"""Native document text and one-based evidence locators."""
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

MAX_BYTES = 20 * 1024 * 1024
_TEXT = {'.md', '.txt', '.sql', '.json', '.yaml', '.yml', '.csv', '.tsv'}
SUPPORTED = _TEXT | {'.pdf', '.docx', '.xlsx', '.pptx'}


def parse(key: str, raw: bytes) -> list[tuple[str, str]]:
    """Return (locator, original text) pairs or raise ValueError."""
    suffix = PurePosixPath(key).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError('不支持的文档格式。')
    if len(raw) > MAX_BYTES:
        raise ValueError('文件超过 20MB。')
    if not raw:
        raise ValueError('文档为空。')
    if suffix in _TEXT:
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('文本文档必须使用 UTF-8 编码。') from None
        return _blocks([('', text)])
    try:
        if suffix == '.pdf':
            return _blocks(_pdf(raw))
        _check_office(raw, suffix)
        return _blocks(_office(raw, suffix))
    except Exception as exc:
        raise ValueError('文档损坏、加密、超出安全限制或没有可读取的文本。') from exc


_BLOCK_SIZE = 2000
_MAX_TEXT = 4_000_000
_MAX_BLOCKS = 20000


def _blocks(sections):
    blocks = []
    total = 0
    for label, text in sections:
        total += len(text)
        if total > _MAX_TEXT or '\x00' in text:
            raise ValueError('文本过长或含有二进制内容。')
        start, line = 0, 1
        while start < len(text):
            end = min(start + _BLOCK_SIZE, len(text))
            if end < len(text):
                split = text.rfind('\n', start, end)
                if split >= start:
                    end = split + 1
            part = text[start:end]
            newlines = part.count('\n')
            last = line + newlines - int(part.endswith('\n'))
            if part.strip():
                if len(blocks) >= _MAX_BLOCKS:
                    raise ValueError('文档分块过多，请拆分。')
                location = f'行 {line}–{last} · 字符 {start + 1}–{end}'
                blocks.append((f'{label} · {location}' if label else location, part))
            start, line = end, line + newlines
    if not blocks:
        raise ValueError('文档没有可读取的文本。')
    return blocks


def _check_office(raw, suffix):
    required = {'.docx': 'word/document.xml', '.xlsx': 'xl/workbook.xml',
                '.pptx': 'ppt/presentation.xml'}
    with ZipFile(BytesIO(raw)) as archive:
        members = archive.infolist()
        names = {entry.filename for entry in members}
        if (len(members) > 4096 or len(names) != len(members)
                or sum(e.file_size for e in members) > 64 * 1024 * 1024
                or not {'[Content_Types].xml', required[suffix]} <= names):
            raise ValueError('无效的 Office 包。')
        for entry in members:
            name = entry.filename.lower()
            if (entry.flag_bits & 1 or name.startswith('/') or '\\' in name
                    or '..' in name.split('/') or name.endswith('vbaproject.bin')
                    or entry.file_size > MAX_BYTES or entry.compress_type not in (0, 8)):
                raise ValueError('Office 包含不安全的成员。')
            if name.endswith(('.xml', '.rels')):
                body = archive.read(entry).replace(b'\0', b'').lower()
                if b'<!doctype' in body or b'<!entity' in body or b'macroenabled' in body:
                    raise ValueError('Office 包含不安全的 XML。')


def _pdf(raw):
    from pypdf import PdfReader
    if not raw.startswith(b'%PDF-'):
        raise ValueError('PDF 文件头无效。')
    reader = PdfReader(BytesIO(raw), strict=True)
    if reader.is_encrypted or len(reader.pages) > 500:
        raise ValueError('PDF 加密或页数超限。')
    for i, page in enumerate(reader.pages, 1):
        yield f'第 {i} 页', page.extract_text() or ''


def _office(raw, suffix):
    stream = BytesIO(raw)
    if suffix == '.docx':
        from docx import Document
        from docx.table import Table
        for i, part in enumerate(Document(stream).iter_inner_content(), 1):
            if isinstance(part, Table):
                for j, row in enumerate(part.rows, 1):
                    yield f'表格 {i} 第 {j} 行', '\t'.join(cell.text for cell in row.cells)
            else:
                yield f'段落 {i}', part.text
    elif suffix == '.pptx':
        from pptx import Presentation
        for i, slide in enumerate(Presentation(stream).slides, 1):
            for j, shape in enumerate(slide.shapes, 1):
                if shape.has_text_frame:
                    yield f'幻灯片 {i} 文本框 {j}', shape.text
                elif shape.has_table:
                    for k, row in enumerate(shape.table.rows, 1):
                        yield f'幻灯片 {i} 表格 {j} 第 {k} 行', '\t'.join(c.text for c in row.cells)
    else:
        from openpyxl import load_workbook
        book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            rows = 0
            for sheet in book.worksheets:
                sheet.reset_dimensions()
                for i, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    rows += 1
                    if rows > 100000 or len(row) > 16384:
                        raise ValueError('工作表行列超限。')
                    yield f'工作表 {sheet.title} 第 {i} 行', '\t'.join(
                        '' if value is None else str(value) for value in row)
        finally:
            book.close()
