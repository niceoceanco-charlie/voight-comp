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
  const prev = $("#engine").value || localStorage.engine || "scripts";
  $("#engine").innerHTML = engineGroups().map((g) => `<optgroup label="${esc(g.label)}">${g.items.map((i) => `<option value="${esc(i.spec)}">${esc(i.name)}</option>`).join("")}</optgroup>`).join("");
  $("#engine").value = engineGroups().some((g) => g.items.some((i) => i.spec === prev)) ? prev : "scripts";
  const l = state.status;
  const light = (on, label, tip, bad) => `<span class="light ${on ? "on" : bad ? "bad" : ""}" title="${esc(tip)}">${label}</span>`;
  $("#lights").innerHTML =
    light(p.anthropic.ready, "Claude", p.anthropic.ready ? "Signed in" : "Add ANTHROPIC_API_KEY to .env, or run ant auth login") +
    light(p.ollama.ready, "Ollama", p.ollama.ready ? p.ollama.models.join(", ") : "Open the Ollama app") +
    light(l.tracing.langfuse, "Langfuse", l.tracing.langfuse ? `Keys accepted by ${l.tracing.langfuse_url}` : l.tracing.langfuse_error || "Optional: add Langfuse keys to .env", !!l.tracing.langfuse_error) +
    light(l.name_finder, "Name finder", "spaCy model for names, companies and places");
  const s = l.storage;
  $("#storage").textContent = `Stored here: ${mb(s.media_bytes) || "0 MB"} of recordings and pictures, ${mb(s.database_bytes)} database. ${(s.disk_free_bytes / 1e9).toFixed(0)} GB free on this disk. Upload limit ${s.max_upload_mb} MB per file. Speech to text: ${l.whisper.backend} (${l.whisper.model}). Pictures: ${l.vision_model}.`;
}

// Every model you can pick, in three groups. A spec reads "scripts", "ollama:qwen3:8b" or "anthropic:claude-opus-5-5".
function engineGroups() {
  const p = state.status.providers;
  const om = p.ollama.models.length ? p.ollama.models : [p.ollama.default];
  return [
    { label: "No model", items: [{ spec: "scripts", name: "No model (scripts)" }] },
    { label: p.ollama.ready ? "On your Mac (Ollama)" : "On your Mac (Ollama, not running)", items: om.map((m) => ({ spec: `ollama:${m}`, name: m })) },
    { label: p.anthropic.ready ? "Cloud (Claude)" : "Cloud (Claude, not set up)", items: p.anthropic.models.map((m) => ({ spec: `anthropic:${m}`, name: (p.anthropic.names || {})[m] || m })) },
  ];
}
const specName = (spec) => { for (const g of engineGroups()) for (const i of g.items) if (i.spec === spec) return g.label.startsWith("On your Mac") ? `${i.name} (Ollama)` : i.name; return spec; };
const parseSpec = (spec) => { const i = spec.indexOf(":"); return i < 0 ? { provider: spec, model: null } : { provider: spec.slice(0, i), model: spec.slice(i + 1) }; };
const model = () => parseSpec($("#engine").value || "scripts");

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
  await loadCompareCard();
  await loadLoop();
  const list = await api("/api/evals");
  const names = [...new Set(list.flatMap((r) => Object.keys(r.scores)))].filter((n) => !n.startsWith("hide_recall_"));
  $("#eval-results").innerHTML = list.length ? `<tr><th>When</th><th>Eval</th><th>Model</th>${names.map((n) => `<th class="small">${esc(n.replaceAll("_", " "))}</th>`).join("")}<th></th></tr>` + list.map((r) => `<tr><td class="small">${esc((r.created_at || "").replace("T", " ").slice(0, 16))}</td><td>${esc(KINDS[r.kind] || r.kind)}<div class="small muted">${r.settings && r.settings.lessons !== undefined ? `${r.settings.lessons} lessons, ${r.settings.glossary_terms} glossary terms` : ""}</div></td><td class="small">${r.provider === "compare" ? "" : esc(r.provider) + " "}${esc(r.model)}</td>${names.map((n) => `<td>${pct(r.scores[n])}</td>`).join("")}<td><button data-ev="${esc(r.file)}">Open</button></td></tr>`).join("") : `<tr><td class="muted">No results yet.</td></tr>`;
  $$("[data-ev]").forEach((b) => (b.onclick = guard(() => openEval(b.dataset.ev))));
}

