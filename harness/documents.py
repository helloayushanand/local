"""Reading and writing Word and PDF files.

Needs: uv pip install -r harness/requirements.txt
The packages are imported only when a document is used, so the rest works without them.
"""
import io
import os
import re
import textwrap
from pathlib import Path

READABLE = (".docx", ".pdf")
WRITABLE = (".docx", ".pdf", ".md", ".txt")
MISSING = "a package is missing. The user should run: uv pip install -r harness/requirements.txt"
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}


def extract(file):
    """The text of a Word or PDF file, wrapped into short lines so it can be read in parts."""
    try:
        if file.suffix.lower() == ".pdf":
            text = pdf_text(file)
        else:
            text = docx_text(file)
    except ImportError:
        raise ValueError(MISSING) from None
    return "\n".join(piece for line in text.splitlines()
                     for piece in (textwrap.wrap(line, 200) or [""]))


def pdf_text(file):
    from pypdf import PdfReader

    pages = [(page.extract_text() or "").strip() for page in PdfReader(file).pages]
    if not any(pages):
        raise ValueError("this PDF has no text in it (it is probably scanned images).")
    return "\n".join(f"--- page {number} ---\n{text}" for number, text in enumerate(pages, 1))


def docx_text(file):
    from docx import Document
    from docx.table import Table

    lines = []
    for block in Document(file).iter_inner_content():  # paragraphs and tables, in order
        if isinstance(block, Table):
            lines += [" | ".join(cell.text.strip() for cell in row.cells) for row in block.rows]
        else:
            lines.append(block.text)
    return "\n".join(lines)


def parse(content):
    """Split simple Markdown into (kind, level, text) blocks."""
    for line in content.splitlines():
        line = line.rstrip()
        if re.fullmatch(r"\s*\|?[\s:|-]*-{3}[\s:|-]*", line):
            continue  # dividers and the line under a table's header
        plain = re.sub(r"\*\*(.+?)\*\*|`([^`]+)`", lambda m: m.group(1) or m.group(2), line)
        if match := re.match(r"(#{1,4})\s+(.*)", plain):
            yield "heading", len(match[1]), match[2]
        elif match := re.match(r"\s*[-*+]\s+(.*)", plain):
            yield "bullet", 0, match[1]
        elif match := re.match(r"\s*\d+[.)]\s+(.*)", plain):
            yield "number", 0, match[1]
        else:
            yield "text", 0, plain


def docx_bytes(content):
    from docx import Document

    document = Document()
    for kind, level, text in parse(content):
        if kind == "heading":
            document.add_heading(text, level)
        elif kind == "bullet":
            document.add_paragraph(text, style="List Bullet")
        elif kind == "number":
            document.add_paragraph(text, style="List Number")
        elif text:
            document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def pdf_bytes(content):
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    unicode_font = (fonts / "arial.ttf").is_file() and (fonts / "arialbd.ttf").is_file()
    if unicode_font:
        pdf.add_font("body", "", str(fonts / "arial.ttf"))
        pdf.add_font("body", "B", str(fonts / "arialbd.ttf"))
    family = "body" if unicode_font else "helvetica"
    number = 0
    for kind, level, text in parse(content):
        number = number + 1 if kind == "number" else 0
        size = {1: 18, 2: 15, 3: 13, 4: 12}[level] if kind == "heading" else 11
        pdf.set_font(family, "B" if kind == "heading" else "", size)
        if kind == "bullet":
            text = ("•  " if unicode_font else "-  ") + text
        elif kind == "number":
            text = f"{number}.  {text}"
        if not unicode_font:  # the built-in font only has Western European characters
            text = text.encode("latin-1", "replace").decode("latin-1")
        if text:
            pdf.multi_cell(0, size * 0.5, text, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
    return bytes(pdf.output())


def safe_name(name, allowed):
    """A harmless file name. Only the last part is used, so nothing is written elsewhere."""
    name = re.sub(r"[^\w\-. ()]", "_", Path(name).name).strip(" .")
    stem, suffix = Path(name).stem, Path(name).suffix.lower()
    if suffix not in allowed or not stem:
        raise ValueError(f"the name must end in one of: {', '.join(allowed)}")
    if stem.split(".")[0].upper() in RESERVED:
        stem = "_" + stem
    return stem, suffix


def save(folder, stem, suffix, data):
    """Write a new file into folder and return its path. Never replaces an existing file."""
    folder.mkdir(exist_ok=True)
    for number in range(1, 100):
        file = folder / (f"{stem}{suffix}" if number == 1 else f"{stem}-{number}{suffix}")
        try:
            with open(file, "xb") as out:  # "x" fails if the file already exists
                out.write(data)
            return file
        except FileExistsError:
            continue
    raise ValueError("too many files with that name; pick another.")


def create(folder, name, content):
    """Make a new document from simple Markdown."""
    stem, suffix = safe_name(name, WRITABLE)
    if not content.strip():
        raise ValueError("there is no content to write.")
    try:
        if suffix == ".docx":
            data = docx_bytes(content)
        elif suffix == ".pdf":
            data = pdf_bytes(content)
        else:
            data = content.encode("utf-8")
    except ImportError:
        raise ValueError(MISSING) from None
    return save(folder, stem, suffix, data)
