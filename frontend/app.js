/* DocIntel dashboard - dependency-free SPA. */
(() => {
  "use strict";
  const API = (window.APP_CONFIG && window.APP_CONFIG.API_BASE || "").replace(/\/$/, "");
  const $ = (s, r = document) => r.querySelector(s);
  const state = {
    token: localStorage.getItem("docintel_token"),
    user: null, docs: [], convs: [], activeConv: null, messages: [], usage: null,
    sending: false, pollTimer: null,
  };

  // ------------------------------------------------------------------ helpers
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtNum = (n) => (n ?? 0).toLocaleString();
  const fmtSize = (b) => (b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : `${(b / 1048576).toFixed(1)} MB`);

  function toast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), type === "error" ? 6000 : 3500);
  }

  async function api(path, { method = "GET", body, form } = {}) {
    const headers = {};
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    let payload;
    if (form) payload = form;
    else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
    let res;
    try { res = await fetch(API + path, { method, headers, body: payload }); }
    catch { throw new Error("Cannot reach the server. Is the backend running?"); }
    if (res.status === 401 && state.token && !path.startsWith("/api/auth/login") && !path.startsWith("/api/auth/register")) {
      logout(); throw new Error("Your session expired. Please log in again.");
    }
    if (res.status === 204) return null;
    let data = null;
    try { data = await res.json(); } catch { /* non-JSON */ }
    if (!res.ok) {
      let d = data && data.detail;
      if (Array.isArray(d)) d = d.map((e) => e.msg).join("; ");
      throw new Error(d || `Request failed (${res.status})`);
    }
    return data;
  }

  // Minimal, safe markdown: **bold**, _italic_, `code`, "- " bullets, [n] citation chips.
  function renderMarkdown(text, citations) {
    const known = new Set((citations || []).map((c) => c.index));
    const inline = (s) => esc(s)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|\s)_([^_]+)_(?=\s|$|[.,;])/g, "$1<em>$2</em>")
      .replace(/\[(\d+)\]/g, (m, n) => (known.has(+n) ? `<button type="button" class="cite-ref" data-cite="${n}">${n}</button>` : m));
    const out = []; let list = [];
    const flush = () => { if (list.length) { out.push(`<ul>${list.join("")}</ul>`); list = []; } };
    for (const block of String(text).split(/\n{2,}/)) {
      for (const line of block.split("\n")) {
        const m = line.match(/^\s*[-*•]\s+(.*)$/);
        if (m) list.push(`<li>${inline(m[1])}</li>`);
        else if (line.trim()) { flush(); out.push(`<p>${inline(line)}</p>`); }
      }
      flush();
    }
    return out.join("");
  }

  // ------------------------------------------------------------------ auth
  let authMode = "login";
  function setAuthMode(mode) {
    authMode = mode;
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === mode));
    $("#name-field").classList.toggle("hidden", mode !== "register");
    $("#auth-submit").textContent = mode === "login" ? "Log in" : "Create account";
    $("#auth-form [name=password]").autocomplete = mode === "login" ? "current-password" : "new-password";
    $("#auth-error").textContent = "";
  }
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => setAuthMode(t.dataset.tab)));

  $("#auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const email = (f.get("email") || "").trim(), password = f.get("password") || "";
    const err = $("#auth-error"); err.textContent = "";
    if (!email || !password) { err.textContent = "Please enter your email and password."; return; }
    const btn = $("#auth-submit"); btn.disabled = true;
    try {
      const body = authMode === "login" ? { email, password } : { email, password, full_name: f.get("full_name") || "" };
      const res = await api(`/api/auth/${authMode}`, { method: "POST", body });
      state.token = res.access_token; state.user = res.user;
      localStorage.setItem("docintel_token", state.token);
      e.target.reset();
      await enterApp();
    } catch (ex) { err.textContent = ex.message; }
    finally { btn.disabled = false; }
  });

  function logout() {
    localStorage.removeItem("docintel_token");
    Object.assign(state, { token: null, user: null, docs: [], convs: [], activeConv: null, messages: [], usage: null });
    clearTimeout(state.pollTimer);
    $("#app-view").classList.add("hidden");
    $("#auth-view").classList.remove("hidden");
  }
  $("#logout").addEventListener("click", logout);

  async function enterApp() {
    $("#auth-view").classList.add("hidden");
    $("#app-view").classList.remove("hidden");
    const u = state.user;
    $("#user-name").textContent = u.full_name || u.email;
    $("#user-email").textContent = u.email;
    $("#user-avatar").textContent = (u.full_name || u.email)[0].toUpperCase();
    newChat();
    await Promise.all([loadDocs(), loadConvs(), loadUsage()]);
  }

  // ------------------------------------------------------------------ usage
  async function loadUsage() {
    try { state.usage = await api("/api/usage"); renderUsage(); } catch { /* ignore */ }
  }
  function renderUsage() {
    const u = state.usage; if (!u) return;
    const stat = (v, l) => `<div class="stat"><b>${fmtNum(v)}</b><span>${l}</span></div>`;
    const mode = u.mock_mode
      ? `<span class="mode-badge mock" title="No API key configured - using the local extractive fallback. Add OPENAI_API_KEY or GEMINI_API_KEY to .env.">Demo mode · local AI</span>`
      : `<span class="mode-badge" title="Embeddings: ${esc(u.embedding_model)}">Live · ${esc(u.llm_provider)}</span>`;
    $("#usage-bar").innerHTML =
      stat(u.documents_uploaded, "Uploaded") + stat(u.chunks_indexed, "Chunks") +
      stat(u.queries_sent, "Queries") + stat(u.tokens_used, "Est. tokens") + mode;
  }

  // ------------------------------------------------------------------ documents
  async function loadDocs() {
    try { state.docs = await api("/api/documents"); renderDocs(); schedulePoll(); } catch (e) { toast(e.message, "error"); }
  }
  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (state.docs.some((d) => d.status === "processing")) {
      state.pollTimer = setTimeout(async () => { await loadDocs(); loadUsage(); }, 1200);
    }
  }
  function renderDocs() {
    const el = $("#doc-list");
    if (!state.docs.length) { el.innerHTML = `<div class="empty-note">No documents yet. Upload a file to get started.</div>`; return; }
    el.innerHTML = state.docs.map((d) => {
      const meta = [fmtSize(d.size_bytes), d.page_count ? `${d.page_count} pages` : null, `${d.chunk_count} chunks`].filter(Boolean).join(" · ");
      const badge = d.status === "processing" ? `<span class="badge processing"><i class="spinner"></i>Processing</span>`
        : d.status === "failed" ? `<span class="badge failed">Failed</span>` : `<span class="badge ready">Ready</span>`;
      const reindex = (d.needs_reindex || d.status === "failed") ? `<button class="btn small" data-reindex="${d.id}" title="Re-embed this document with the current provider">Re-index</button>` : "";
      return `<div class="doc" data-id="${d.id}">
        <div class="ico ${esc(d.file_type)}">${esc(d.file_type.toUpperCase())}</div>
        <div class="info">
          <div class="name" title="${esc(d.filename)}">${esc(d.filename)}</div>
          <div class="meta">${esc(meta)}</div>
          <div class="row">${badge}${d.needs_reindex ? `<span class="badge processing" title="Indexed with a different embedding model">Stale index</span>` : ""}${reindex}</div>
          ${d.error ? `<div class="err">${esc(d.error)}</div>` : ""}
        </div>
        <button class="icon-btn del" data-del="${d.id}" title="Delete document" aria-label="Delete ${esc(d.filename)}">🗑</button>
      </div>`;
    }).join("");
  }
  $("#doc-list").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del]"), re = e.target.closest("[data-reindex]");
    if (del) {
      const d = state.docs.find((x) => x.id == del.dataset.del);
      if (!confirm(`Delete "${d.filename}" and all of its indexed chunks?`)) return;
      try { await api(`/api/documents/${d.id}`, { method: "DELETE" }); toast("Document deleted"); await Promise.all([loadDocs(), loadUsage()]); }
      catch (ex) { toast(ex.message, "error"); }
    } else if (re) {
      try { await api(`/api/documents/${re.dataset.reindex}/reindex`, { method: "POST" }); await loadDocs(); }
      catch (ex) { toast(ex.message, "error"); }
    }
  });

  async function uploadFiles(files) {
    for (const file of files) {
      const ext = file.name.split(".").pop().toLowerCase();
      if (!["pdf", "docx", "txt"].includes(ext)) { toast(`"${file.name}": unsupported type. Use PDF, DOCX or TXT.`, "error"); continue; }
      const form = new FormData(); form.append("file", file);
      try {
        toast(`Uploading ${file.name}…`);
        await api("/api/documents/upload", { method: "POST", form });
        await Promise.all([loadDocs(), loadUsage()]);
      } catch (ex) { toast(`${file.name}: ${ex.message}`, "error"); }
    }
  }
  const dz = $("#dropzone"), fileInput = $("#file-input");
  dz.addEventListener("click", () => fileInput.click());
  dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); } });
  fileInput.addEventListener("change", () => { uploadFiles([...fileInput.files]); fileInput.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => uploadFiles([...e.dataTransfer.files]));

  // ------------------------------------------------------------------ conversations
  async function loadConvs() {
    try { state.convs = await api("/api/conversations"); renderConvs(); } catch (e) { toast(e.message, "error"); }
  }
  function renderConvs() {
    const el = $("#conv-list");
    if (!state.convs.length) { el.innerHTML = `<div class="empty-note">No conversations yet.</div>`; return; }
    el.innerHTML = state.convs.map((c) => `
      <div class="conv ${c.id === state.activeConv ? "active" : ""}" data-id="${c.id}">
        <span class="t" title="${esc(c.title)}">${esc(c.title)}</span>
        <button class="icon-btn del" data-delconv="${c.id}" title="Delete conversation" aria-label="Delete conversation">✕</button>
      </div>`).join("");
  }
  $("#conv-list").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-delconv]"), row = e.target.closest(".conv");
    if (del) {
      e.stopPropagation();
      if (!confirm("Delete this conversation?")) return;
      try {
        await api(`/api/conversations/${del.dataset.delconv}`, { method: "DELETE" });
        if (state.activeConv == del.dataset.delconv) newChat();
        await loadConvs();
      } catch (ex) { toast(ex.message, "error"); }
    } else if (row) openConv(+row.dataset.id);
  });
  async function openConv(id) {
    try {
      const c = await api(`/api/conversations/${id}`);
      state.activeConv = c.id; state.messages = c.messages;
      renderConvs(); renderMessages(); closeDrawers();
    } catch (e) { toast(e.message, "error"); }
  }
  function newChat() {
    state.activeConv = null; state.messages = [];
    renderConvs(); renderMessages(); closeDrawers(); $("#input").focus();
  }
  $("#new-chat").addEventListener("click", newChat);

  // ------------------------------------------------------------------ chat
  const SUGGESTIONS = ["Summarize my documents", "What are the key facts and figures?", "What policies or rules are mentioned?"];
  function renderMessages() {
    const el = $("#messages");
    if (!state.messages.length && !state.sending) {
      el.innerHTML = `<div class="empty-state"><h2>What would you like to know?</h2>
        <p>${state.docs.length ? "Ask a question - answers cite the exact passages they come from." : "Upload a document in the panel on the right, then ask questions about it."}</p>
        <div class="suggestions">${SUGGESTIONS.map((s) => `<button class="chip" data-suggest="${esc(s)}">${esc(s)}</button>`).join("")}</div></div>`;
      return;
    }
    el.innerHTML = state.messages.map(msgHtml).join("") + (state.sending ? typingHtml() : "");
    el.scrollTop = el.scrollHeight;
  }
  function msgHtml(m) {
    const user = m.role === "user";
    let body = user ? esc(m.content) : renderMarkdown(m.content, m.citations);
    let sources = "";
    if (!user && m.citations && m.citations.length) {
      sources = `<div class="sources-label">Sources</div><div class="sources">` + m.citations.map((c) => {
        const loc = [c.page ? `Page ${c.page}` : null, c.section && !c.page ? c.section : null, `Chunk ${c.chunk_number}`].filter(Boolean).join(" · ");
        return `<button type="button" class="cite-card" data-msg="${m.id}" data-cite="${c.index}">
          <div class="cite-head"><span class="cite-num">${c.index}</span><span class="cite-doc" title="${esc(c.document_name)}">${esc(c.document_name)}</span></div>
          <div class="cite-loc">${esc(loc)}</div><div class="cite-quote">“${esc(c.snippet)}”</div></button>`;
      }).join("") + `</div>`;
    }
    const meta = !user && m.provider && m.provider !== "none" ? `<div class="msg-meta">${m.provider === "mock" ? "Local extractive answer" : esc(m.provider)} · ~${fmtNum(m.tokens)} tokens</div>` : "";
    return `<div class="msg ${m.role}"><div class="av">${user ? "You" : "AI"}</div>
      <div class="body"><div class="content">${body}</div>${sources}${meta}</div></div>`;
  }
  const typingHtml = () => `<div class="msg assistant"><div class="av">AI</div><div class="body"><div class="typing"><i></i><i></i><i></i></div></div></div>`;

  $("#messages").addEventListener("click", (e) => {
    const sug = e.target.closest("[data-suggest]");
    if (sug) { $("#input").value = sug.dataset.suggest; $("#composer").requestSubmit(); return; }
    const ref = e.target.closest("[data-cite]");
    if (!ref) return;
    const msgEl = ref.closest(".msg");
    const idx = [...$("#messages").children].indexOf(msgEl);
    const m = state.messages[idx];
    const c = m && m.citations && m.citations.find((x) => x.index == ref.dataset.cite);
    if (c) openCitation(c);
  });

  async function openCitation(c) {
    const body = $("#modal-body");
    const loc = [c.page ? `Page ${c.page}` : null, c.section ? `Section: ${c.section}` : null, `Chunk ${c.chunk_number}`].filter(Boolean).join(" · ");
    body.innerHTML = `<h3>${esc(c.document_name)}</h3><div class="loc">${esc(loc)} · similarity ${c.score.toFixed(2)}</div><div class="chunk">Loading…</div>`;
    $("#modal").classList.remove("hidden");
    let text = c.snippet;
    try { text = (await api(`/api/documents/${c.document_id}/chunks/${c.chunk_id}`)).text; }
    catch { body.querySelector(".chunk").insertAdjacentHTML("beforebegin", `<div class="form-error">The source document may have been deleted - showing the saved quote only.</div>`); }
    const i = text.indexOf(c.snippet);
    body.querySelector(".chunk").innerHTML = i < 0 ? esc(text)
      : esc(text.slice(0, i)) + `<mark>${esc(c.snippet)}</mark>` + esc(text.slice(i + c.snippet.length));
  }
  const closeModal = () => $("#modal").classList.add("hidden");
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeModal(); closeDrawers(); } });

  $("#composer").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#input"), text = input.value.trim();
    if (!text || state.sending) return;
    input.value = ""; autosize();
    state.messages.push({ id: "tmp", role: "user", content: text });
    state.sending = true; $("#send").disabled = true; renderMessages();
    try {
      const res = await api("/api/chat", { method: "POST", body: { message: text, conversation_id: state.activeConv } });
      state.activeConv = res.conversation_id;
      state.messages[state.messages.length - 1] = res.user_message;
      state.messages.push(res.assistant_message);
      loadConvs(); loadUsage();
    } catch (ex) {
      state.messages.pop(); input.value = text; autosize();
      toast(ex.message, "error");
    } finally { state.sending = false; $("#send").disabled = false; renderMessages(); input.focus(); }
  });
  const input = $("#input");
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); } });

  // ------------------------------------------------------------------ mobile drawers
  const closeDrawers = () => document.body.classList.remove("show-sidebar", "show-docs");
  $("#open-sidebar").addEventListener("click", () => document.body.classList.add("show-sidebar"));
  $("#open-docs").addEventListener("click", () => document.body.classList.add("show-docs"));
  $("#close-docs").addEventListener("click", closeDrawers);
  $("#close-sidebar").addEventListener("click", closeDrawers);
  $("#overlay").addEventListener("click", closeDrawers);

  // ------------------------------------------------------------------ boot
  (async function boot() {
    if (!state.token) { $("#auth-view").classList.remove("hidden"); return; }
    try { state.user = await api("/api/auth/me"); await enterApp(); }
    catch { logout(); }
  })();
})();