// ---------------------------------------------------------------- improvement rounds

async function loadLoop() {
  const d = await api("/api/loop");
  state.loop = d;
  const series = [...new Map(d.rounds.map((r) => [r.judge_fingerprint, r.judge_name])).entries()];
  const sel = $("#loop-series");
  const keep = sel.value;
  sel.innerHTML = series.length ? series.map(([fp, name]) => `<option value="${esc(fp)}">Judge: ${esc(name)}</option>`).join("") : `<option value="">No rounds yet</option>`;
  if (keep && series.some(([fp]) => fp === keep)) sel.value = keep;
  else if (series.length) sel.value = series[series.length - 1][0];
  sel.onchange = () => drawLoop();
  $("#loop-judge").innerHTML = `<option value="">Judge: ${esc(d.judge_name)} (frozen)</option><option value="standin">Judge: stand-in rules (free)</option>`;
  drawLoop();
}

function drawLoop() {
  const fp = $("#loop-series").value;
  const all = (state.loop && state.loop.rounds) || [];
  const rounds = all.filter((r) => r.judge_fingerprint === fp);
  const score = (r, split) => (r[split][r.spec] || {}).judge_average;
  const W = 760, H = 220, L = 40, R = 16, T = 14, B = 34;
  const x = (i) => L + (rounds.length < 2 ? (W - L - R) / 2 : (i * (W - L - R)) / (rounds.length - 1));
  const y = (v) => T + ((5 - v) * (H - T - B)) / 4;
  let svg = "";
  if (rounds.length) {
    for (let v = 1; v <= 5; v++) svg += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 10}" y="${y(v) + 4}" class="axis" text-anchor="end">${v}</text>`;
    for (const [split, cls] of [["held_out", "held"], ["working", "work"]]) {
      const pts = rounds.map((r, i) => [x(i), score(r, split)]).filter((p) => p[1] != null);
      svg += `<polyline class="${cls}" points="${pts.map(([a, b]) => `${a},${y(b)}`).join(" ")}"/>`;
      rounds.forEach((r, i) => {
        const v = score(r, split);
        if (v == null) return;
        const kept = r.decision !== "revert";
        svg += `<circle cx="${x(i)}" cy="${y(v)}" r="5" class="${cls} ${kept ? "kept" : "reverted"}"><title>Round ${r.round}, ${split === "working" ? "working" : "held out"} ${v}: ${esc(r.decision)}</title></circle>`;
      });
    }
    rounds.forEach((r, i) => (svg += `<text x="${x(i)}" y="${H - 12}" class="axis" text-anchor="middle">${r.round}</text>`));
  }
  $("#loop-chart").innerHTML = rounds.length
    ? `<svg viewBox="0 0 ${W} ${H}" class="loop-svg" role="img" aria-label="Judge score by round"><desc>Average judge score from 1 to 5 for each round</desc>${svg}</svg>
       <p class="legend small"><span class="key work"></span>Working set <span class="key held"></span>Held-out set <span class="muted">Filled dot: kept. Hollow dot: reverted. X axis: round.</span></p>`
    : `<p class="muted">No rounds yet. Run one below, or in Terminal: <code>uv run python -m voight_comp loop round</code></p>`;
  const last = all[all.length - 1];
  const tr = last && last.trust && last.trust.rounds && last.trust.rounds.length ? last.trust.rounds : [];
  $("#loop-trust").textContent = last && last.trust_flag ? last.trust_flag : tr.length ? `You agreed with the judge: ${tr.map((t) => `round ${t.round} ${Math.round(t.rate * 100)}%`).join(", ")}` : "No spot checks on rounds yet.";
  $("#loop-table").innerHTML = rounds.length ? `<tr><th>Round</th><th>Change</th><th>Working</th><th>Held out</th><th>Decision</th><th></th></tr>` + rounds.slice().reverse().map((r) => `<tr><td>${r.round}<div class="small muted">${esc(r.commit)}</div></td><td>${esc(r.change || "Baseline")}<div class="small muted">${r.judge_real ? "Real judge" : "Stand-in judge"} · ${esc(r.testset)} test set</div></td><td class="score-n">${score(r, "working") ?? "–"}</td><td class="score-n">${score(r, "held_out") ?? "–"}</td><td><span class="pill ${r.decision === "revert" ? "bad" : "ok"}">${esc(r.decision)}</span><div class="small muted">${esc(r.why)}</div></td><td><button data-round="${r.round}">Report</button></td></tr>`).join("") : "";
  document.querySelectorAll("[data-round]").forEach((b) => (b.onclick = guard(async () => {
    const rep = await api(`/api/loop/report/${b.dataset.round}`);
    const pre = $("#loop-report");
    pre.textContent = rep.markdown;
    pre.classList.remove("hidden");
    pre.scrollIntoView({ behavior: "smooth", block: "nearest" });
  })));
}

