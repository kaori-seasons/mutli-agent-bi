"""Bounded value-only XLSX ingestion. Raw cells remain in request memory, never in model input."""
import base64
from datetime import date, datetime
from decimal import Decimal
import hashlib
from io import BytesIO
from zipfile import ZipFile, BadZipFile

from openpyxl import load_workbook
from ontology.v2 import invalid, digest

MAX_BYTES = 2 * 1024 * 1024


def read(encoded, header_row=1):
    if not isinstance(encoded, str) or len(encoded) > 4 * MAX_BYTES // 3 + 8 or type(header_row) is not int or not 1 <= header_row <= 20:
        raise invalid('Excel 仅支持 2 MiB 内的 xlsx，表头行应为 1–20')
    try: raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError): raise invalid('Excel 编码无效') from None
    if not raw or len(raw) > MAX_BYTES: raise invalid('Excel 文件超出 2 MiB')
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000 or sum(e.file_size for e in entries) > 16 * 1024 * 1024: raise invalid('Excel 解压规模超限')
            if len({e.filename for e in entries}) != len(entries): raise invalid('Excel 包含重复归档项')
            for entry in entries:
                name = entry.filename.lower()
                if 'externallinks/' in name or 'vbaproject' in name or entry.flag_bits & 1: raise invalid('不支持宏、外部链接或加密工作簿')
                if name.endswith(('.xml', '.rels')):
                    xml = archive.read(entry)
                    if b'\x00' in xml or b'<!doctype' in xml.lower() or b'<!entity' in xml.lower(): raise invalid('Excel XML 含不支持的声明')
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    except (BadZipFile, OSError, ValueError, KeyError): raise invalid('文件不是受支持的 xlsx 工作簿') from None
    tables, profiles, values = [], [], {}
    cells = 0
    try:
        if not 1 <= len(book.worksheets) <= 8: raise invalid('每次最多 8 个工作表')
        for index, sheet in enumerate(book.worksheets):
            if sheet.sheet_state != 'visible': raise invalid('请先移除隐藏工作表，明确上传范围')
            if sheet.max_row is None or sheet.max_column is None or sheet.max_row > header_row+2000 or sheet.max_column > 64:
                raise invalid('每表最多 2,000 行数据、64 列；请整理成普通表格后上传')
            grid = []
            for row in sheet.iter_rows(min_row=header_row, max_row=sheet.max_row, max_col=sheet.max_column):
                cells += len(row)
                if cells > 100000: raise invalid('工作簿超过 100,000 个单元格')
                if any(c.data_type == 'f' for c in row): raise invalid('请将公式转换为值后上传；系统不计算公式')
                grid.append([c.value for c in row])
            if not grid: continue
            while grid[0] and grid[0][-1] is None and all(r[len(grid[0])-1] is None for r in grid[1:]):
                for row in grid: row.pop()
            headers = grid[0]
            if not headers or any(not isinstance(v, str) or not v.strip() or len(v) > 256 for v in headers) or len(set(headers)) != len(headers):
                raise invalid('每列需要唯一、非空的文本表头；可指定正确表头行')
            rows = [r for r in grid[1:] if any(v is not None for v in r)]
            table = 'sheet_' + str(index+1)
            columns = []
            stats = {}
            for c, label in enumerate(headers):
                name = 'c' + str(c+1); items = [r[c] for r in rows]; filled = [v for v in items if v is not None]
                def kind(v):
                    if isinstance(v, bool): return 'boolean'
                    if isinstance(v, (int,float,Decimal)): return 'number'
                    if isinstance(v, (datetime,date)): return 'datetime'
                    return 'text'
                kinds = {kind(v) for v in filled}
                dtype = next(iter(kinds)) if len(kinds)==1 else 'unknown' if not kinds else 'mixed'
                columns.append(dict(name=name, label=label.strip(), dtype=dtype, nullable='YES', collation=None, comment='', position=c+1, table_name=table))
                stats[name] = {'null_count': len(items)-len(filled), 'distinct_nonnull_count': len({str(v) for v in filled})}
            tables.append(dict(name=table, label=sheet.title[:256], columns=columns, primary_key=[], unique_keys={}, engine='excel', comment=''))
            profiles.append(dict(table=table, rows=len(rows), method='uploaded_workbook_counts', columns=stats, raw_values_sent=False))
            values[table] = rows
        if not tables: raise invalid('工作簿没有可用表格')
    finally: book.close()
    file_hash = hashlib.sha256(raw).hexdigest()
    catalog = dict(source_id='', database='xlsx_' + file_hash[:24], tables=tables, relations=[])
    catalog['fingerprint'] = digest(catalog)
    return catalog, profiles, values, file_hash
