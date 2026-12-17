// Jobhunt front end: three views over the local API.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "#");
const STATUSES = ["Saved", "Applied", "Interviewing", "Offer", "Rejected"];
const VISA_TEXT = { likely: "Yes", unclear: "Unclear", no: "No" };

const state = { tab: "feed", meta: null, appFilter: "", visaNames: {}, mode: "hybrid",
  roles: JSON.parse(localStorage.getItem("roles") || '["backend","frontend","fullstack","sde","consulting"]'),
  offset: 0, done: false, loading: false, reqId: 0, since: null, refreshSince: null, seenNew: 0 };
const PAGE = 50;
const ROLE_NAMES = { backend: "Backend", frontend: "Frontend", fullstack: "Full stack", sde: "Software engineer", consulting: "Consulting" };
const LEVEL_NAMES = { entry: "SDE 1", mid: "SDE 2", senior: "Senior+", intern: "Intern", unspecified: "" };
if (localStorage.getItem("level") !== null) document.querySelector("#level").value = localStorage.getItem("level");

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (res.status === 401) {               // signed out (cookie expired or password changed)
    location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search);
    throw new Error("Please sign in.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} hours ago`;
  const d = Math.round(s / 86400);
  return d === 1 ? "1 day ago" : `${d} days ago`;
}
function fmtDate(d) {
  if (!d) return "—";
  return new Date(d + (d.length === 10 ? "T00:00:00" : "")).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

let toastTimer;
function toast(msg, showGo = false) {
  $("#toastText").textContent = msg;
  $("#toastGo").hidden = !showGo;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").hidden = true), 7000);
}
$("#toastClose").onclick = () => ($("#toast").hidden = true);
$("#toastGo").onclick = () => { $("#toast").hidden = true; showTab("apps"); };

// ---------- tabs ----------
function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) =>
    b.dataset.tab === tab ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  ["feed", "match", "apps", "recs", "cos"].forEach((t) => ($(`#view-${t}`).hidden = t !== tab));
  ({ feed: loadJobs, match: () => {}, apps: loadApps, recs: loadRecs, cos: loadCompaniesView })[tab]();
}
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

// ---------- meta / refresh ----------
async function loadMeta() {
  const m = await api("/api/meta");
  const first = !state.meta;
  state.meta = m;
  state.visaNames = m.visa_names || {};
  ["#country", "#matchCountry"].forEach((id) => {
    const sel = $(id), cur = sel.value;
    sel.innerHTML = '<option value="">All countries</option>' + m.countries.map((c) => `<option>${esc(c)}</option>`).join("");
    sel.value = m.countries.includes(cur) ? cur : "";
  });
  $("#setupError").hidden = !m.setup_error;
  $("#setupError").innerHTML = m.setup_error ? `<strong>The database isn't connected.</strong> ${esc(m.setup_error)}<br>Set <code>DATABASE_URL</code> in your <code>.env</code> file (see the README) and restart.` : "";
  const when = m.running ? `${(m.stage || "checking job boards").toLowerCase()}…` : m.last_run ? `last checked ${ago(m.last_run)}` : "not checked yet";
  const pending = m.active_jobs - (m.embedded || 0);
  $("#feedMeta").textContent = `${m.active_jobs} open roles from ${m.companies || "your"} companies, ${when}` +
    (!m.running && pending > 0 ? ` · ${pending} not yet searchable by meaning` : "");
  $("#matchIntro").textContent = m.claude
    ? "Paste your resume. The closest roles are found by meaning, then Claude scores and explains each fit."
    : "Paste your resume to find the roles closest to your experience. Add a Claude key to get a fit score and explanation for each.";
  $("#refreshBtn").disabled = m.running;
  const errs = m.errors || [];
  $("#feedErrors").hidden = !errs.length || m.running;
  $("#feedErrors").innerHTML = errs.length ? `<strong>${errs.length} job board${errs.length > 1 ? "s" : ""} couldn’t be read.</strong> Check the board name in companies.yaml: <br>${errs.map(esc).join("<br>")}` : "";
  $("#hunterNotice").hidden = m.recruiter_search;
  $("#recLocField").hidden = m.recruiter_provider !== "apollo";
  if (state.refreshSince && (m.running || state.wasRunning)) {
    const n = m.new_jobs || 0;
    $("#newBanner").hidden = n === 0;
    $("#newBannerText").textContent = m.running ? `${n} new role${n === 1 ? "" : "s"} found so far…` :
      `Refresh finished: ${n} new role${n === 1 ? "" : "s"} added.`;
    $("#newBannerShow").hidden = m.running;
  }
  if (first) loadJobs();
  else if (state.wasRunning && !m.running) {
    if (state.offset <= PAGE || !state.refreshSince) loadJobs();   // don't yank the list away mid-scroll
    if (state.refreshSince && !m.new_jobs) toast("Refresh finished. No new roles since the last check.");
  }
  state.wasRunning = m.running || m.discovering;
  setTimeout(loadMeta, m.running || m.discovering ? 3000 : 60000);
}
$("#refreshBtn").onclick = async () => {
  const r = await api("/api/refresh", { method: "POST" });
  state.refreshSince = r.since;
  $("#refreshBtn").disabled = true;
  toast("Checking every job board for new roles. You can keep browsing.");
  setTimeout(loadMeta, 800);
};
$("#newBannerShow").onclick = () => {
  state.since = state.refreshSince; $("#newBanner").hidden = true; loadJobs();
};