async function runRound() {
  const { job } = await api("/api/loop/round", { json: { change: $("#loop-change").value.trim(), judge: $("#loop-judge").value } });
  await watchJob(job, async () => {
    $("#loop-change").value = "";
    await loadLoop();
  });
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
  if (r.kind === "model_compare") return openCompare({ ...r, file });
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
  if (kind === "corrections" || (kind === "synthesis" && $("#ev-judge-synth").checked)) {
    body.judge = judgeSel || body.provider;
    body.judge_model = judgeSel ? null : body.model;
  }
  const { job } = await api("/api/evals", { json: body });
  await watchJob(job, async () => { await loadEvals(); });
}

// ---------------------------------------------------------------- compare models on your transcripts

const KINDS = { model_compare: "Compare models", compare: "Fixed study, each model", synthesis: "Fixed study", anonymize: "Anonymizer", corrections: "Your corrections" };
const RUBRIC = [["theme_support", "Theme support"], ["insight_support", "Insight support"], ["coverage", "Coverage"], ["specificity", "Specificity"], ["glossary_use", "Glossary use"]];
const CHECKS = [["quotes_word_for_word", "Quotes word for word"], ["themes_with_2_quotes", "Themes with 2+ quotes"], ["citation_validity", "Citations point at real quotes"], ["evidence_coverage", "Quotes used"]];
const usd = (v) => "$" + (v || 0).toFixed((v || 0) < 0.1 ? 4 : 2);

async function loadCompareCard() {
  const all = state.sources.length ? state.sources : await api(`/api/studies/${state.study.id}/transcripts`);
  const sources = all.filter((t) => t.anon_status === "approved");
  const waiting = all.length - sources.length;
  const keepS = new Set($$(".cmp-src:checked").map((c) => c.value));
  $("#cmp-sources").innerHTML = sources.length ? sources.map((t, i) => `<label class="check"><input type="checkbox" class="cmp-src" value="${t.id}" ${keepS.size ? (keepS.has(String(t.id)) ? "checked" : "") : i === 0 ? "checked" : ""}> ${esc(t.title)}</label>`).join("") : `<p class="muted small">Approve a source on Review first.</p>`;
  // Say why a source is missing and why only one is ticked, so a 1-transcript run isn't a surprise.
  $("#cmp-sources").insertAdjacentHTML("beforeend", `<p class="small muted">${sources.length > 1 ? "Only the first is ticked, to keep paid runs small. Tick more to compare on more." : ""}${waiting ? ` ${waiting} more ${waiting === 1 ? "source isn't" : "sources aren't"} listed: approve ${waiting === 1 ? "it" : "them"} on Review first.` : ""}</p>`);
  const keepM = new Set($$(".cmp-m:checked").map((c) => c.value));
  const groups = engineGroups();
  // Haiku is the cheap Claude default; tick Opus or Fable yourself when a run is worth it.
  const defaults = new Set(["scripts", groups[1]?.items[0]?.spec, "anthropic:claude-haiku-5-5"]);
  $("#cmp-models").innerHTML = groups.map((g) => `<p class="small muted grp">${esc(g.label)}</p>` + g.items.map((i) => `<label class="check"><input type="checkbox" class="cmp-m" value="${esc(i.spec)}" ${(keepM.size ? keepM.has(i.spec) : defaults.has(i.spec)) ? "checked" : ""}> ${esc(i.name)}</label>`).join("")).join("");
  const prevJ = $("#cmp-judge").options.length ? $("#cmp-judge").value : ((await api("/api/settings")).default_judge ?? "anthropic:claude-fable-5-2");
  $("#cmp-judge").innerHTML = `<option value="">No judge (code checks only)</option>` + groups.slice(1).map((g) => `<optgroup label="${esc(g.label)}">${g.items.map((i) => `<option value="${esc(i.spec)}">${esc(i.name)}</option>`).join("")}</optgroup>`).join("");
  $("#cmp-judge").value = prevJ;
  $$(".cmp-src, .cmp-m").forEach((c) => (c.onchange = guard(compareEstimate)));
  // The judge you pick is remembered as your default judge.
  $("#cmp-judge").onchange = guard(async () => { await api("/api/settings", { json: { default_judge: $("#cmp-judge").value } }); await compareEstimate(); toast("Default judge saved"); });
  await compareEstimate();
  const t = await api("/api/compare/trust");
  $("#cmp-trust").textContent = t.checked ? `Spot checks so far: you agreed with the judge on ${t.agreed} of ${t.checked} grades (${Math.round(t.rate * 100)}%).` : "No spot checks yet. Open a comparison below and agree or disagree with a few of the judge's grades.";
}

