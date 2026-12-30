"""Builders for small sample documents (PDF / DOCX / TXT) used by tests and demos."""
from __future__ import annotations

import io

PDF_PAGES = [
    [
        "Atlas-7 Product Datasheet",
        "The Atlas-7 is Acme Robotics' autonomous warehouse robot. It has a maximum payload of",
        "250 kilograms and a battery life of 14 hours on a single charge. The robot navigates",
        "using LiDAR and stereo cameras and can travel at speeds of up to 2.5 meters per second.",
    ],
    [
        "Warranty and Support",
        "Every Atlas-7 ships with a standard warranty of 24 months covering parts and labor.",
        "Extended warranty plans can add up to 36 additional months. Support tickets are answered",
        "within four business hours by the Acme Robotics customer success team.",
    ],
    [
        "Safety Guidelines",
        "Operators must complete the certified safety course before deploying an Atlas-7.",
        "The emergency stop button must be tested every week. Keep a clearance of at least one",
        "meter around the robot while it is charging.",
    ],
]

DOCX_CONTENT = [
    ("Employee Handbook", None),
    ("Welcome", "Acme Robotics was founded in 2015 and is headquartered in Tehran with offices in Berlin."),
    (
        "Time Off Policy",
        "Full-time employees receive 25 days of paid vacation per year. Unused vacation days can be "
        "carried over for up to six months. Sick leave is unlimited with a doctor's note.",
    ),
    (
        "Security Policy",
        "Passwords must be rotated every 90 days and must contain at least 14 characters. "
        "All laptops must use full-disk encryption.",
    ),
]

TXT_CONTENT = """# Q3 Board Meeting Notes

Revenue for the third quarter reached 4.2 million dollars, an increase of 18 percent year over year.
The board approved a hiring plan for twelve new engineers in the robotics division.

# Risks

The primary supply chain risk is a shortage of LiDAR sensors from our single supplier.
Management will qualify a second supplier by the end of the fourth quarter.
"""


def build_txt() -> bytes:
    return TXT_CONTENT.encode("utf-8")


def build_docx() -> bytes:
    from docx import Document

    doc = Document()
    for i, (heading, body) in enumerate(DOCX_CONTENT):
        doc.add_heading(heading, level=0 if i == 0 else 1)
        if body:
            doc.add_paragraph(body)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_pdf(pages: list[list[str]] = PDF_PAGES) -> bytes:
    """Minimal multi-page text PDF (Helvetica) with a valid xref table."""

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    objects: list[bytes] = []
    n_pages = len(pages)
    # 1 catalog, 2 pages, 3 font, then (page, content) pairs
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, lines in enumerate(pages):
        ops = ["BT", "/F1 12 Tf", "14 TL", "50 750 Td"]
        for line in lines:
            ops.append(f"({esc(line)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()