// ---------- feed ----------
function renderRoleChips() {
  $("#roleChips").innerHTML = Object.entries(ROLE_NAMES).map(([k, l]) =>
    `<button type="button" data-role="${k}" aria-pressed="${state.roles.includes(k)}">${l}</button>`).join("");
}
$("#roleChips").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const k = b.dataset.role;
  state.roles = state.roles.includes(k) ? state.roles.filter((x) => x !== k) : [...state.roles, k];
  localStorage.setItem("roles", JSON.stringify(state.roles));
  renderRoleChips(); loadJobs();
});
renderRoleChips();

function feedParams() {
  const p = new URLSearchParams();
  if ($("#country").value) p.set("country", $("#country").value);
  if ($("#visaOnly").checked) p.set("visa_only", "true");
  const q = $("#q").value.trim();
  if (q) { p.set("q", q); p.set("mode", state.mode); }
  if ($("#days").value) p.set("days", $("#days").value);
  if ($("#level").value) p.set("levels", $("#level").value);
  if (state.roles.length && state.roles.length < Object.keys(ROLE_NAMES).length) p.set("categories", state.roles.join(","));
  if (state.since) p.set("since", state.since);
  return p;
}
function updateVisaHint() {
  const c = $("#country").value;
  $("#visaHint").textContent = c && state.visaNames[c]
    ? `Roles likely to sponsor a ${state.visaNames[c]} in ${c}`
    : "Roles likely to sponsor a work visa in their country";
}

// Loads the first page (reset) or the next page when the list is scrolled to the bottom.
async function loadJobs(reset = true) {
  if (reset) { state.offset = 0; state.done = false; state.reqId++; }
  if (state.done || (state.loading && !reset)) return;
  const id = state.reqId;
  state.loading = true;
  updateVisaHint();
  const p = feedParams(); p.set("offset", state.offset); p.set("limit", PAGE);
  const q = $("#q").value.trim();
  $("#moreSentinel").textContent = "Loading…";
  let jobs;
  try { jobs = await api(`/api/jobs?${p}`); }
  catch (err) { state.loading = false; $("#jobCount").textContent = err.message; if (reset) $("#jobs").innerHTML = ""; $("#moreSentinel").textContent = ""; return; }
  if (id !== state.reqId) return;           // filters changed while this page loaded
  state.loading = false;
  state.offset += jobs.length;
  state.done = jobs.length < PAGE;
  const terms = q.toLowerCase().split(/\W+/).filter((w) => w.length > 1);
  const html = jobs.map((j) => jobCard(j, terms)).join("");
  if (reset) {
    $("#jobs").innerHTML = html || `<li class="list-empty">${q && state.mode !== "keyword" ? "No close matches. Try other words, or switch to Keyword to match exact terms." :
      q ? "No role contains those words. Try Meaning to find roles described differently." :
      state.since ? "No new roles since that refresh match these filters." :
      "No roles match these filters. Try another level, more roles, a wider date range or another country."}</li>`;
  } else $("#jobs").insertAdjacentHTML("beforeend", html);
  $("#jobCount").textContent = `${state.offset}${state.done ? "" : "+"} role${state.offset === 1 ? "" : "s"}${q ? ", best match first" : ", newest first"}`;
  $("#moreSentinel").textContent = state.done ? (state.offset > PAGE ? "That's everything for these filters." : "") : "";
  $("#searchExplain").textContent = q ? EXPLAIN[state.mode] : "Visa label comes from the job description, then the official sponsor list for that country";
  $("#compareBtn").hidden = !q;
  $("#sinceChip").hidden = !state.since;
  $("#sinceChip").innerHTML = state.since ? `<span class="query-chip">Only roles added since ${new Date(state.since).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}<button type="button" id="clearSince" aria-label="Show all roles">✕</button></span>` : "";
  if (state.since) $("#clearSince").onclick = () => { state.since = null; loadJobs(); };
}
new IntersectionObserver((entries) => {
  if (entries[0].isIntersecting && state.tab === "feed" && !state.done && !state.loading && state.offset > 0) loadJobs(false);
}, { rootMargin: "600px" }).observe($("#moreSentinel"));

