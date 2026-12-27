"""Bounded, data-only workbooks with derived formulas and independent read-back."""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import stat
import zipfile
from pathlib import Path

MAX_BYTES = 2_000_000


def _label(value, limit=256):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or re.search(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", value)):
        raise ValueError("Invalid workbook text")
    return value


def validate_workbook(raw):
    if not isinstance(raw, str) or len(raw) > 120_000:
        raise ValueError("recipe_json must be text up to 120,000 characters")
    try:
        recipe = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("Workbook is too deeply nested") from exc
    if not isinstance(recipe, dict) or set(recipe) != {"sheets"}:
        raise ValueError("Workbook must contain a sheets array")
    sheets = recipe["sheets"]
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= 8:
        raise ValueError("Provide 1 to 8 sheets")
    names = set()
    for sheet in sheets:
        if not isinstance(sheet, dict) or set(sheet) - {"name", "headers", "rows", "product", "totals"}:
            raise ValueError("Unsupported sheet fields")
        name = _label(sheet.get("name"), 31)
        if (re.search(r"[\[\]:*?/\\\n\t]", name) or name.startswith("'") or name.endswith("'")
                or name.casefold() in names | {"history"}):
            raise ValueError("Invalid or duplicate sheet name")
        names.add(name.casefold())
        headers, rows = sheet.get("headers"), sheet.get("rows")
        if not isinstance(headers, list) or not 1 <= len(headers) <= 24:
            raise ValueError("Provide 1 to 24 column headers")
        columns = [_label(item, 64) for item in headers]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
            raise ValueError("Provide 1 to 500 data rows per sheet")
        for row in rows:
            if not isinstance(row, list) or len(row) != len(headers):
                raise ValueError("Row width must equal the header count")
            for cell in row:
                if isinstance(cell, str):
                    _label(cell, 1024)
                elif cell is not None and type(cell) is not bool:
                    if type(cell) not in (int, float) or not -1e12 <= cell <= 1e12:
                        raise ValueError("Cells must be text, boolean, null or bounded numbers")
            if all(cell is None for cell in row):
                raise ValueError("Empty rows are unsupported")
        numeric = {h for i, h in enumerate(headers) if all(type(row[i]) in (int, float) for row in rows)}
        if "product" in sheet:
            product = sheet["product"]
            if not isinstance(product, list) or len(product) != 3:
                raise ValueError("product requires two source headers and a result header")
            left, right, output = [_label(value, 64) for value in product]
            if left not in numeric or right not in numeric:
                raise ValueError("Product sources must be numeric columns")
            columns.append(output)
            numeric.add(output)
        if len(set(h.casefold() for h in columns)) != len(columns):
            raise ValueError("Column headers must be unique")
        totals = sheet.get("totals", [])
        if (not isinstance(totals, list) or not all(isinstance(h, str) and h in numeric for h in totals)
                or len(set(totals)) != len(totals)):
            raise ValueError("Totals require distinct numeric columns")
    return sheets


def _grid(sheet):
    headers = list(sheet["headers"])
    if "product" in sheet:
        left, right, result = sheet["product"]
        i, j = headers.index(left), headers.index(right)
        headers.append(result)
    yield headers, {}
    sums = {headers.index(label): [] for label in sheet.get("totals", [])}
    for number, original in enumerate(sheet["rows"], 2):
        row, formulas = list(original), {}
        if "product" in sheet:
            formulas[len(row)] = f"={chr(65+i)}{number}*{chr(65+j)}{number}"
            row.append(row[i] * row[j])
        for column in sums:
            sums[column].append(row[column])
        yield row, formulas
    if sums:
        cells, formulas = [None] * len(headers), {}
        if 0 not in sums:
            cells[0] = "Total"
        for index, values in sums.items():
            column = chr(65 + index)
            cells[index] = math.fsum(values)
            formulas[index] = f"=SUM({column}2:{column}{len(values)+1})"
        yield cells, formulas


def workbook_bytes(sheets):
    import xlsxwriter
    output = io.BytesIO()
    with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                                       "strings_to_urls": False}) as book:
        head = book.add_format(dict(bold=True, bg_color="#193958", font_color="white", valign="vcenter"))
        total = book.add_format(dict(bold=True, bg_color="#D9EEE9", top=1, num_format="#,##0.00"))
        body = [book.add_format(dict(bg_color=color, valign="top", text_wrap=True))
                for color in ("#EFF5FA", "#FFFFFF")]
        for sheet in sheets:
            tab = book.add_worksheet(sheet["name"])
            tab.freeze_panes(1, 0)
            tab.hide_gridlines(2)
            tab.set_row(0, 24)
            tab.set_landscape()
            tab.fit_to_pages(1, 0)
            grid = list(_grid(sheet))
            for c in range(len(grid[0][0])):
                width = max(len(str(row[c] or "")) for row, _ in grid)
                tab.set_column(c, c, max(13, min(width + 4, 48)))
            tab.autofilter(0, 0, len(sheet["rows"]), len(grid[0][0]) - 1)
            for r, (values, formulas) in enumerate(grid):
                style = head if r == 0 else total if r > len(sheet["rows"]) else body[r % 2]
                for c, value in enumerate(values):
                    if c in formulas:
                        tab.write_formula(r, c, formulas[c], style, value)
                    elif isinstance(value, str):
                        tab.write_string(r, c, value, style)
                    else:
                        tab.write(r, c, value, style)
    return output.getvalue()


def _matches(value, expected):
    if type(expected) in (int, float):
        return type(value) in (int, float) and math.isclose(value, expected, rel_tol=1e-14, abs_tol=1e-12)
    return type(value) is type(expected) and value == expected


