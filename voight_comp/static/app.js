// Voight Comp: one small page, no build step.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const mb = (b) => (b ? (b / 1048576).toFixed(b > 1e8 ? 0 : 1) + " MB" : "");
const when = (iso) => { const d = new Date(iso); return iso && !isNaN(d) ? d.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : ""; };
const pct = (v) => (typeof v === "number" ? (v <= 1 && v >= 0 ? Math.round(v * 100) + "%" : v) : "");

const state = { study: null, status: null, tab: "sources", reviewId: null, results: null, sources: [] };

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  const r = await fetch(path, init);
  const text = await r.text();
  let data;
  try { data = text ? JSON.parse(text) : {}; } catch { data = text; }
  if (!r.ok) throw new Error((data && data.detail) || text || r.statusText);
  return data;
}

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.add("hidden"), bad ? 9000 : 3500);
}

const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

// ---------------------------------------------------------------- header: studies, models, lights

async function loadStatus() {
  state.status = await api("/api/status");
  const p = state.status.providers;
  const prev = $("#provider").value || localStorage.provider || "scripts";
  const names = { scripts: "No model (scripts)", ollama: "Local (Ollama)", anthropic: "Claude" };
  $("#provider").innerHTML = Object.keys(names).map((k) => `<option value="${k}">${names[k]}${p[k] && !p[k].ready ? " (not set up)" : ""}</option>`).join("");
  $("#provider").value = prev;
  fillModels();
  const l = state.status;
  const light = (on, label, tip) => `<span class="light ${on ? "on" : ""}" title="${esc(tip)}">${label}</span>`;
  $("#lights").innerHTML =
    light(p.anthropic.ready, "Claude", p.anthropic.ready ? "Signed in" : "Add ANTHROPIC_API_KEY to .env, or run ant auth login") +
    light(p.ollama.ready, "Ollama", p.ollama.ready ? p.ollama.models.join(", ") : "Open the Ollama app") +
    light(l.tracing.langfuse, "Langfuse", l.tracing.langfuse ? l.tracing.langfuse_url : "Optional: add Langfuse keys to .env") +
    light(l.name_finder, "Name finder", "spaCy model for names, companies and places");
  const s = l.storage;
  $("#storage").textContent = `Stored here: ${mb(s.media_bytes) || "0 MB"} of recordings and pictures, ${mb(s.database_bytes)} database. ${(s.disk_free_bytes / 1e9).toFixed(0)} GB free on this disk. Upload limit ${s.max_upload_mb} MB per file. Speech to text: ${l.whisper.backend} (${l.whisper.model}). Pictures: ${l.vision_model}.`;
}

function fillModels() {
  const prov = $("#provider").value;
  const info = state.status.providers[prov] || { models: [] };
  let models = info.models.length ? info.models : [info.default].filter(Boolean);
  if (prov === "ollama" && !models.includes(info.default)) models = [info.default, ...models];
  const saved = localStorage["model_" + prov];
  $("#model").innerHTML = models.map((m) => `<option>${esc(m)}</option>`).join("");
  $("#model").value = models.includes(saved) ? saved : info.default;
  $("#model").classList.toggle("hidden", prov === "scripts");
}

const model = () => ({ provider: $("#provider").value, model: $("#provider").value === "scripts" ? null : $("#model").value });

async function loadStudies(selectId) {
  const studies = await api("/api/studies");
  if (!studies.length) {
    await api("/api/studies", { json: { name: "My first study" } });
    return loadStudies();
  }
  $("#study").innerHTML = studies.map((s) => `<option value="${s.id}">${esc(s.name)} (${s.transcripts})</option>`).join("");
  const want = selectId || localStorage.study;
  $("#study").value = studies.some((s) => String(s.id) === String(want)) ? want : studies[0].id;
  await selectStudy();
}

async function selectStudy() {
  localStorage.study = $("#study").value;
  state.study = await api(`/api/studies/${$("#study").value}`);
  state.reviewId = null;
  await showTab(state.tab);
}

// ---------------------------------------------------------------- tabs

