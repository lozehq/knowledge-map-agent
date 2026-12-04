import io
import os
import fitz  # PyMuPDF
import docx
import openpyxl


def _cell_text(value) -> str:
    if value is None:
        return ''
    return str(value).strip()

def parse_document(filename: str, file_bytes: bytes) -> str:
    """Extract text from supported document types based on file extension."""
    # P3 fix per 2026-04-27: 之前 `filename.split('.')[-1]` 在以下情况返回错误结果:
    #   - 无扩展名 "myfile" → 返回整个 filename, 报错信息显示 ".myfile" 误导
    #   - 路径里有点 "user.config/data" → 仍能拿到 "data" 但安全上应先 basename
    #   - dotfile ".gitignore" → 返回 "gitignore" 也会误判
    # 改用 os.path.splitext + basename 防御.
    base = os.path.basename(filename or '')
    _stem, _dot_ext = os.path.splitext(base)
    ext = _dot_ext.lower().lstrip('.') if _dot_ext else ''
    if not ext:
        raise ValueError(f'文件 "{base}" 缺少扩展名, 无法识别格式')
    if ext == 'pdf':
        return _parse_pdf(file_bytes)
    elif ext == 'docx':
        return _parse_docx(file_bytes)
    elif ext == 'doc':
        raise ValueError('暂不支持 .doc 老格式，请先另存为 .docx 后上传')
    elif ext in ('xlsx', 'xls'):
        return _parse_xlsx(file_bytes)
    elif ext in ('txt', 'md', 'csv'):
        # Fallback for text files
        try:
            return file_bytes.decode('utf-8')
        except UnicodeDecodeError:
            try:
                return file_bytes.decode('gbk')
            except UnicodeDecodeError:
                return file_bytes.decode('utf-8', errors='ignore')
    else:
        raise ValueError(f"Unsupported file extension: .{ext}")

def _parse_pdf(file_bytes: bytes) -> str:
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    text_blocks = []
    for page in doc:
        text_blocks.append(page.get_text())
    return '\n'.join(text_blocks)

def _parse_docx(file_bytes: bytes) -> str:
    doc = docx.Document(io.BytesIO(file_bytes))
    return '\n'.join([para.text for para in doc.paragraphs if para.text.strip()])

def _parse_xlsx(file_bytes: bytes) -> str:
    wb = openpyxl.load_workbook(filename=io.BytesIO(file_bytes), data_only=True)
    lines = []
    for sheet in wb.worksheets:
        lines.append(f"Sheet: {sheet.title}")
        headers = None
        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            cells = [_cell_text(cell) for cell in row]
            if not any(cells):
                continue
            if headers is None:
                headers = [cell or f'Column {idx}' for idx, cell in enumerate(cells, start=1)]
                lines.append('Columns: ' + ' | '.join(headers))
                continue
            width = max(len(headers), len(cells))
            row_parts = []
            for idx in range(width):
                name = headers[idx] if idx < len(headers) and headers[idx] else f'Column {idx + 1}'
                value = cells[idx] if idx < len(cells) else ''
                row_parts.append(f'{name}={value}')
            lines.append(f"Row {row_index}: " + ' | '.join(row_parts))
    return '\n'.join(lines)
