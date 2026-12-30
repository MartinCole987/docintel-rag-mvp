"""API tests using FastAPI's TestClient against a throw-away data directory."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="docintel-test-")
os.environ["DATA_DIR"] = _tmp
os.environ["DATABASE_URL"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ["LLM_PROVIDER"] = "auto"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.app.main import app  # noqa: E402
from backend.tests import samples  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def register(client, email, password="supersecret1"):
    r = client.post("/api/auth/register", json={"email": email, "password": password, "full_name": "T"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def upload(client, headers, name, data, ctype="application/octet-stream"):
    return client.post("/api/documents/upload", headers=headers, files={"file": (name, data, ctype)})


def test_auth_flow(client):
    h = register(client, "Alice@Example.com")
    me = client.get("/api/auth/me", headers=h)
    assert me.status_code == 200 and me.json()["email"] == "alice@example.com"
    assert client.post("/api/auth/register", json={"email": "alice@example.com", "password": "supersecret1"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "supersecret1"})
    assert ok.status_code == 200 and ok.json()["access_token"]
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.post("/api/auth/register", json={"email": "nope", "password": "supersecret1"}).status_code == 422
    assert client.post("/api/auth/register", json={"email": "b@x.io", "password": "short"}).status_code == 422


def test_upload_validation(client):
    h = register(client, "val@example.com")
    assert upload(client, h, "x.exe", b"MZ").status_code == 415
    assert upload(client, h, "empty.txt", b"").status_code == 422
    r = upload(client, h, "bad.pdf", b"this is not a pdf")
    assert r.status_code == 422 and "PDF" in r.json()["detail"]
    r = upload(client, h, "bad.docx", b"not a zip")
    assert r.status_code == 422 and "DOCX" in r.json()["detail"]
    r = upload(client, h, "trunc.pdf", samples.build_pdf()[:200])
    assert r.status_code == 422
    assert upload(client, h, "bin.txt", b"\x00\x01\x02\x03" * 50).status_code == 422
    assert client.get("/api/documents", headers=h).json() == []


def test_rag_end_to_end_and_isolation(client):
    a = register(client, "owner@example.com")
    b = register(client, "other@example.com")

    for name, data in [
        ("atlas7.pdf", samples.build_pdf()),
        ("handbook.docx", samples.build_docx()),
        ("notes.txt", samples.build_txt()),
    ]:
        r = upload(client, a, name, data)
        assert r.status_code == 201, r.text
    assert upload(client, a, "dup.txt", samples.build_txt()).status_code == 409

    docs = client.get("/api/documents", headers=a).json()
    assert len(docs) == 3 and all(d["status"] == "ready" and d["chunk_count"] >= 1 for d in docs)
    pdf = next(d for d in docs if d["file_type"] == "pdf")
    assert pdf["page_count"] == 3
    detail = client.get(f"/api/documents/{pdf['id']}", headers=a).json()
    assert {c["page"] for c in detail["chunks"]} == {1, 2, 3}

    r = client.post("/api/chat", headers=a, json={"message": "What is the battery life of the Atlas-7?"})
    assert r.status_code == 200, r.text
    data = r.json()
    msg = data["assistant_message"]
    assert "14 hours" in msg["content"]
    cit = msg["citations"][0]
    assert cit["document_name"] == "atlas7.pdf" and cit["page"] == 1
    assert "14 hours" in cit["snippet"]
    chunk = client.get(f"/api/documents/{cit['document_id']}/chunks/{cit['chunk_id']}", headers=a).json()
    assert cit["snippet"] in chunk["text"]  # snippet is an exact quote

    r2 = client.post(
        "/api/chat",
        headers=a,
        json={"message": "How many vacation days do employees get?", "conversation_id": data["conversation_id"]},
    ).json()
    assert "25 days" in r2["assistant_message"]["content"]
    assert r2["assistant_message"]["citations"][0]["section"] == "Time Off Policy"

    r3 = client.post("/api/chat", headers=a, json={"message": "What was Q3 revenue?"}).json()
    assert "4.2 million" in r3["assistant_message"]["content"]

    conv = client.get(f"/api/conversations/{data['conversation_id']}", headers=a).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant", "user", "assistant"]
    assert len(client.get("/api/conversations", headers=a).json()) == 2

    u = client.get("/api/usage", headers=a).json()
    assert u["documents_uploaded"] == 3 and u["queries_sent"] == 3
    assert u["chunks_indexed"] >= 3 and u["tokens_used"] > 0 and u["mock_mode"] is True

    # ---- isolation: user B sees and can touch nothing of A's
    assert client.get("/api/documents", headers=b).json() == []
    assert client.get(f"/api/documents/{pdf['id']}", headers=b).status_code == 404
    assert client.delete(f"/api/documents/{pdf['id']}", headers=b).status_code == 404
    assert client.get(f"/api/conversations/{data['conversation_id']}", headers=b).status_code == 404
    assert client.delete(f"/api/conversations/{data['conversation_id']}", headers=b).status_code == 404
    assert client.get(f"/api/documents/{cit['document_id']}/chunks/{cit['chunk_id']}", headers=b).status_code == 404
    leak = client.post("/api/chat", headers=b, json={"message": "What is the battery life of the Atlas-7?"}).json()
    assert leak["assistant_message"]["citations"] is None
    assert "14 hours" not in leak["assistant_message"]["content"]
    assert client.post("/api/chat", headers=b, json={"message": "hi", "conversation_id": data["conversation_id"]}).status_code == 404
    assert client.post("/api/chat", headers=b, json={"message": "x y z", "document_ids": [pdf["id"]]}).status_code == 404
    assert client.get("/api/usage", headers=b).json()["documents_uploaded"] == 0

    # ---- deletion removes vectors, usage keeps lifetime counters
    assert client.delete(f"/api/documents/{pdf['id']}", headers=a).status_code == 204
    after = client.post("/api/chat", headers=a, json={"message": "What is the battery life of the Atlas-7?"}).json()
    assert "14 hours" not in after["assistant_message"]["content"]
    assert client.delete(f"/api/conversations/{data['conversation_id']}", headers=a).status_code == 204
    assert client.get(f"/api/conversations/{data['conversation_id']}", headers=a).status_code == 404
    u2 = client.get("/api/usage", headers=a).json()
    assert u2["documents_uploaded"] == 3 and u2["documents_active"] == 2


def test_summary_and_greeting(client):
    h = register(client, "sum@example.com")
    upload(client, h, "notes.txt", samples.build_txt())
    s = client.post("/api/chat", headers=h, json={"message": "Summarize the document"}).json()
    assert s["assistant_message"]["citations"]
    g = client.post("/api/chat", headers=h, json={"message": "hello"}).json()
    assert g["assistant_message"]["citations"] is None
