"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { me: null, serverSTT: false, busy: false };

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts });
  if (r.status === 401) { showSignin(); throw new Error("signed out"); }
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(body?.detail || `HTTP ${r.status}`);
  return body;
}

/* ---------------------------------------------------------------- sign-in */
async function showSignin() {
  $("#app").hidden = true; $("#signin").hidden = false;
  const people = await (await fetch("/api/employees")).json();
  $("#people").innerHTML = people.map((p) =>
    `<li><button type="button" data-id="${esc(p.id)}"><span><b>${esc(p.full_name)}</b></span><span class="t">${esc(p.title)}</span></button></li>`).join("");
}
$("#people").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-id]"); if (!b) return;
  state.me = await api("/api/login", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ employee_id: b.dataset.id }) });
  start();
});
$("#who").addEventListener("click", showSignin);

async function start() {
  $("#signin").hidden = true; $("#app").hidden = false;
  $("#who").textContent = `${state.me.full_name} · ${state.me.title}`;
  $("#log").innerHTML = `<li class="empty"><strong>Hi ${esc(state.me.full_name.split(" ")[0])}.</strong>Ask me about leave, company policies, your devices, or an IT problem. I can raise a ticket too.</li>`;
  refreshTickets();
  $("#q").focus();
}

/* ------------------------------------------------------------------- chat */
function addQuestion(text, via) {
  $(".empty")?.remove();
  const li = document.createElement("li");
  li.className = "q";
  li.innerHTML = `${via === "voice" ? '<span class="via">spoken</span>' : ""}${esc(text)}`;
  $("#log").append(li);
  const slip = document.createElement("li");
  slip.className = "slip";
  slip.innerHTML = `<p class="a thinking">Checking…</p>`;
  $("#log").append(slip);
  slip.scrollIntoView({ behavior: "smooth", block: "end" });
  return { li, slip };
}

function renderAnswer(slip, d) {
  const blocked = d.status === "blocked" || d.status === "out_of_scope";
  slip.classList.toggle("blocked", blocked);
  let a = esc(d.answer)
    .replace(/\[(\d+(?:\s*,\s*\d+)+)\]/g, (_, list) => list.split(/\s*,\s*/).map((n) => `[${n}]`).join(""))
    .replace(/\[(\d+)\]/g, '<a class="cite" href="#" data-n="$1">[$1]</a>')
    .replace(/\[([A-Z]+) REDACTED([^\]]*)\]/g, '<span class="redact" title="Hidden by the PII filter">$1 hidden$2</span>');
  const srcs = (d.sources || []).map((s) =>
    `<li><details><summary><b>[${s.n}]</b> ${esc(s.title)} › ${esc(s.section)}</summary><blockquote>${esc(s.text)}</blockquote></details></li>`).join("");
  slip.innerHTML = `<p class="a">${a}</p>${srcs ? `<ul class="srcs">${srcs}</ul>` : ""}${routeStrip(d)}`;
}

function routeStrip(d) {
  const t = d.trace || [];
  const stops = [];
  const g = t.find((x) => x.node === "input_guard");
  if (g) {
    const ok = g.verdict === "ok" || g.verdict === "greeting";
    const label = { ok: "input guard passed", greeting: "greeting", blocked: "blocked", out_of_scope: "out of scope" }[g.verdict] || g.verdict;
    stops.push(`<span class="stop ${ok ? "" : "no"}">${ok ? "✓" : "✕"} ${esc(label)} <small>${g.ms} ms</small></span>`);
  }
  for (const c of d.tool_calls || []) {
    const args = Object.entries(c.args || {}).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ");
    stops.push(`<span class="stop tool" title="${esc(args)}">${c.via === "MCP" ? "MCP" : "RAG"} · ${esc(c.name)}${c.ok ? "" : " ✕"}</span>`);
  }
  const og = t.find((x) => x.node === "output_guard");
  if (og) {
    const notes = og.notes || [];
    stops.push(notes.length ? `<span class="stop warn">output guard: ${esc(notes.join("; "))}</span>` : `<span class="stop">✓ output guard</span>`);
  }
  const strip = stops.join('<span class="link" aria-hidden="true"></span>');
  const why = {
    status: d.status, reasons: d.reasons, latency_ms: d.latency_ms, stt_ms: d.stt_ms, source: d.source,
    tool_calls: (d.tool_calls || []).map((c) => ({ ...c, args: { ...c.args, employee_id: "(bound from your session)" } })),
    trace: t,
  };
  return `<div class="route" aria-label="How this answer was produced">${strip}</div>
    <details class="why"><summary>Route details · ${d.latency_ms ?? "?"} ms</summary><pre>${esc(JSON.stringify(why, null, 2))}</pre></details>`;
}

$("#log").addEventListener("click", (e) => {
  const c = e.target.closest(".cite"); if (!c) return;
  e.preventDefault();
  const det = [...c.closest(".slip").querySelectorAll(".srcs details")].find((d) => d.textContent.includes(`[${c.dataset.n}]`));
  if (det) { det.open = true; det.scrollIntoView({ block: "nearest" }); }
});

async function ask(text, via = "text") {
  if (state.busy || !text.trim()) return;
  state.busy = true;
  const { slip } = addQuestion(text, via);
  try {
    const d = await api("/api/chat", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ message: text, source: via }) });
    renderAnswer(slip, d);
    if (via === "voice") speak(d.speak || d.answer);
    if ((d.tool_calls || []).some((c) => c.name === "create_ticket")) refreshTickets();
  } catch (err) {
    slip.innerHTML = `<p class="a">Couldn't reach the helpdesk: ${esc(err.message)}</p>`;
  } finally { state.busy = false; }
}

