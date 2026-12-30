"""Live end-to-end check against a RUNNING server.

    python scripts/verify_e2e.py [http://127.0.0.1:8000]
"""
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.tests import samples  # noqa: E402

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
client = httpx.Client(base_url=BASE, timeout=60)
failures = 0


def check(label: str, ok: bool, extra: str = ""):
    global failures
    failures += 0 if ok else 1
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  -> {extra}" if extra else ""))


health = client.get("/api/health").json()
print("health:", health)
check("health endpoint", health["status"] == "ok")

email = f"verify-{uuid.uuid4().hex[:8]}@example.com"
r = client.post("/api/auth/register", json={"email": email, "password": "verify-pass-123", "full_name": "Verifier"})
check("register", r.status_code == 201, email)
token = r.json()["access_token"]
H = {"Authorization": f"Bearer {token}"}
check("login", client.post("/api/auth/login", json={"email": email, "password": "verify-pass-123"}).status_code == 200)
check("GET /me", client.get("/api/auth/me", headers=H).json()["email"] == email)
check("unauthenticated rejected", client.get("/api/documents").status_code == 401)

files = {
    "atlas7_datasheet.pdf": samples.build_pdf(),
    "employee_handbook.docx": samples.build_docx(),
    "board_meeting_notes.txt": samples.build_txt(),
}
for name, data in files.items():
    r = client.post("/api/documents/upload", headers=H, files={"file": (name, data)})
    check(f"upload {name}", r.status_code == 201, f"status={r.json().get('status')} chunks={r.json().get('chunk_count')}")

bad = client.post("/api/documents/upload", headers=H, files={"file": ("broken.pdf", b"garbage")})
check("corrupted PDF -> clear 422", bad.status_code == 422, bad.json()["detail"])
bad = client.post("/api/documents/upload", headers=H, files={"file": ("app.exe", b"MZ")})
check("unsupported type -> 415", bad.status_code == 415, bad.json()["detail"])

for _ in range(60):  # wait for background indexing
    docs = client.get("/api/documents", headers=H).json()
    if all(d["status"] != "processing" for d in docs):
        break
    time.sleep(0.5)
check("all documents ready", len(docs) == 3 and all(d["status"] == "ready" for d in docs), str([d["status"] for d in docs]))

questions = [
    ("What is the battery life of the Atlas-7?", "14 hours", "atlas7_datasheet.pdf"),
    ("How many vacation days do employees get?", "25 days", "employee_handbook.docx"),
    ("What was the Q3 revenue?", "4.2 million", "board_meeting_notes.txt"),
]
conv_id = None
for q, expect, doc in questions:
    r = client.post("/api/chat", headers=H, json={"message": q, "conversation_id": conv_id})
    d = r.json()
    conv_id = d["conversation_id"]
    m = d["assistant_message"]
    cites = m["citations"] or []
    ok = r.status_code == 200 and expect in m["content"] and cites and cites[0]["document_name"] == doc
    check(f"RAG: {q}", ok)
    print("      answer:", m["content"].replace("\n", " | ")[:200])
    for c in cites:
        print(f"      [{c['index']}] {c['document_name']} p.{c['page']} chunk {c['chunk_number']} score={c['score']}: \"{c['snippet'][:90]}\"")

conv = client.get(f"/api/conversations/{conv_id}", headers=H).json()
check("conversation persisted (6 messages)", len(conv["messages"]) == 6)
check("conversation list", len(client.get("/api/conversations", headers=H).json()) == 1)

usage = client.get("/api/usage", headers=H).json()
print("usage:", usage)
check("usage tracking", usage["documents_uploaded"] == 3 and usage["queries_sent"] == 3 and usage["chunks_indexed"] >= 3 and usage["tokens_used"] > 0)

# second user must see nothing
r2 = client.post("/api/auth/register", json={"email": f"other-{uuid.uuid4().hex[:6]}@example.com", "password": "verify-pass-123"})
H2 = {"Authorization": f"Bearer {r2.json()['access_token']}"}
leak = client.post("/api/chat", headers=H2, json={"message": "What is the battery life of the Atlas-7?"}).json()
check("isolation: other user gets no citations", not leak["assistant_message"]["citations"])
check("isolation: other user's doc list empty", client.get("/api/documents", headers=H2).json() == [])

check("delete document", client.delete(f"/api/documents/{docs[0]['id']}", headers=H).status_code == 204)
print("\nALL CHECKS PASSED" if not failures else f"\n{failures} CHECK(S) FAILED")
sys.exit(1 if failures else 0)