function visaBadge(v, country, reason) {
  const name = state.visaNames[country];
  const label = v === "likely" ? `Likely sponsors${name ? ` · ${name}` : ""}` : v === "no" ? "No sponsorship" : "Sponsorship unclear";
  return `<span class="badge v-${esc(v)}" title="${esc(reason)}">${esc(label)}</span>`;
}

const EXPLAIN = {
  hybrid: "Smart: keyword and meaning results merged with Reciprocal Rank Fusion",
  keyword: "Keyword: Postgres full-text search on title, skills and description",
  semantic: "Meaning: closest roles by embedding similarity (pgvector), even with different words",
};

function skillChips(skills, terms) {
  if (!skills || !skills.length) return "";
  return `<div class="skills">${skills.slice(0, 8).map((s) => {
    const hit = terms.length && terms.some((t) => s.toLowerCase().includes(t));
    return `<span class="skill${hit ? " hit" : ""}">${esc(s)}</span>`;
  }).join("")}</div>`;
}

function roleBadges(j) {
  const r = ROLE_NAMES[j.role_category], l = LEVEL_NAMES[j.role_level];
  return r || l ? `<div class="job-tags">${r ? `<span class="badge role">${esc(r)}</span>` : ""}${l ? `<span class="badge lvl">${esc(l)}</span>` : ""}</div>` : "";
}

function foundBy(j) {
  if (j.keyword_rank != null && j.semantic_rank != null) return "Matched your words and their meaning";
  if (j.keyword_rank != null) return "Matched your words";
  if (j.semantic_rank != null || j.distance != null) return `Similar meaning · ${Math.round((1 - j.distance) * 100)}% match`;
  return "";
}

function jobCard(j, terms = []) {
  const isNew = Date.now() - new Date(j.first_seen).getTime() < 86400000;
  const applied = j.app_status && j.app_status !== "Saved";
  // Opening the job page never changes your status; only "Mark applied" does.
  const open = j.url ? `<a class="btn" href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener">Open job ↗</a>` : "";
  let actions;
  if (applied) actions = open + `<span class="done">${j.app_status === "Applied" ? `Applied ${fmtDate(j.applied_on)}` : esc(j.app_status)}</span>`;
  else {
    actions = open + (j.app_status === "Saved" ? `<span class="muted small">Saved</span>` :
      `<button type="button" class="btn" data-save="${j.id}">Save</button>`);
    actions += `<button type="button" class="btn primary" data-apply="${j.id}">Mark applied</button>`;
  }
  return `<li class="job">
    <div class="mono" aria-hidden="true">${esc(j.company[0])}</div>
    <div class="job-main">
      <div class="job-tags"><span class="job-title">${esc(j.title)}</span>${isNew ? '<span class="badge new">New</span>' : ""}</div>
      <div class="job-meta"><span class="co">${esc(j.company)}</span><span>${esc(j.location || j.country || "")}</span>
        <span>${esc(ago(j.posted_at || j.first_seen))}</span><span>via ${esc(j.source)}</span></div>
      ${roleBadges(j)}
      ${skillChips(j.skills, terms)}
      ${foundBy(j) ? `<div class="why-found">${esc(foundBy(j))}</div>` : ""}
      <div class="job-tags">${visaBadge(j.visa, j.country, j.visa_reason)}
        <button type="button" class="pill-btn" data-recs="${esc(j.company)}">${j.recruiters ? `${j.recruiters} recruiter${j.recruiters > 1 ? "s" : ""} found` : "Find recruiters"}</button></div>
    </div>
    <div class="job-actions">${actions}</div>
  </li>`;
}