$("#ask").addEventListener("submit", (e) => { e.preventDefault(); const q = $("#q").value; $("#q").value = ""; ask(q); });
document.querySelectorAll(".tries button").forEach((b) => b.addEventListener("click", () => ask(b.textContent)));

async function refreshTickets() {
  try {
    const ts = await api("/api/tickets");
    $("#tickets").innerHTML = ts.length ? ts.map((t) =>
      `<li><span class="tid">${esc(t.id)}</span><span class="pri ${esc(t.priority)}">${esc(t.priority)}</span><br>${esc(t.summary)}</li>`).join("")
      : '<li class="muted">No tickets yet.</li>';
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ voice */
function speak(text) {
  if (!("speechSynthesis" in window) || !text) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  const voices = speechSynthesis.getVoices();
  u.voice = voices.find((v) => v.lang === "en-IN") || voices.find((v) => v.lang.startsWith("en")) || null;
  u.rate = 1.02;
  speechSynthesis.speak(u);
}

const rec = { ctx: null, stream: null, node: null, chunks: [], heard: false, silentFor: 0, on: false };

function encodeWav(float32, inRate) {
  const ratio = inRate / 16000, n = Math.floor(float32.length / ratio);
  const buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, float32[Math.floor(i * ratio)]));
    v.setInt16(44 + i * 2, s < 0 ? s * 32768 : s * 32767, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

async function startRecording() {
  speechSynthesis?.cancel();
  rec.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  rec.ctx = new AudioContext();
  const src = rec.ctx.createMediaStreamSource(rec.stream);
  rec.node = rec.ctx.createScriptProcessor(4096, 1, 1);
  Object.assign(rec, { chunks: [], heard: false, silentFor: 0, on: true, startedAt: performance.now() });
  rec.node.onaudioprocess = (e) => {
    if (!rec.on) return;
    const x = e.inputBuffer.getChannelData(0);
    rec.chunks.push(new Float32Array(x));
    let sum = 0; for (let i = 0; i < x.length; i++) sum += x[i] * x[i];
    const rms = Math.sqrt(sum / x.length);
    $("#mic").style.setProperty("--lvl", (1 + Math.min(rms * 8, 0.6)).toFixed(2));
    // Simple energy VAD: stop after ~1.2 s of quiet once speech was heard, or at 20 s.
    if (rms > 0.02) { rec.heard = true; rec.silentFor = 0; } else if (rec.heard) rec.silentFor += x.length / rec.ctx.sampleRate;
    if ((rec.heard && rec.silentFor > 1.2) || performance.now() - rec.startedAt > 20000) stopRecording(true);
  };
  src.connect(rec.node); rec.node.connect(rec.ctx.destination);
  setMic(true);
}

async function stopRecording(send) {
  if (!rec.on) return;
  rec.on = false; setMic(false);
  rec.node.disconnect(); rec.stream.getTracks().forEach((t) => t.stop());
  const rate = rec.ctx.sampleRate; await rec.ctx.close();
  if (!send || !rec.heard) { $("#hint").textContent = "I didn't hear anything. Tap the mic and try again."; return; }
  const all = new Float32Array(rec.chunks.reduce((n, c) => n + c.length, 0));
  let o = 0; for (const c of rec.chunks) { all.set(c, o); o += c.length; }
  await sendVoice(encodeWav(all, rate));
}

async function sendVoice(wav) {
  if (state.busy) return;
  state.busy = true; $("#mic").classList.add("busy");
  const { li, slip } = addQuestion("…", "voice");
  try {
    const fd = new FormData(); fd.append("audio", wav, "question.wav");
    const d = await api("/api/voice", { method: "POST", body: fd });
    li.innerHTML = `<span class="via">spoken · transcribed in ${d.stt_ms} ms</span>${esc(d.transcript || "(no speech)")}`;
    renderAnswer(slip, d);
    speak(d.speak || d.answer);
    if ((d.tool_calls || []).some((c) => c.name === "create_ticket")) refreshTickets();
  } catch (err) {
    slip.innerHTML = `<p class="a">Voice failed: ${esc(err.message)}</p>`;
  } finally { state.busy = false; $("#mic").classList.remove("busy"); }
}

// Fallback when the server has no speech-to-text (offline mode): the browser's own recogniser.
const BrowserSR = window.SpeechRecognition || window.webkitSpeechRecognition;
function browserListen() {
  const sr = new BrowserSR(); sr.lang = "en-IN"; sr.interimResults = false;
  setMic(true);
  sr.onresult = (e) => ask(e.results[0][0].transcript, "voice");
  sr.onend = () => setMic(false);
  sr.onerror = () => { setMic(false); $("#hint").textContent = "Speech recognition failed. Type your question instead."; };
  sr.start();
}

function setMic(on) { $("#mic").setAttribute("aria-pressed", String(on)); $("#hint").textContent = on ? "Listening… stop talking and I'll send it." : "Tap the mic and speak, in English or Hinglish."; }

$("#mic").addEventListener("click", async () => {
  if (state.busy) return;
  if (rec.on) return stopRecording(true);
  try {
    if (state.serverSTT) await startRecording();
    else if (BrowserSR) browserListen();
    else $("#hint").textContent = "Voice needs a Gemini key on the server, or Chrome's speech recognition.";
  } catch (err) { $("#hint").textContent = `Microphone unavailable: ${err.message}`; }
});

/* ------------------------------------------------------------------- boot */
(async () => {
  try { state.serverSTT = (await (await fetch("/api/capabilities")).json()).server_stt; } catch {}
  try { state.me = await api("/api/me"); start(); } catch { showSignin(); }
})();