async function showTab(name) {
  state.tab = name;
  $$("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
  const loaders = { sources: loadSources, review: loadReview, findings: loadFindings, highlights: loadHighlights, context: loadContext, runs: loadRuns, evals: loadEvals, export: loadExport, ask: async () => {} };
  await guard(loaders[name])();
}

// ---------------------------------------------------------------- jobs (long runs)

async function watchJob(jobId, after) {
  const box = $("#job");
  box.classList.remove("hidden");
  for (;;) {
    const j = await api(`/api/jobs/${jobId}`);
    box.innerHTML = `<b>${esc(j.label)}</b> ${j.done} of ${j.total} ${j.current ? "· " + esc(j.current) : ""}<div class="bar"><i style="width:${(100 * j.done) / Math.max(1, j.total)}%"></i></div>`;
    if (j.status !== "running") {
      box.classList.add("hidden");
      if (j.errors.length) toast(j.errors.join(" | "), true);
      else toast(`${j.label}: done`);
      if (after) await after(j);
      return j;
    }
    await new Promise((r) => setTimeout(r, 1200));
  }
}

// ---------------------------------------------------------------- sources

async function loadSources() {
  state.sources = await api(`/api/studies/${state.study.id}/transcripts`);
  const rows = state.sources.map((t) => {
    const kind = { text: "Transcript", link: "Link", audio: "Recording", video: "Video", image: "Picture" }[t.media_kind] || t.media_kind;
    let st;
    if (t.media_status === "processing") st = `<span class="pill wait">turning into text…</span>`;
    else if (t.media_status === "failed") st = `<span class="pill bad" title="${esc(t.media_error)}">failed</span> <span class="small">${esc(t.media_error).slice(0, 140)}</span>`;
    else if (t.anon_status === "approved") st = `<span class="pill ok">approved</span>`;
    else st = `<span class="pill">needs review</span>`;
    const dur = t.duration_s ? ` · ${Math.round(t.duration_s / 60)} min` : "";
    return `<tr><td>${esc(t.title)}<div class="small muted">${kind}${dur}${t.media_bytes ? " · " + mb(t.media_bytes) : ""}${t.characters ? " · " + t.characters.toLocaleString() + " characters" : ""}</div></td>
      <td>${st}</td><td>${t.hidden || 0} hidden</td><td>${t.summarized ? "summarized" : ""}</td>
      <td class="right">${t.media_status === "ready" ? `<button data-review="${t.id}">Review</button>` : ""}${t.media_status === "failed" ? `<button data-retry="${t.id}">Try again</button>` : ""}<button class="ghost" data-del="${t.id}">Delete</button></td></tr>`;
  });
  $("#sources-table").innerHTML = rows.length ? `<tr><th>Source</th><th>Status</th><th>Privacy</th><th>Summary</th><th></th></tr>${rows.join("")}` : `<tr><td class="muted">Nothing yet. Add transcripts, recordings, pictures or links above.</td></tr>`;
  $$("[data-review]").forEach((b) => (b.onclick = () => { state.reviewId = +b.dataset.review; showTab("review"); }));
  $$("[data-retry]").forEach((b) => (b.onclick = guard(async () => { await api(`/api/transcripts/${b.dataset.retry}/retry`, { method: "POST" }); loadSources(); })));
  $$("[data-del]").forEach((b) => (b.onclick = guard(async () => {
    if (!confirm("Delete this source, its findings and any original file kept on this computer?")) return;
    await api(`/api/transcripts/${b.dataset.del}`, { method: "DELETE" });
    loadSources();
  })));
  if (state.sources.some((t) => t.media_status === "processing")) {
    clearTimeout(loadSources.timer);
    loadSources.timer = setTimeout(() => state.tab === "sources" && guard(loadSources)(), 4000);
  }
  await loadStatus();
}

async function uploadFiles(files) {
  if (!files.length) return;
  const fd = new FormData();
  [...files].forEach((f) => fd.append("files", f));
  toast(`Uploading ${files.length} file(s)…`);
  const r = await api(`/api/studies/${state.study.id}/upload?source_kind=${$("#source-kind").value}`, { method: "POST", body: fd });
  toast(`Added ${r.added.length}.` + (r.errors.length ? " Not added: " + r.errors.join("; ") : ""), r.errors.length > 0);
  await loadSources();
}

// ---------------------------------------------------------------- review screen

async function loadReview() {
  if (!state.sources.length) state.sources = await api(`/api/studies/${state.study.id}/transcripts`);
  const ready = state.sources.filter((t) => t.media_status === "ready");
  $("#review-pick").innerHTML = ready.map((t) => `<option value="${t.id}">${esc(t.title)}${t.anon_status === "approved" ? " ✓" : ""}</option>`).join("");
  if (!ready.length) {
    $("#anon-text").textContent = "Add a source first.";
    $("#redactions").innerHTML = "";
    return;
  }
  if (!state.reviewId || !ready.some((t) => t.id === state.reviewId)) state.reviewId = (ready.find((t) => t.anon_status !== "approved") || ready[0]).id;
  $("#review-pick").value = state.reviewId;
  const t = await api(`/api/transcripts/${state.reviewId}`);
  $("#review-title").textContent = t.title;
  const original = $("#show-original").checked;
  $("#anon-text").innerHTML = original ? esc(t.raw_text) : esc(t.anon_text).replace(/\[([A-Z]+)_(\d+)\]/g, '<mark class="tok $1">[$1_$2]</mark>');
  // One row per token, listing every form it covers.
  const groups = {};
  t.redactions.forEach((r) => { (groups[r.token] = groups[r.token] || { ...r, forms: [] }).forms.push(r.original); });
  $("#redactions").innerHTML = Object.values(groups).map((g) => `<label class="red ${g.enabled ? "" : "off"}"><input type="checkbox" data-red="${g.id}" ${g.enabled ? "checked" : ""}>
      <mark class="tok ${g.label}">${esc(g.token)}</mark><span class="forms">${g.forms.map(esc).join(", ")}</span><span class="small muted">${esc(g.detector)}</span></label>`).join("") || `<p class="muted">Nothing found to hide. Read it anyway.</p>`;
  $$("[data-red]").forEach((c) => (c.onchange = guard(async () => { await api(`/api/redactions/${c.dataset.red}`, { json: { enabled: c.checked } }); loadReview(); })));
  const media = $("#review-media");
  media.innerHTML = "";
  if (t.has_media) {
    const src = `/api/transcripts/${t.id}/media`;
    media.innerHTML = t.media_kind === "image" ? `<img src="${src}" class="preview" alt="">` : t.media_kind === "video" ? `<video src="${src}" controls class="preview"></video>` : `<audio src="${src}" controls></audio>`;
    media.innerHTML += `<p class="small muted">The original stays on this computer. Only the anonymized text below can go to a model.</p>`;
  }
  $("#approve-state").textContent = t.anon_status === "approved" ? `Approved ${when(t.approved_at)}. Changing anything above sends it back to review.` : "Not approved yet. Nothing from this source can reach a model.";
  $("#approve").disabled = t.anon_status === "approved";
  $("#approve").classList.toggle("done", t.anon_status === "approved");
  $("#approve").textContent = t.anon_status === "approved" ? "Approved" : "Approve for models";
}

async function addTerm(action) {
  const term = $("#term").value.trim();
  if (!term) return;
  await api(`/api/studies/${state.study.id}/terms`, { json: { term, action, label: $("#term-label").value } });
  $("#term").value = "";
  toast(action === "redact" ? `"${term}" will be hidden in every source in this study.` : `"${term}" will never be hidden in this study.`);
  await loadReview();
}

// ---------------------------------------------------------------- findings and feedback

function feedback(type, item) {
  return `<div class="fb" data-type="${type}" data-id="${item.id}">
    <button class="tiny ${item.rating === 1 ? "on" : ""}" data-rate="1">Good</button>
    <button class="tiny ${item.rating === -1 ? "on" : ""}" data-rate="-1">Off</button>
    <button class="tiny" data-correct>Correct</button></div>`;
}

function quotes(list) {
  return list.length ? `<ul class="quotes">${list.slice(0, 4).map((q) => `<li>“${esc(q.quote)}” <span class="muted small">${esc(q.title)}</span></li>`).join("")}${list.length > 4 ? `<li class="muted small">and ${list.length - 4} more</li>` : ""}</ul>` : `<p class="muted small">No quotes cited.</p>`;
}

async function loadFindings() {
  const r = (state.results = await api(`/api/studies/${state.study.id}/results`));
  $("#themes").innerHTML = r.themes.map((t) => `<div class="item"><h3>${esc(t.name)}</h3><p>${esc(t.description)}</p>${quotes(t.quotes)}${feedback("theme", t)}</div>`).join("") || empty();
  $("#insights").innerHTML = r.insights.map((t, i) => `<div class="item"><h3>${i + 1}. ${esc(t.statement)} <span class="pill ${t.confidence}">${esc(t.confidence)}</span></h3><p>${esc(t.why_it_matters)}</p>${quotes(t.quotes)}${feedback("insight", t)}</div>`).join("") || empty();
  $("#opportunities").innerHTML = r.opportunities.map((o) => `<div class="item"><h3>${esc(o.how_might_we)} <span class="pill">${esc(o.impact)} impact</span></h3><p>${esc(o.description)}</p><p class="small muted">From insights ${o.insight_numbers.join(", ") || "none"}</p>${feedback("opportunity", o)}</div>`).join("") || empty();
  $("#summaries").innerHTML = r.summaries.map((s) => `<div class="item"><h3>${esc(s.title)}</h3><p class="small muted">${esc(s.participant)}</p><p>${esc(s.summary)}</p></div>`).join("") || empty();
  wireFeedback();
}

const empty = () => `<p class="muted">Nothing yet. On Sources, summarize your approved sources, then find themes.</p>`;

function wireFeedback() {
  $$(".fb").forEach((fb) => {
    const { type, id } = fb.dataset;
    $$("[data-rate]", fb).forEach((b) => (b.onclick = guard(async () => {
      const value = b.classList.contains("on") ? 0 : +b.dataset.rate;
      await api("/api/rate", { json: { item_type: type, item_id: +id, value } });
      $$("[data-rate]", fb).forEach((x) => x.classList.toggle("on", value !== 0 && x === b));
    })));
    $("[data-correct]", fb).onclick = () => {
      if ($(".correct", fb)) return;
      fb.insertAdjacentHTML("beforeend", `<div class="correct">
        <label>What it should say<textarea rows="2" class="c-text"></textarea></label>
        <label>Why (the more specific, the better it learns)<input class="c-why" placeholder="for example: in our business a req is an opening, not a requirement"></label>
        <details><summary>Add a glossary term too</summary><div class="row wrap"><input class="c-term" placeholder="Term"><input class="c-mean" placeholder="What it means here"><input class="c-also" placeholder="Also called"></div></details>
        <button class="primary c-save">Save correction</button></div>`);
      $(".c-save", fb).onclick = guard(async () => {
        const term = $(".c-term", fb).value.trim();
        const r = await api("/api/correct", { json: { item_type: type, item_id: +id, corrected_text: $(".c-text", fb).value, reason: $(".c-why", fb).value, glossary_term: term ? { term, meaning: $(".c-mean", fb).value, also_called: $(".c-also", fb).value } : null } });
        toast(r.split === "test" ? "Saved as a test case. Evals will check whether the tool learns to get this right." : "Saved as a lesson. Future runs in this study will see it.");
        $(".correct", fb).remove();
      });
    };
  });
}

// ---------------------------------------------------------------- highlights

async function loadHighlights() {
  const r = (state.results = await api(`/api/studies/${state.study.id}/results`));
  const titles = [...new Set(r.highlights.map((h) => h.title))];
  const keep = $("#hl-source").value;
  $("#hl-source").innerHTML = `<option value="">All sources</option>` + titles.map((t) => `<option>${esc(t)}</option>`).join("");
  $("#hl-source").value = keep;
  renderHighlights();
}

function renderHighlights() {
  const f = $("#hl-filter").value.toLowerCase();
  const src = $("#hl-source").value;
  const list = state.results.highlights.filter((h) => (!src || h.title === src) && (!f || (h.quote + " " + h.tags.join(" ")).toLowerCase().includes(f)));
  $("#highlights").innerHTML = list.map((h) => `<div class="item"><p>“${esc(h.quote)}”</p>
    <p class="small"><span class="muted">${esc(h.title)} · ${esc(h.speaker)}</span> ${h.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")} <span class="pill ${h.sentiment}">${esc(h.sentiment)}</span>
    <span class="pill ${h.grounding === 1 ? "ok" : h.grounding > 0 ? "wait" : "bad"}" title="Is this quote really in the transcript?">${h.grounding === 1 ? "exact quote" : h.grounding > 0 ? "close quote" : "not found in transcript"}</span></p>
    ${h.note ? `<p class="small muted">${esc(h.note)}</p>` : ""}${feedback("highlight", h)}</div>`).join("") || empty();
  wireFeedback();
}

// ---------------------------------------------------------------- ask

async function ask() {
  const question = $("#question").value.trim();
  if (!question) return;
  $("#answer").innerHTML = `<p class="muted">Thinking…</p>`;
  const r = await api(`/api/studies/${state.study.id}/ask`, { json: { question, ...model() } });
  $("#answer").innerHTML = `<p>${esc(r.answer)}</p>${quotes(r.quotes || [])}${r.caveats ? `<p class="small muted">${esc(r.caveats)}</p>` : ""}`;
}

// ---------------------------------------------------------------- context, glossary, terms, corrections

async function loadContext() {
  state.study = await api(`/api/studies/${state.study.id}`);
  const s = state.study;
  $("#ctx").value = s.context;
  $("#instr").value = s.instructions;
  $("#glossary").innerHTML = s.glossary.length ? `<tr><th>Term</th><th>Means</th><th>Also called</th><th>Not the same as</th><th></th></tr>` + s.glossary.map((g) => `<tr><td><b>${esc(g.term)}</b>${g.source === "correction" ? ' <span class="pill">from a correction</span>' : ""}</td><td>${esc(g.meaning)}</td><td>${esc(g.also_called)}</td><td>${esc(g.not_to_be_confused_with)}</td><td class="right"><button class="ghost" data-gdel="${g.id}">Remove</button></td></tr>`).join("") : `<tr><td class="muted">No terms yet.</td></tr>`;
  $$("[data-gdel]").forEach((b) => (b.onclick = guard(async () => { await api(`/api/glossary/${b.dataset.gdel}`, { method: "DELETE" }); loadContext(); })));
  $("#terms").innerHTML = s.terms.length ? s.terms.map((t) => `<tr><td>${esc(t.term)}</td><td>${t.action === "redact" ? "always hidden as " + esc(t.label) : "never hidden"}</td><td class="right"><button class="ghost" data-tdel="${t.id}">Remove</button></td></tr>`).join("") : `<tr><td class="muted">Add these from a review screen.</td></tr>`;
  $$("[data-tdel]").forEach((b) => (b.onclick = guard(async () => { await api(`/api/terms/${b.dataset.tdel}`, { method: "DELETE" }); loadContext(); })));
  const cs = await api(`/api/studies/${s.id}/corrections`);
  $("#corrections").innerHTML = cs.length ? `<tr><th>Was</th><th>Should be</th><th>Why</th><th>Used as</th><th></th></tr>` + cs.map((c) => `<tr><td class="small">${esc(c.original_text)}</td><td>${esc(c.corrected_text)}</td><td class="small">${esc(c.reason)}</td><td><span class="pill ${c.split === "test" ? "wait" : "ok"}">${c.split}</span></td><td class="right"><button class="ghost" data-cdel="${c.id}">Remove</button></td></tr>`).join("") : `<tr><td class="muted">Use Correct on any finding or highlight.</td></tr>`;
  $$("[data-cdel]").forEach((b) => (b.onclick = guard(async () => { await api(`/api/corrections/${b.dataset.cdel}`, { method: "DELETE" }); loadContext(); })));
}

// ---------------------------------------------------------------- runs (traces)

function scoreList(scores) {
  return Object.entries(scores || {}).map(([k, v]) => `<span class="score" title="${esc(k)}">${esc(k.replaceAll("_", " "))} <b>${pct(v)}</b></span>`).join(" ");
}

async function loadRuns() {
  const runs = await api(`/api/runs?study_id=${state.study.id}`);
  const lf = state.status.tracing.langfuse_url;
  $("#runs").innerHTML = runs.length ? `<tr><th>When</th><th>What</th><th>Model</th><th>Scores</th><th>Cost</th><th></th></tr>` + runs.map((r) => {
    const s = JSON.parse(r.scores_json || "{}");
    return `<tr class="${r.status}"><td class="small">${esc(r.started_at.replace("T", " ").slice(0, 16))}</td><td>${esc(r.kind)}<div class="small muted">${esc(r.prompt_version)} · ${r.calls} call(s) · ${(r.latency_ms / 1000).toFixed(1)} s</div>${r.error ? `<div class="small bad">${esc(r.error)}</div>` : ""}</td>
      <td class="small">${esc(r.provider)}<br>${esc(r.model)}</td><td>${scoreList(s)}</td><td class="small">${r.cost_usd ? "$" + r.cost_usd.toFixed(4) : "free"}</td>
      <td class="right"><button data-run="${r.id}">Open</button>${lf && r.langfuse_trace_id ? `<a class="small" target="_blank" href="${esc(lf)}/trace/${esc(r.langfuse_trace_id)}">Langfuse</a>` : ""}</td></tr>`;
  }).join("") : `<tr><td class="muted">No runs yet.</td></tr>`;
  $$("[data-run]").forEach((b) => (b.onclick = guard(() => openRun(b.dataset.run))));
}

async function openRun(id) {
  const r = await api(`/api/runs/${id}`);
  const box = $("#run-detail");
  box.classList.remove("hidden");
  box.innerHTML = `<h2>Run ${r.id}: ${esc(r.kind)}</h2><p class="small muted">Settings: ${esc(r.settings_json)}</p>` + r.calls.map((c) => `<details class="call"><summary>${esc(c.step)} · ${c.input_tokens} in / ${c.output_tokens} out · ${(c.latency_ms / 1000).toFixed(1)} s${c.error ? " · error" : ""}</summary>
    <h4>System prompt</h4><pre>${esc(c.system_prompt)}</pre><h4>User prompt</h4><pre>${esc(c.user_prompt)}</pre><h4>Answer</h4><pre>${esc(c.output_text || c.error)}</pre></details>`).join("");
  box.scrollIntoView({ behavior: "smooth" });
}

// ---------------------------------------------------------------- evals

async function loadEvals() {
  const list = await api("/api/evals");
  const names = [...new Set(list.flatMap((r) => Object.keys(r.scores)))].filter((n) => !n.startsWith("hide_recall_"));
  $("#eval-results").innerHTML = list.length ? `<tr><th>When</th><th>Eval</th><th>Model</th>${names.map((n) => `<th class="small">${esc(n.replaceAll("_", " "))}</th>`).join("")}<th></th></tr>` + list.map((r) => `<tr><td class="small">${esc((r.created_at || "").replace("T", " ").slice(0, 16))}</td><td>${esc(r.kind)}<div class="small muted">${r.settings && r.settings.lessons !== undefined ? `${r.settings.lessons} lessons, ${r.settings.glossary_terms} glossary terms` : ""}</div></td><td class="small">${esc(r.provider)} ${esc(r.model)}</td>${names.map((n) => `<td>${pct(r.scores[n])}</td>`).join("")}<td><button data-ev="${esc(r.file)}">Open</button></td></tr>`).join("") : `<tr><td class="muted">No results yet.</td></tr>`;
  $$("[data-ev]").forEach((b) => (b.onclick = guard(() => openEval(b.dataset.ev))));
}

async function openEval(file) {
  const r = await api(`/api/evals/${encodeURIComponent(file)}`);
  const box = $("#eval-detail");
  box.classList.remove("hidden");
  let body = "";
  if (r.kind === "anonymize") body = r.cases.map((c) => `<div class="item ${c.leaked.length ? "badline" : ""}"><b>${esc(c.id)}</b> <span class="small muted">${esc(c.note)}</span>${c.leaked.length ? `<p class="bad">Leaked: ${c.leaked.map(esc).join(", ")}</p>` : ""}${c.wrongly_hidden.length ? `<p class="bad">Hidden by mistake: ${c.wrongly_hidden.map(esc).join(", ")}</p>` : ""}<pre>${esc(c.output)}</pre></div>`).join("");
  if (r.kind === "synthesis") body = `<h3>Expected themes</h3>${r.themes_expected.map((t) => `<p>${t.found ? "found" : "<b class='bad'>missed</b>"}: ${esc(t.theme)}</p>`).join("")}
    <h3>Themes it made</h3>${r.themes_made.map((t) => `<p><b>${esc(t.name)}</b>: ${esc(t.description)}</p>`).join("")}
    <h3>Insights</h3><ol>${(r.insights_made || []).map((i) => `<li>${esc(i)}</li>`).join("")}</ol>
    <h3>Summaries</h3>${(r.summaries || []).map((s) => `<p><b>${esc(s.title)}</b>: ${esc(s.summary)}</p>`).join("")}
    ${r.judged.length ? `<h3>Judge</h3>${r.judged.map((j) => `<p>${j.score}/5 · ${esc(j.insight)}<br><span class="small muted">${esc(j.reason)}</span></p>`).join("")}` : ""}`;
  if (r.kind === "corrections") body = r.cases.map((c) => `<div class="item ${c.fixed ? "" : "badline"}"><p class="small muted">${esc(c.item_type)} · ${c.split} · judge ${c.score}/5</p><p><b>Your fix:</b> ${esc(c.corrected)}</p><p><b>New output:</b> ${esc(c.new_output)}</p><p class="small muted">${esc(c.judge_reason)}</p></div>`).join("");
  if (r.kind === "compare") {
    const names = [...new Set(r.rows.flatMap((x) => Object.keys(x.scores)))];
    const cols = r.rows;
    body = `<table><tr><th>Score</th>${cols.map((c) => `<th>${esc(c.spec)}</th>`).join("")}</tr>
      ${names.map((n) => `<tr><td class="small">${esc(n.replaceAll("_", " "))}</td>${cols.map((c) => `<td>${pct(c.scores[n])}</td>`).join("")}</tr>`).join("")}
      <tr><td class="small">cost</td>${cols.map((c) => `<td>${c.error ? "" : "$" + (c.cost_usd || 0).toFixed(4)}</td>`).join("")}</tr>
      <tr><td class="small">model time</td>${cols.map((c) => `<td>${c.error ? "" : ((c.latency_ms || 0) / 1000).toFixed(1) + "s"}</td>`).join("")}</tr></table>
      <div class="grid2" style="grid-template-columns: repeat(${cols.length}, 1fr); margin-top: 14px">${cols.map((c) => `<div><h3>${esc(c.spec)}</h3>${c.error ? `<p class="bad">${esc(c.error)}</p>` : `
        <p class="small muted">Themes</p>${c.themes_made.map((t) => `<p><b>${esc(t.name)}</b>: ${esc(t.description)}</p>`).join("")}
        <p class="small muted">Insights</p><ol>${c.insights_made.map((i) => `<li>${esc(i)}</li>`).join("")}</ol>`}</div>`).join("")}</div>`;
  }
  box.innerHTML = `<h2>${esc(r.kind)} eval, run ${r.run_id}</h2><p>${scoreList(r.scores)}</p><p class="small muted">Settings: ${esc(JSON.stringify(r.settings))}</p>${body}`;
  box.scrollIntoView({ behavior: "smooth" });
}

async function runEval(kind) {
  const judgeSel = $("#ev-judge").value;
  const body = { kind, ...model(), study_id: state.study.id, split: $("#ev-split").value, use_lessons: $("#ev-lessons").checked };
  if (kind === "compare") {
    body.specs = $$(".cmp").filter((c) => c.checked).map((c) => c.value);
    if (!body.specs.length) throw new Error("Tick at least one model to compare.");
  }
  if (kind === "corrections" || ((kind === "synthesis" || kind === "compare") && $("#ev-judge-synth").checked)) {
    body.judge = judgeSel || body.provider;
    body.judge_model = judgeSel ? null : body.model;
  }
  const { job } = await api("/api/evals", { json: body });
  await watchJob(job, async () => { await loadEvals(); });
}

// ---------------------------------------------------------------- export

async function loadExport() {
  const url = `/api/studies/${state.study.id}/export.md`;
  $("#export-link").href = url;
  $("#export-link").setAttribute("download", (state.study.name || "study").replace(/[^\w-]+/g, "-") + ".md");
  $("#export-preview").textContent = await (await fetch(url)).text();
}

// ---------------------------------------------------------------- wiring

function wire() {
  $$("#tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
  $("#study").onchange = guard(selectStudy);
  $("#provider").onchange = () => { localStorage.provider = $("#provider").value; fillModels(); };
  $("#model").onchange = () => (localStorage["model_" + $("#provider").value] = $("#model").value);
  $("#new-study").onclick = guard(async () => {
    const name = prompt("Name the study");
    if (!name) return;
    const { id } = await api("/api/studies", { json: { name } });
    await loadStudies(id);
    showTab("context");
  });
  const drop = $("#drop");
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = guard(async (e) => { e.preventDefault(); drop.classList.remove("over"); await uploadFiles(e.dataTransfer.files); });
  $("#files").onchange = guard(async (e) => { await uploadFiles(e.target.files); e.target.value = ""; });
  $("#paste-add").onclick = guard(async () => {
    await api(`/api/studies/${state.study.id}/paste`, { json: { title: $("#paste-title").value, text: $("#paste-text").value, source_kind: $("#source-kind").value } });
    $("#paste-title").value = $("#paste-text").value = "";
    loadSources();
  });
  $("#links-add").onclick = guard(async () => {
    const urls = $("#links").value.split(/\s+/).filter((u) => /^https?:\/\//.test(u));
    if (!urls.length) return toast("Add links that start with https://", true);
    await api(`/api/studies/${state.study.id}/links`, { json: { urls, source_kind: $("#source-kind").value } });
    $("#links").value = "";
    loadSources();
  });
  $("#summarize").onclick = guard(async () => {
    const { job } = await api(`/api/studies/${state.study.id}/summarize`, { json: model() });
    await watchJob(job, loadSources);
  });
  $("#synthesize").onclick = guard(async () => {
    const { job } = await api(`/api/studies/${state.study.id}/synthesize`, { json: { ...model(), goal: $("#goal").value } });
    await watchJob(job, () => showTab("findings"));
  });
  $("#review-pick").onchange = () => { state.reviewId = +$("#review-pick").value; guard(loadReview)(); };
  $("#show-original").onchange = guard(loadReview);
  $("#term-hide").onclick = guard(() => addTerm("redact"));
  $("#term-keep").onclick = guard(() => addTerm("keep"));
  $("#approve").onclick = guard(async () => {
    await api(`/api/transcripts/${state.reviewId}/approve`, { method: "POST" });
    state.sources = await api(`/api/studies/${state.study.id}/transcripts`);
    const next = state.sources.find((t) => t.media_status === "ready" && t.anon_status !== "approved");
    toast(next ? "Approved. Here's the next one." : "Approved. Everything is reviewed.");
    if (next) state.reviewId = next.id;
    loadReview();
  });
  $("#hl-filter").oninput = renderHighlights;
  $("#hl-source").onchange = renderHighlights;
  $("#ask-go").onclick = guard(ask);
  $("#question").onkeydown = (e) => e.key === "Enter" && guard(ask)();
  $("#save-ctx").onclick = guard(async () => {
    await api(`/api/studies/${state.study.id}`, { method: "PATCH", json: { context: $("#ctx").value, instructions: $("#instr").value } });
    toast("Saved. The next run uses it.");
  });
  $("#g-add").onclick = guard(async () => {
    const term = $("#g-term").value.trim();
    if (!term) return;
    await api(`/api/studies/${state.study.id}/glossary`, { json: { term, meaning: $("#g-meaning").value, also_called: $("#g-also").value, not_to_be_confused_with: $("#g-not").value } });
    ["#g-term", "#g-meaning", "#g-also", "#g-not"].forEach((s) => ($(s).value = ""));
    loadContext();
  });
  $$("[data-eval]").forEach((b) => (b.onclick = guard(() => runEval(b.dataset.eval))));
}

wire();
guard(async () => { await loadStatus(); await loadStudies(); })();
