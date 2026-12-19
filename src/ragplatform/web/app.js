// Thin client for the Secure RAG API. All server text is inserted with textContent (no HTML).
"use strict";

let credential = "";
const $ = (id) => document.getElementById(id);

function headers(extra = {}) {
  const h = { ...extra };
  if (credential.startsWith("rk_")) h["X-API-Key"] = credential;
  else if (credential) h["Authorization"] = `Bearer ${credential}`;
  return h;
}

async function api(path, options = {}) {
  const resp = await fetch(path, { ...options, headers: headers(options.headers) });
  if (!resp.ok) {
    let detail = resp.statusText;
    try { detail = (await resp.json()).detail || detail; } catch (_) { /* not JSON */ }
    throw new Error(`${resp.status}: ${detail}`);
  }
  return resp.status === 204 ? null : resp.json();
}

function cell(row, text) {
  const td = document.createElement("td");
  td.textContent = String(text);
  row.appendChild(td);
}

async function loadDocuments() {
  const body = $("documents");
  body.replaceChildren();
  const docs = await api("/v1/documents");
  for (const d of docs) {
    const tr = document.createElement("tr");
    [d.title, d.classification, d.status, d.chunk_count, d.pii_redactions, d.quarantined_chunks].forEach((v) => cell(tr, v));
    body.appendChild(tr);
  }
  $("whoami").textContent = `Connected. ${docs.length} document(s) visible to you.`;
}

function renderAnswer(a) {
  const box = $("answer");
  box.textContent = a.text + (a.cached ? "  (cached)" : "");
  box.className = a.refused ? "refused" : "";
  const list = $("citations");
  list.replaceChildren();
  for (const c of a.citations) {
    const li = document.createElement("li");
    li.textContent = `[${c.index}] ${c.title}${c.page ? `, page ${c.page}` : ""}: ${c.snippet}`;
    list.appendChild(li);
  }
}

async function ask(question) {
  $("answer").textContent = "Searching your documents…";
  $("citations").replaceChildren();
  const resp = await fetch("/v1/query", {
    method: "POST",
    headers: headers({ "Content-Type": "application/json", Accept: "text/event-stream" }),
    body: JSON.stringify({ question }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err.detail || resp.statusText);
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const event = /^event: (.*)$/m.exec(block)?.[1];
      const data = JSON.parse(/^data: (.*)$/m.exec(block)?.[1] || "{}");
      if (event === "retrieval") $("answer").textContent = `Reading ${data.sources.length} source(s)…`;
      if (event === "answer") renderAnswer(data);
    }
  }
}

$("connect").addEventListener("click", () => {
  credential = $("credential").value.trim();
  $("credential").value = "";
  loadDocuments().catch((e) => { $("whoami").textContent = e.message; });
});

$("ask-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  ask($("question").value).catch((e) => { $("answer").textContent = e.message; });
});

$("upload-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const file = $("file").files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  form.append("classification", $("classification").value);
  form.append("allowed_groups", $("groups").value);
  try {
    await api("/v1/documents", { method: "POST", body: form });
    await loadDocuments();
  } catch (e) {
    $("whoami").textContent = e.message;
  }
});