async function jobsClick(e) {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.apply) {
    await api(`/api/jobs/${b.dataset.apply}/track`, { method: "POST", body: { status: "Applied" } });
    toast("Marked as applied and added to My applications", true);
    const box = b.closest(".job-actions");
    box.querySelectorAll("[data-save], .muted.small").forEach((x) => x.remove());   // Save button / "Saved" label
    b.replaceWith(Object.assign(document.createElement("span"), { className: "done",
      textContent: `Applied ${fmtDate(new Date().toISOString().slice(0, 10))}` }));
    refreshAppCount();
  } else if (b.dataset.save) {
    await api(`/api/jobs/${b.dataset.save}/track`, { method: "POST", body: { status: "Saved" } });
    toast("Saved to My applications", true);
    b.replaceWith(Object.assign(document.createElement("span"), { className: "muted small", textContent: "Saved" }));
    refreshAppCount();
  } else if (b.dataset.recs) openRecs(b.dataset.recs);
}
$("#jobs").addEventListener("click", jobsClick);

let qTimer;
$("#q").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => loadJobs(), 400); });
$("#modes").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  state.mode = b.dataset.mode;
  document.querySelectorAll("#modes button").forEach((x) => x.setAttribute("aria-checked", x === b));
  loadJobs();
});

// ---------- compare search methods (the article's benchmark) ----------
$("#compareBtn").onclick = async () => {
  const q = $("#q").value.trim(); if (!q) return;
  $("#compareQuery").textContent = `Top results for “${q}” from each method, across all open roles`;
  $("#compareGrid").innerHTML = '<p class="muted">Searching…</p>';
  $("#compareDialog").showModal();
  const r = await api(`/api/benchmark?${new URLSearchParams({ q, limit: 10 })}`);
  const col = (mode, title, note, detail) => `<div class="compare-col"><h3>${title}</h3><p class="small muted">${note}</p>
    ${r[mode].length ? `<ol>${r[mode].map((x) => `<li>${esc(x.title)}<span>${esc(x.company)} · ${detail(x)}</span></li>`).join("")}</ol>` : '<p class="muted small">No results</p>'}</div>`;
  $("#compareGrid").innerHTML =
    col("keyword", "Keyword", "Full-text search: exact words", (x) => `rank score ${x.score.toFixed(3)}`) +
    col("semantic", "Meaning", "pgvector cosine distance", (x) => `distance ${x.distance.toFixed(3)}`) +
    col("hybrid", "Smart", "Both lists merged with RRF", (x) => [x.keyword_rank && `keyword #${x.keyword_rank}`, x.semantic_rank && `meaning #${x.semantic_rank}`].filter(Boolean).join(" + "));
};
$("#compareClose").onclick = () => $("#compareDialog").close();

// ---------- resume match ----------
$("#matchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#matchBtn");
  btn.disabled = true;
  btn.textContent = state.meta && state.meta.claude ? "Matching… Claude takes up to a minute" : "Matching…";
  $("#matchNote").hidden = true; $("#matches").innerHTML = ""; $("#matchCount").textContent = "";
  try {
    const r = await api("/api/match", { method: "POST", body: {
      resume: $("#resume").value, country: $("#matchCountry").value || null,
      days: $("#matchDays").value ? Number($("#matchDays").value) : null, visa_only: $("#matchVisa").checked } });
    $("#matchNote").hidden = !r.note; $("#matchNote").textContent = r.note || "";
    $("#matchCount").textContent = r.results.length
      ? `${r.results.length} closest roles, ${r.ranked_by === "claude" ? "scored by Claude" : "by similarity"}` : "";
    $("#matches").innerHTML = r.results.length ? r.results.map(matchCard).join("") :
      '<li class="list-empty">No roles found. Try a wider date range or another country, or wait for the first refresh to finish.</li>';
  } catch (err) { $("#matchNote").hidden = false; $("#matchNote").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Find my matches";
});