function compareBody() {
  return { study_id: state.study.id, transcript_ids: $$(".cmp-src:checked").map((c) => +c.value), specs: $$(".cmp-m:checked").map((c) => c.value), judge: $("#cmp-judge").value, goal: $("#goal").value || "" };
}

async function compareEstimate() {
  const e = await api("/api/compare/estimate", { json: compareBody() });
  if (document.activeElement !== $("#cap")) $("#cap").value = e.cap_usd;
  const cloud = e.estimate_usd > 0;
  $("#cmp-cost").innerHTML = `${e.characters.toLocaleString()} characters. ${cloud ? `Claude calls: about <b>${usd(e.estimate_usd)}</b> (a rough guess; the real cost is worked out from token counts after the run).` : "No paid calls: nothing here goes to Claude."} Spent on Claude in the last 24 hours: ${usd(e.spent_24h_usd)} of your ${usd(e.cap_usd)} cap.`;
}

async function runCompare() {
  const body = compareBody();
  if (!body.transcript_ids.length) throw new Error("Tick at least one transcript.");
  if (!body.specs.length) throw new Error("Tick at least one model.");
  const { job } = await api("/api/compare", { json: body });
  await watchJob(job, async (j) => { await loadEvals(); if (j.results[0]) openCompare(j.results[0]); });
}