def inspect_workbook(data, sheets):
    from openpyxl import load_workbook
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError("Invalid workbook size")
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        parts = package.infolist()
        if (len(parts) > 80 or sum(part.file_size for part in parts) > 8_000_000
                or any("externalLinks/" in p.filename or p.filename.endswith(".bin") for p in parts)):
            raise ValueError("Unsupported workbook package")
    book = load_workbook(io.BytesIO(data), data_only=False)
    cached = load_workbook(io.BytesIO(data), data_only=True)
    formula_count = 0
    try:
        if book.sheetnames != [sheet["name"] for sheet in sheets]:
            raise ValueError("Worksheet names or order changed")
        for sheet in sheets:
            tab, values = book[sheet["name"]], cached[sheet["name"]]
            grid = list(_grid(sheet))
            if (tab.max_row, tab.max_column) != (len(grid), len(grid[0][0])):
                raise ValueError("Worksheet dimensions differ")
            for r, (row, formulas) in enumerate(grid, 1):
                for c, expected in enumerate(row):
                    cell = tab.cell(r, c + 1)
                    if cell.hyperlink or (cell.data_type == "f") != (c in formulas):
                        raise ValueError("Unexpected formula, link or missing formula")
                    if c in formulas:
                        formula_count += 1
                        if cell.value != formulas[c]:
                            raise ValueError("Formula mismatch")
                    if not _matches(values.cell(r, c + 1).value, expected):
                        raise ValueError("Cell value or cached calculation differs")
    finally:
        book.close()
        cached.close()
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
            "sheet_count": len(sheets), "formula_count": formula_count,
            "data_rows": sum(len(sheet["rows"]) for sheet in sheets)}


def read_back(path: Path, recipe_json: str, metadata: dict):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
        raise ValueError("Invalid workbook output")
    data = path.read_bytes()
    if metadata.get("sha256") and hashlib.sha256(data).hexdigest() != metadata["sha256"]:
        raise ValueError("Workbook changed after creation")
    return inspect_workbook(data, validate_workbook(recipe_json))


def _display_value(value):
    """Bound text and normalize dates without executing workbook formulas."""
    from datetime import date, time, timedelta

    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Non-finite spreadsheet number")
        return value
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if not isinstance(value, str):
        raise ValueError("Unsupported spreadsheet value")
    if len(value) > 512:
        return {"prefix": value[:512], "truncated": True}
    return value


def _read_page(raw, args):
    from openpyxl import load_workbook

    first = args.get("start_row", 1)
    column = args.get("start_column", 1)
    limit = args.get("limit", 20)
    for value, maximum in ((first, 10000), (column, 256), (limit, 50)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"Expected an integer in the range 1 to {maximum}")
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        entries = package.infolist()
        names = {part.filename.casefold() for part in entries}
        if (len(entries) > 200 or len(names) != len(entries)
                or sum(part.file_size for part in entries) > 8_000_000
                or any("externallinks/" in name or name.endswith(".bin") for name in names)):
            raise ValueError("Unsupported workbook archive")
        for part in entries:
            if part.filename.lower().endswith((".xml", ".rels")):
                text = package.read(part).replace(b"\x00", b"").upper()
                if b"<!DOCTYPE" in text or b"<!ENTITY" in text:
                    raise ValueError("Unsupported XML declarations")
    from contextlib import ExitStack
    with ExitStack() as stack:
        def opened(values):
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=values, keep_links=False)
            stack.callback(book.close)
            return book

        book = opened(False)
        if not 1 <= len(book.worksheets) <= 32:
            raise ValueError("Expected 1 to 32 worksheets")
        names = [tab.title for tab in book.worksheets]
        selected = args.get("sheet", names[0])
        if selected not in names:
            raise ValueError("Worksheet not found. Omit sheet to inspect the first tab and list names.")
        tab = book[selected]
        last_col = min(column + 11, tab.max_column or 256, 256)
        last_row = min(first + limit - 1, tab.max_row or 10000, 10000)
        if last_col < column or last_row < first:
            raise ValueError("Page starts outside the worksheet")
        kwargs = dict(min_row=first, max_row=last_row, min_col=column, max_col=last_col)
        rows, truncated = [], False
        size = 0
        for source, cached in zip(tab.iter_rows(**kwargs), opened(True)[selected].iter_rows(**kwargs)):
            row = []
            for cell, stored in zip(source, cached):
                if cell.data_type == "f":
                    row.append({"formula": _display_value(cell.value),
                                "cached": _display_value(stored.value)})
                else:
                    row.append(_display_value(cell.value))
            width = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if width + size > 24_000:
                if not rows:
                    raise ValueError("Single spreadsheet row exceeds the page size limit")
                truncated = True
                break
            size += width
            rows.append(row)
        following = first + len(rows)
        more = truncated or (following <= (tab.max_row or 10000) and bool(rows))
        return {"sheet_names": names, "sheet": selected, "start_row": first,
                "start_column": column, "rows": rows, "returned_rows": len(rows),
                "next_row": following if more and following <= 10000 else None,
                "next_column": last_col + 1 if last_col < min(tab.max_column or 256, 256) else None,
                "outside_limits": (tab.max_row or 0) > 10000 or (tab.max_column or 0) > 256,
                "cached_values_only": True, "untrusted_data": True}


def read_workbook(path: Path, args: dict):
    """Read a bounded XLSX slice. External links and macros are unsupported."""
    info = path.lstat()
    if path.suffix.lower() != ".xlsx" or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
        raise ValueError("Expected an existing .xlsx file up to 2 MB")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Workbook size limit exceeded")
    try:
        page = _read_page(data, args)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Could not parse the workbook package") from exc
    return {**page, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