function matchCard(j) {
  const score = j.fit != null ? j.fit : Math.round((1 - j.distance) * 100);
  const cls = score >= 75 ? "high" : score >= 55 ? "mid" : "";
  const fitText = j.why ? `<div class="fit-text">${esc(j.why)}${j.gaps ? ` <span class="gap">Gap: ${esc(j.gaps)}</span>` : ""}</div>` : "";
  return jobCard(j).replace(/<div class="mono"[^>]*>.*?<\/div>/,
    `<div class="fit ${cls}" title="${j.fit != null ? "Claude's fit score" : "Similarity to your resume"}">${score}</div>`)
    .replace('<div class="job-tags">', `${fitText}<div class="job-tags">`);
}
$("#matches").addEventListener("click", (e) => jobsClick(e));
["#country", "#days", "#visaOnly"].forEach((s) => $(s).addEventListener("change", () => loadJobs()));
$("#level").addEventListener("change", () => { localStorage.setItem("level", $("#level").value); loadJobs(); });

// ---------- applications ----------
async function refreshAppCount() {
  const apps = await api("/api/applications");
  $("#appCount").textContent = `(${apps.length})`;
  return apps;
}

async function loadApps() {
  const all = await refreshAppCount();
  const count = (s) => all.filter((a) => a.status === s).length;
  $("#stats").innerHTML = [
    ["Tracked", all.length], ["Applied", all.filter((a) => a.status !== "Saved").length],
    ["Interviewing", count("Interviewing")], ["Offers", count("Offer")],
    ["Visa-sponsoring roles", all.filter((a) => a.visa === "likely").length],
  ].map(([l, v]) => `<div class="stat"><span>${l}</span><strong>${v}</strong></div>`).join("");
  $("#statusChips").innerHTML = [["", `All (${all.length})`], ...STATUSES.map((s) => [s, `${s} (${count(s)})`])]
    .map(([v, l]) => `<button type="button" data-f="${v}" aria-pressed="${state.appFilter === v}">${l}</button>`).join("");
  const rows = state.appFilter ? all.filter((a) => a.status === state.appFilter) : all;
  $("#appsEmpty").hidden = rows.length > 0;
  $("#appRows").innerHTML = rows.map((a) => `<tr>
    <td class="co">${esc(a.company)}</td>
    <td>${esc(a.title)}</td>
    <td class="nowrap">${esc(a.country || "—")}</td>
    <td class="nowrap"><span class="badge v-${esc(a.visa || "unclear")}">${VISA_TEXT[a.visa] || "Unclear"}</span></td>
    <td><label class="sr" for="st-${a.id}">Status for ${esc(a.company)}</label>
      <select id="st-${a.id}" data-app="${a.id}">${STATUSES.map((s) => `<option ${s === a.status ? "selected" : ""}>${s}</option>`).join("")}</select></td>
    <td class="nowrap muted">${fmtDate(a.applied_on)}</td>
    <td><button type="button" class="btn small" data-recs="${esc(a.company)}">${a.recruiters ? `${a.recruiters} found` : "Find"}</button></td>
    <td class="nowrap">${a.url ? `<a href="${esc(safeUrl(a.url))}" target="_blank" rel="noopener">Open ↗</a>` : "—"}</td>
    <td><button type="button" class="link-btn" data-del="${a.id}" aria-label="Remove ${esc(a.company)} ${esc(a.title)}">✕</button></td>
  </tr>`).join("");
}

$("#statusChips").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  state.appFilter = b.dataset.f; loadApps();
});
$("#appRows").addEventListener("change", async (e) => {
  if (!e.target.dataset.app) return;
  await api(`/api/applications/${e.target.dataset.app}`, { method: "PATCH", body: { status: e.target.value } });
  loadApps();
});
$("#appRows").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.recs) return openRecs(b.dataset.recs);
  if (b.dataset.del && confirm("Remove this application from your tracker?")) {
    await api(`/api/applications/${b.dataset.del}`, { method: "DELETE" }); loadApps();
  }
});

$("#addAppBtn").onclick = () => { $("#addForm").reset(); $("#addDialog").showModal(); };
$("#addCancel").onclick = () => $("#addDialog").close();
$("#addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  Object.keys(body).forEach((k) => body[k] === "" && delete body[k]);
  try {
    await api("/api/applications", { method: "POST", body });
    $("#addDialog").close(); toast("Application added"); loadApps();
  } catch (err) { alert(err.message); }
});

