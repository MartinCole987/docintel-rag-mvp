from backend.app.services.chunking import chunk_document, chunk_unit
from backend.app.services.parsing import TextUnit


def test_chunks_are_bounded_and_overlap():
    text = " ".join(f"Sentence number {i} talks about topic {i % 7}." for i in range(120))
    chunks = chunk_unit(text, size=400, overlap=100)
    assert len(chunks) > 5
    assert all(len(c) <= 400 for c in chunks)
    for a, b in zip(chunks, chunks[1:]):
        last_sentence = a.rsplit(". ", 1)[-1]
        assert last_sentence in b, "consecutive chunks should share overlapping text"
    joined = " ".join(chunks)
    assert "Sentence number 119" in joined and "Sentence number 0 " in joined


def test_headings_kept_and_metadata():
    units = [TextUnit("Intro Title\nSome body text here that is long enough to be a sentence.", page=2, section="Intro")]
    out = chunk_document(units, 900, 150)
    assert out[0].page == 2 and out[0].section == "Intro" and out[0].chunk_index == 1
    assert out[0].text.startswith("Intro Title\nSome body")


def test_huge_unbroken_text_is_wrapped():
    chunks = chunk_unit("x" * 5000, size=500, overlap=50)
    assert len(chunks) >= 9 and all(len(c) <= 500 for c in chunks)
