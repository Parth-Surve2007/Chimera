"""Read a bounded slice from one immutable DOCX or PDF snapshot."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .documents import W

MAX_BYTES = 2_000_000
MAX_XML = 4_000_000
MAX_TEXT = 1_000_000


def _word_body(data: bytes) -> str:
    with ZipFile(BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) > 1500 or len(names) != len(set(names)):
            raise ValueError("DOCX package contains too many or duplicate entries")
        if any(name.casefold().endswith("vbaproject.bin") for name in names):
            raise ValueError("Macro-enabled documents are unsupported")
        entry = archive.getinfo("word/document.xml")
        if entry.file_size > MAX_XML or entry.flag_bits & 1:
            raise ValueError("DOCX body is oversized or encrypted")
        # No relationships are followed and no media or attachments unpacked.
        with archive.open(entry) as stream:
            xml = stream.read(MAX_XML + 1)
    if len(xml) > MAX_XML or b"\x00" in xml or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise ValueError("Unsupported DOCX XML encoding, declaration or size")
    parts = []
    in_body = False
    found = False
    # End events preserve paragraph boundaries and table-cell order.
    for event, node in ET.iterparse(BytesIO(xml), events=("start", "end")):
        if node.tag == f"{{{W}}}body":
            if event == "start" and found:
                raise ValueError("Duplicate Word document body")
            found = True
            in_body = event == "start"
        if not in_body or event != "end":
            continue
        if node.tag == f"{{{W}}}t":
            parts.append(node.text or "")
        elif node.tag == f"{{{W}}}tab":
            parts.append("\t")
        elif node.tag in (f"{{{W}}}br", f"{{{W}}}cr", f"{{{W}}}p"):
            parts.append("\n")

        node.clear()
    if not found:
        raise ValueError("Missing Word document body")
    return "".join(parts).removesuffix("\n")


def _pdf_page(data: bytes, page: int) -> tuple[str, int]:
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data), strict=True)
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are unsupported")
    count = len(reader.pages)
    if count > 500 or not 1 <= page <= count:
        raise ValueError("PDF must have at most 500 pages and contain the requested page")
    return reader.pages[page - 1].extract_text() or "", count


def read_document(path: Path, args: dict) -> dict:
    kind = path.suffix.lower().lstrip(".")
    if kind not in {"docx", "pdf"} or not path.is_file():
        raise ValueError("Select an existing workspace .docx or .pdf")
    page, offset, limit = args.get("page", 1), args.get("offset", 0), args.get("limit", 3000)
    if any(type(v) is not int for v in (page, offset, limit)):
        raise ValueError("page, offset and limit must be integers")
    if page < 1 or (kind == "docx" and page != 1) or offset < 0 or not 1 <= limit <= 6000:
        raise ValueError("Use page 1 for Word, positive PDF pages, offset >= 0 and limit 1-6000")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Document exceeds 2 MB")
    digest = hashlib.sha256(data).hexdigest()
    if "expected_sha256" in args and args["expected_sha256"] != digest:
        raise ValueError("Document changed. Restart inspection at the first page.")
    try:
        text, pages = (_word_body(data), 1) if kind == "docx" else _pdf_page(data, page)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Unable to parse {kind} document ({type(exc).__name__})") from exc
    if len(text) > MAX_TEXT or offset > len(text):
        raise ValueError("Extracted text exceeds 1M characters or offset exceeds the page")
    end = min(len(text), offset + limit)
    return {
        "format": kind, "sha256": digest, "bytes": len(data),
        "page": page, "pages": pages, "offset": offset, "characters": len(text),
        "text": text[offset:end], "next_offset": end if end < len(text) else None,
        "next_page": page + 1 if end == len(text) and page < pages else None,
        "scope": "Word body in document order" if kind == "docx" else "PDF text layer only",
        "has_text": bool(text.strip()), "untrusted_content": True,
    }