// ---------- recruiters ----------
async function loadCompanies() {
  const cos = await api("/api/companies");
  $("#recCompany").innerHTML = '<option value="">All companies</option>' + cos.map((c) => `<option>${esc(c.name)}</option>`).join("");
}
function openRecs(company) { $("#recCompany").value = company; showTab("recs"); }

async function loadRecs() {
  const company = $("#recCompany").value, status = $("#recStatus").value;
  $("#findBtn").disabled = !company || !(state.meta && state.meta.recruiter_search);
  $("#findBtn").textContent = company ? `Find recruiters at ${company}` : "Pick a company to search";
  const p = new URLSearchParams(); if (company) p.set("company", company); if (status) p.set("status", status);
  const [recs, apps] = await Promise.all([api(`/api/recruiters?${p}`), api("/api/applications")]);
  $("#recCount").textContent = `${recs.length} contact${recs.length === 1 ? "" : "s"}`;
  $("#recs").innerHTML = recs.length ? recs.map((r) => recCard(r, apps)).join("") :
    `<div class="list-empty">No recruiters saved${company ? ` for ${esc(company)}` : ""} yet. ${company ? "Press “Find recruiters” to search." : "Pick a company, then search."}</div>`;
}

function recCard(r, apps) {
  const first = (r.name || "").split(" ")[0] || "there";
  const app = apps.find((a) => a.company === r.company);
  const subject = app ? `${app.title} application` : `Roles at ${r.company}`;
  const body = app
    ? `Hi ${first},\n\nI recently applied for the ${app.title} role at ${r.company} and wanted to introduce myself.\n\n[A line or two on why you fit]\n\nWould you be open to a short call?\n\nThanks,\n[Your name]`
    : `Hi ${first},\n\nI'm interested in opportunities at ${r.company} and wanted to introduce myself.\n\n[A line or two on your background]\n\nThanks,\n[Your name]`;
  const label = r.name || r.email || "this recruiter";
  const initials = label.split(/[ .@]/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
  let emailRow, mainAction;
  if (r.email) {
    const mailto = `mailto:${encodeURIComponent(r.email)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
    emailRow = `<span>${esc(r.email)}</span>
      ${r.verified ? '<span class="badge v-likely">Verified</span>' : '<span class="badge v-unclear">Not verified</span>'}`;
    mainAction = `<a class="btn primary small" href="${mailto}">Draft email</a>`;
  } else if (r.apollo_id && r.has_email !== false) {
    emailRow = '<span class="muted">Email hidden</span>';
    mainAction = `<button type="button" class="btn primary small" data-reveal="${r.id}" title="Uses 1 Apollo credit, only if Apollo has an email">Reveal email (1 credit)</button>`;
  } else {
    emailRow = '<span class="muted">Apollo has no email for this person</span>';
    mainAction = "";
  }
  return `<article class="rec-card">
    <div class="rec-top"><div class="avatar" aria-hidden="true">${esc(initials)}</div>
      <div><div class="strong">${esc(r.name || "Name not listed")}</div><div class="small muted">${esc(r.title || "Recruiting")} · ${esc(r.company)}</div></div></div>
    <div class="rec-email">${emailRow}</div>
    <p class="small muted">Source: ${esc(r.source)}${r.confidence ? ` · ${r.confidence}% confidence` : ""}</p>
    <div class="rec-actions">
      ${mainAction}
      ${r.linkedin ? `<a class="btn small" href="${esc(safeUrl(r.linkedin.startsWith("http") ? r.linkedin : "https://" + r.linkedin))}" target="_blank" rel="noopener">Profile ↗</a>` : ""}
      <label class="sr" for="rs-${r.id}">Outreach status for ${esc(label)}</label>
      <select id="rs-${r.id}" data-rec="${r.id}">${["Not contacted", "Emailed", "Replied"].map((s) => `<option ${s === r.status ? "selected" : ""}>${s}</option>`).join("")}</select>
    </div></article>`;
}

$("#recCompany").addEventListener("change", loadRecs);
$("#recStatus").addEventListener("change", loadRecs);
$("#recs").addEventListener("change", async (e) => {
  if (!e.target.dataset.rec) return;
  await api(`/api/recruiters/${e.target.dataset.rec}`, { method: "PATCH", body: { status: e.target.value } });
});
$("#findBtn").onclick = async () => {
  const company = $("#recCompany").value, btn = $("#findBtn");
  btn.disabled = true; btn.textContent = "Searching…";
  try {
    const location = $("#recLocation").value.trim() || null;
    const r = await api("/api/recruiters/find", { method: "POST", body: { company, location } });
    toast(r.added ? `Found ${r.added} new recruiter${r.added > 1 ? "s" : ""} at ${company}` +
      (r.provider === "apollo" ? ". Reveal the emails you want (1 Apollo credit each)." : "")
      : `No new recruiters found at ${company}`);
  } catch (err) { toast(err.message); }
  loadRecs();
};
$("#recs").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-reveal]");
  if (!btn) return;
  btn.disabled = true; btn.textContent = "Revealing…";
  try {
    const r = await api(`/api/recruiters/${btn.dataset.reveal}/reveal`, { method: "POST" });
    toast(r.merged_into ? `${r.email} was already saved from Hunter.io` : `Email found: ${r.email}`);
  } catch (err) { toast(err.message); }
  loadRecs();
});

// ---------- companies / discovery ----------
const CO_STATUS = { watching: "Watching", suggested: "Suggested", ignored: "Ignored" };
state.coFilter = "";
let discTimer;

async function loadCompaniesView() {
  let d;
  try { d = await api("/api/discovery"); } catch (err) { $("#discNotice").hidden = false; $("#discNotice").textContent = err.message; return; }
  const none = !d.serpapi.enabled && !d.claude;
  $("#discNotice").hidden = !none;
  $("#discNotice").innerHTML = none ? "Add <code>SERPAPI_API_KEY</code> (free at serpapi.com) or <code>ANTHROPIC_API_KEY</code> to your <code>.env</code> file and restart to discover companies." : "";
  $("#discBtn").disabled = none || d.status.running;
  $("#discSources").textContent = [
    d.serpapi.enabled ? `Google search via SerpApi: ${d.serpapi.used} of ${d.serpapi.limit} searches used this month (4 per search)` : "Google search off (add SERPAPI_API_KEY)",
    d.claude ? "Claude suggestions on" : "Claude suggestions off (add ANTHROPIC_API_KEY)",
    `watching ${d.watching} of up to ${d.max_watched} found companies`,
  ].join(" · ");
  const st = d.status;
  $("#discStatus").hidden = !(st.running || st.error || st.last);
  $("#discStatus").textContent = st.running ? `Searching… ${st.stage}` : st.error ? `Search failed: ${st.error}` :
    st.last ? `“${st.last.query}”: checked ${st.last.new} new job boards, ${st.last.verified} real. Added ${st.last.added} to your watch list, ${st.last.suggested} kept as suggestions.${st.last.notes.length ? " " + st.last.notes.join(" ") : ""}` : "";
  $("#discQueries").innerHTML = d.queries.length ? `<span class="small muted">Weekly searches:</span>` + d.queries.map((q) =>
    `<span class="query-chip">${esc(q.role)}${q.location ? ` · ${esc(q.location)}` : ""}<button type="button" data-delq="${q.id}" aria-label="Stop weekly search for ${esc(q.role)}">✕</button></span>`).join("") : "";
  const count = (s) => d.companies.filter((c) => c.status === s).length;
  $("#coChips").innerHTML = [["", `All (${d.companies.length})`], ...Object.entries(CO_STATUS).map(([k, l]) => [k, `${l} (${count(k)})`])]
    .map(([v, l]) => `<button type="button" data-f="${v}" aria-pressed="${state.coFilter === v}">${l}</button>`).join("");
  const rows = state.coFilter ? d.companies.filter((c) => c.status === state.coFilter) : d.companies;
  $("#coEmpty").hidden = rows.length > 0;
  $("#coRows").innerHTML = rows.map((c) => `<tr>
    <td class="co">${esc(c.name)}</td>
    <td>${c.matching_jobs ?? "—"}</td>
    <td class="muted">${c.total_jobs ?? "—"}</td>
    <td class="nowrap"><a href="${esc(safeUrl(c.board_url))}" target="_blank" rel="noopener">${esc(c.ats)}/${esc(c.token)} ↗</a></td>
    <td><span class="src">${c.source === "claude" ? "Claude" : "Google"} · ${esc(c.query || "")}</span></td>
    <td><label class="sr" for="co-${c.id}">Status for ${esc(c.name)}</label>
      <select id="co-${c.id}" data-co="${c.id}">${Object.entries(CO_STATUS).map(([k, l]) => `<option value="${k}" ${k === c.status ? "selected" : ""}>${l}</option>`).join("")}</select></td>
  </tr>`).join("");
  $("#yamlCos").textContent = d.yaml_companies.length ? `Also watching from companies.yaml: ${d.yaml_companies.join(", ")}` : "";
  clearTimeout(discTimer);
  if (st.running && state.tab === "cos") discTimer = setTimeout(loadCompaniesView, 2500);
  if (state.discWasRunning && !st.running) { loadCompanies(); loadMeta(); }
  state.discWasRunning = st.running;
}

$("#discForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/discovery/run", { method: "POST", body: { role: $("#discRole").value, location: $("#discLoc").value || null, save: $("#discSave").checked } });
    toast("Searching for companies. This takes up to a minute.");
  } catch (err) { toast(err.message); }
  setTimeout(loadCompaniesView, 500);
});
$("#coChips").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  state.coFilter = b.dataset.f; loadCompaniesView();
});
$("#coRows").addEventListener("change", async (e) => {
  if (!e.target.dataset.co) return;
  await api(`/api/discovery/companies/${e.target.dataset.co}`, { method: "PATCH", body: { status: e.target.value } });
  toast(e.target.value === "watching" ? "Added to your watch list. Its roles arrive with the next refresh, starting now." :
        "Removed from your watch list. Its roles are hidden from the feed.");
  loadCompaniesView(); loadCompanies();
});
$("#discQueries").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-delq]"); if (!b) return;
  await api(`/api/discovery/queries/${b.dataset.delq}`, { method: "DELETE" }); loadCompaniesView();
});

// ---------- export ----------
document.querySelectorAll("[data-export]").forEach((b) => (b.onclick = () => {
  const p = new URLSearchParams({ format: b.dataset.format });
  if (b.dataset.export === "jobs") {
    if ($("#country").value) p.set("country", $("#country").value);
    if ($("#visaOnly").checked) p.set("visa_only", "true");
    if ($("#days").value) p.set("days", $("#days").value);
    if ($("#q").value.trim()) { p.set("q", $("#q").value.trim()); p.set("mode", state.mode); }
    if ($("#level").value) p.set("levels", $("#level").value);
    if (state.roles.length < Object.keys(ROLE_NAMES).length) p.set("categories", state.roles.join(","));
  }
  window.location = `/api/export/${b.dataset.export}?${p}`;
}));

// ---------- start ----------
loadMeta(); loadCompanies(); refreshAppCount();

api("/api/me").then((m) => { if (m.username) $("#whoami").textContent = `Signed in as ${m.username}`; }).catch(() => {});

// ---------- close (✕) button on every warning ----------
// Warnings are re-filled on each status check, so a closed one is remembered by its text:
// it stays hidden until it says something different.
const DISMISSED_KEY = "dismissedNotices";
const dismissed = JSON.parse(localStorage.getItem(DISMISSED_KEY) || "{}");
function noticeText(el) {
  return [...el.childNodes].filter((n) => !(n.classList && n.classList.contains("notice-close")))
    .map((n) => n.textContent).join("").trim();
}
function tendNotice(el) {
  if (!el.querySelector(":scope > .notice-close")) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "notice-close"; b.textContent = "✕";
    b.setAttribute("aria-label", "Dismiss this message");
    b.onclick = () => {
      dismissed[el.id] = noticeText(el);
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(dismissed));
      el.hidden = true;
    };
    el.append(b);
  }
  if (!el.hidden && el.id in dismissed) {
    if (dismissed[el.id] === noticeText(el)) el.hidden = true;
    else { delete dismissed[el.id]; localStorage.setItem(DISMISSED_KEY, JSON.stringify(dismissed)); }
  }
}
document.querySelectorAll(".notice[id], .new-banner[id]").forEach((el) => {
  tendNotice(el);
  new MutationObserver(() => tendNotice(el)).observe(el, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["hidden"] });
});
