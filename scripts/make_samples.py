"""Write sample PDF / DOCX / TXT files into ./sample_docs for manual testing."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.tests import samples  # noqa: E402

out = ROOT / "sample_docs"
out.mkdir(exist_ok=True)
(out / "atlas7_datasheet.pdf").write_bytes(samples.build_pdf())
(out / "employee_handbook.docx").write_bytes(samples.build_docx())
(out / "board_meeting_notes.txt").write_bytes(samples.build_txt())
print("Wrote sample files to", out)