function openCompare(r) {
  const box = $("#eval-detail");
  box.classList.remove("hidden");
  const rows = r.rows;
  const ok = rows.filter((x) => !x.error);
  const spot = Object.fromEntries((r.spot_checks || []).map((s) => [s.spec + "|" + s.key, s.agree]));
  const head = `<tr><th></th>${rows.map((x) => `<th>${esc(x.name)}${x.judge ? ` <span class="muted">(${esc(x.judge.label)})</span>` : ""}</th>`).join("")}</tr>`;
  const line = (label, f) => `<tr><td class="small">${label}</td>${rows.map((x) => `<td>${x.error ? "" : f(x)}</td>`).join("")}</tr>`;
  const judged = ok.some((x) => x.judge);
  const table = `<table class="cmp-table">${head}
    ${rows.some((x) => x.error) ? `<tr><td class="small">Error</td>${rows.map((x) => `<td class="small bad">${esc(x.error || "")}</td>`).join("")}</tr>` : ""}
    ${judged ? line("<b>Judge average</b> (1 to 5)", (x) => (x.judge ? `<b>${x.judge.average}</b>` : "")) : ""}
    ${judged ? RUBRIC.map(([k, n]) => line(n, (x) => (x.judge ? x.judge.scores[k] : ""))).join("") : ""}
    ${CHECKS.map(([k, n]) => line(n, (x) => pct(x.checks[k]))).join("")}
    ${line("Themes, insights, opportunities", (x) => `${x.output.themes.length}, ${x.output.insights.length}, ${x.output.opportunities.length}`)}
    ${line("Tokens in / out", (x) => (x.input_tokens ? `${x.input_tokens.toLocaleString()} / ${x.output_tokens.toLocaleString()}` : "none"))}
    ${line("Cost", (x) => (x.cost_usd ? usd(x.cost_usd) : "free"))}
    ${line("Time", (x) => `${x.seconds}s`)}</table>`;
  const j = r.judge;
  const judgeNote = j ? `Judge: ${esc(j.name)}, shown the outputs as ${Object.keys(j.labels).join(", ")} in a shuffled order. Judge cost ${usd(j.cost_usd)} (${j.input_tokens.toLocaleString()} tokens in, ${j.output_tokens.toLocaleString()} out).` : r.judge_error ? `<span class="bad">Judge failed: ${esc(r.judge_error)}</span>` : "No judge on this run.";
  const reasons = ok.filter((x) => x.judge).map((x) => `<div class="item"><h3>${esc(x.name)} <span class="muted small">label ${esc(x.judge.label)} · average ${x.judge.average}</span></h3>
    <p class="small"><b>Best:</b> ${esc(x.judge.best)}<br><b>Worst:</b> ${esc(x.judge.worst)}</p>
    ${RUBRIC.map(([k, n]) => { const s = spot[x.spec + "|" + k]; return `<div class="grade"><span class="score-n">${x.judge.scores[k]}</span><div><b>${n}</b> <span class="small">${esc(x.judge.why[k])}</span></div>
      <div class="agree"><button class="tiny ${s === true ? "on" : ""}" data-spot="${esc(x.spec)}" data-key="${k}" data-agree="1">Agree</button><button class="tiny ${s === false ? "on" : ""}" data-spot="${esc(x.spec)}" data-key="${k}" data-agree="0">Disagree</button></div></div>`; }).join("")}</div>`).join("");
  const outputs = `<div class="cmp-cols" style="grid-template-columns: repeat(${Math.max(1, ok.length)}, minmax(0, 1fr))">${ok.map((x) => `<div><h3>${esc(x.name)}</h3>
    <p class="small muted">Themes</p>${x.output.themes.map((t) => `<p><b>${esc(t.name)}</b>: ${esc(t.description)} <span class="small muted">${t.quotes.length} quotes</span></p>`).join("") || "<p class='muted'>none</p>"}
    <p class="small muted">Insights</p><ol>${x.output.insights.map((i) => `<li>${esc(i.statement)} <span class="small muted">${i.quotes.length} quotes</span></li>`).join("")}</ol>
    <p class="small muted">Opportunities</p><ul>${x.output.opportunities.map((o) => `<li>${esc(o)}</li>`).join("")}</ul></div>`).join("")}</div>`;
  box.innerHTML = `<h2>Compare models · ${esc(when(r.created_at))}</h2>
    <p class="small muted">${r.settings.transcripts.length} transcript(s), ${r.settings.characters.toLocaleString()} characters. Total cost <b>${usd(r.total_cost_usd)}</b>, worked out from the token counts each call reported. ${judgeNote}</p>
    ${table}
    ${reasons ? `<h3>The judge's reasons</h3><p class="small muted">Agree or disagree with a few grades. That is how you learn how far to trust the judge. Each answer also goes to Langfuse.</p>${reasons}` : ""}
    <details open><summary>Outputs side by side</summary>${outputs}</details>`;
  $$("[data-spot]", box).forEach((b) => (b.onclick = guard(async () => {
    const d = await api("/api/compare/spot-check", { json: { file: r.file, spec: b.dataset.spot, key: b.dataset.key, agree: b.dataset.agree === "1" } });
    d.file = r.file;
    openCompare(d);
    loadCompareCard();
  })));
  box.scrollIntoView({ behavior: "smooth" });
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
  $("#engine").onchange = () => (localStorage.engine = $("#engine").value);
  $("#loop-go").onclick = guard(runRound);
  $("#cmp-go").onclick = guard(runCompare);
  $("#cap").onchange = guard(async () => { await api("/api/settings", { json: { spend_cap_usd: +$("#cap").value || 0 } }); await compareEstimate(); toast("Spend cap saved"); });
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
