"use strict";

// --------------------------------------------------------------- utilitaires
const $ = (sel) => document.querySelector(sel);
const esc = (v) =>
  v === null || v === undefined
    ? ""
    : String(v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmtMs = (v) => (v === null || v === undefined ? "–" : v < 10 ? v.toFixed(1) : Math.round(v).toString());
const fmtBytes = (n) => {
  if (n === null || n === undefined) return "–";
  if (n < 1024) return `${n} o`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} Ko`;
  return `${(n / 1048576).toFixed(1)} Mo`;
};
const codeClass = (t) => {
  if (t.state === "running") return "crun";
  if (t.status_code === null || t.status_code === undefined) return "cerr";
  return "c" + String(t.status_code)[0];
};
const STATE_LABELS = {
  pending: "En attente", running: "En cours", stopping: "Arrêt…", stopped: "Arrêté",
  finished: "Terminé", failed: "Échec interne",
};
const ACTIVE = new Set(["pending", "running", "stopping"]);
const MAX_ROWS = 1500;

async function api(path, options = {}) {
  const opts = { headers: { "Content-Type": "application/json" }, ...options };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    let msg = res.statusText;
    if (data && data.detail) {
      msg = Array.isArray(data.detail)
        ? data.detail.map((d) => `${(d.loc || []).slice(1).join(".")} : ${d.msg}`).join("\n")
        : data.detail;
    }
    throw new Error(msg);
  }
  return data;
}

// ------------------------------------------------------------------- état
const S = {
  info: null,
  proxies: [],
  selectedProxies: new Set(),
  test: null, // {id, state, routes, config}
  cursor: 0,
  tasks: new Map(),
  summary: null,
  pollTimer: null,
  renderQueued: false,
  selectedTask: null,
  detailTab: "summary",
  detailData: null,
};

// ----------------------------------------------------------------- proxys
async function loadProxies() {
  S.proxies = await api("/api/proxies");
  const ids = new Set(S.proxies.map((p) => p.id));
  for (const id of [...S.selectedProxies]) if (!ids.has(id)) S.selectedProxies.delete(id);
  renderProxies();
}

function renderProxies() {
  const ul = $("#proxy-list");
  if (!S.proxies.length) {
    ul.innerHTML = '<li class="muted small">Aucun proxy. Ajoutez-en un ou importez une liste.</li>';
  } else {
    ul.innerHTML = S.proxies
      .map(
        (p) => `<li>
          <input type="checkbox" data-id="${esc(p.id)}" ${S.selectedProxies.has(p.id) ? "checked" : ""}>
          <span class="name mono" title="${esc(p.display)}">${esc(p.display)}</span>
          <button type="button" data-del="${esc(p.id)}" title="Supprimer">✕</button>
        </li>`
      )
      .join("");
  }
  updateTotalHint();
}

$("#proxy-list").addEventListener("change", (e) => {
  const id = e.target.dataset.id;
  if (!id) return;
  e.target.checked ? S.selectedProxies.add(id) : S.selectedProxies.delete(id);
  updateTotalHint();
});
$("#proxy-list").addEventListener("click", async (e) => {
  const id = e.target.dataset.del;
  if (!id) return;
  await api(`/api/proxies/${encodeURIComponent(id)}`, { method: "DELETE" });
  S.selectedProxies.delete(id);
  await loadProxies();
});
$("#proxy-all").addEventListener("click", (e) => {
  e.preventDefault();
  S.proxies.forEach((p) => S.selectedProxies.add(p.id));
  renderProxies();
});
$("#proxy-none").addEventListener("click", (e) => {
  e.preventDefault();
  S.selectedProxies.clear();
  renderProxies();
});
$("#proxy-clear").addEventListener("click", async (e) => {
  e.preventDefault();
  if (!confirm("Supprimer tous les proxys enregistrés ?")) return;
  await api("/api/proxies", { method: "DELETE" });
  S.selectedProxies.clear();
  await loadProxies();
});

const DEFAULT_PORTS = { http: 8080, https: 443, socks5: 1080, socks5h: 1080 };
$("#px-scheme").addEventListener("change", () => {
  $("#px-port").placeholder = DEFAULT_PORTS[$("#px-scheme").value];
});
$("#px-port").placeholder = DEFAULT_PORTS.http;
$("#px-add").addEventListener("click", async () => {
  const scheme = $("#px-scheme").value;
  const body = {
    scheme,
    host: $("#px-host").value.trim(),
    port: Number($("#px-port").value || DEFAULT_PORTS[scheme]),
    username: $("#px-user").value || null,
    password: $("#px-pass").value || null,
    label: $("#px-label").value.trim() || null,
  };
  try {
    if (!body.host) throw new Error("Indiquez l'hôte du proxy");
    const p = await api("/api/proxies", { method: "POST", body });
    S.selectedProxies.add(p.id);
    $("#px-pass").value = "";
    $("#px-host").value = "";
    $("#px-label").value = "";
    await loadProxies();
    showError(null);
  } catch (err) {
    showError(err.message);
  }
});

async function importProxies(text) {
  const res = await api("/api/proxies/import", {
    method: "POST",
    body: { text, default_scheme: $("#import-scheme").value },
  });
  [...res.added, ...res.updated].forEach((p) => S.selectedProxies.add(p.id));
  let html = `${res.added.length} ajouté(s)` + (res.updated.length ? `, ${res.updated.length} déjà présent(s)` : "");
  if (res.errors.length) {
    html += `, ${res.errors.length} erreur(s) :<br>` +
      res.errors.slice(0, 10).map((e) => `ligne ${e.line} : ${esc(e.error)}`).join("<br>");
  }
  $("#import-result").innerHTML = html;
  await loadProxies();
}
$("#import-btn").addEventListener("click", async () => {
  const box = $("#import-text");
  if (!box.value.trim()) return;
  try {
    await importProxies(box.value);
    box.value = "";
  } catch (err) {
    showError(err.message);
  }
});
$("#import-show").addEventListener("change", (e) => $("#import-text").classList.toggle("masked", !e.target.checked));
$("#import-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    await importProxies(await file.text());
  } catch (err) {
    showError(err.message);
  }
  e.target.value = "";
});

// ------------------------------------------------------------- formulaire
function connectionMode() {
  return document.querySelector('input[name="connection"]:checked').value;
}
document.querySelectorAll('input[name="connection"]').forEach((r) =>
  r.addEventListener("change", () => {
    $("#proxy-section").hidden = connectionMode() !== "proxies";
    updateTotalHint();
  })
);
["#proxy-mode", "#include-direct", "#total", "#url2"].forEach((s) => $(s).addEventListener("input", updateTotalHint));

function routeCount() {
  if (connectionMode() === "direct") return 1;
  return S.selectedProxies.size + ($("#include-direct").checked ? 1 : 0);
}
function updateTotalHint() {
  const n = routeCount();
  const total = Number($("#total").value) || 0;
  const compare = $("#proxy-mode").value === "compare" && n > 1;
  const tasks = compare ? total * n : total;
  const perTask = $("#url2").value.trim() ? 2 : 1;
  let text = compare
    ? `Total : ${total} × ${n} connexions = ${tasks} tâches`
    : n > 1 ? `${total} tâches réparties sur ${n} connexions` : `${tasks} tâche(s)`;
  text += perTask === 2 ? `, soit ${tasks * 2} requêtes HTTP (2 par tâche).` : ", 1 requête HTTP par tâche.";
  $("#total-hint").textContent = text;
}

function parseHeaders(text) {
  const out = [];
  for (const [i, raw] of text.split("\n").entries()) {
    const line = raw.trim();
    if (!line) continue;
    const idx = line.indexOf(":");
    if (idx <= 0) throw new Error(`En-tête ligne ${i + 1} invalide (format « Nom: valeur »)`);
    out.push([line.slice(0, idx).trim(), line.slice(idx + 1).trim()]);
  }
  return out;
}

function showError(msg) {
  const box = $("#form-error");
  box.hidden = !msg;
  box.textContent = msg || "";
}

function readForm() {
  const jsonText = $("#success-json").value.trim();
  if (jsonText) {
    try {
      JSON.parse(jsonText);
    } catch (err) {
      throw new Error(`Valeur JSON attendue invalide : ${err.message}`);
    }
  }
  return {
    url: $("#url").value.trim(),
    url2: $("#url2").value.trim() || null,
    success_status: $("#success-status").value.trim() || "2xx",
    success_json: jsonText || null,
    method: $("#method").value,
    headers: parseHeaders($("#headers").value),
    follow_redirects: $("#follow").checked,
    max_redirects: Number($("#max-redirects").value),
    total_requests: Number($("#total").value),
    concurrency: Number($("#concurrency").value),
    rate_limit: Number($("#rps").value || 0),
    timeout: Number($("#timeout").value),
    verify_tls: $("#verify-tls").checked,
    keep_alive: $("#keep-alive").checked,
    body_preview_bytes: Number($("#preview").value),
    connection: connectionMode(),
    proxy_ids: [...S.selectedProxies],
    proxy_mode: $("#proxy-mode").value,
    include_direct: $("#include-direct").checked,
  };
}

$("#config").addEventListener("submit", async (e) => {
  e.preventDefault();
  showError(null);
  try {
    const body = readForm();
    const run = await api("/api/tests", { method: "POST", body });
    openTest(run);
    loadHistory();
  } catch (err) {
    showError(err.message);
  }
});

$("#stop").addEventListener("click", async () => {
  if (!S.test) return;
  $("#stop").disabled = true;
  try {
    await api(`/api/tests/${S.test.id}/stop`, { method: "POST" });
  } catch (err) {
    showError(err.message);
  }
});

function applyExample() {
  const ex = S.info && S.info.example;
  if (!ex) return;
  $("#url").value = ex.url;
  $("#url2").value = ex.url2 || "";
  $("#success-status").value = ex.success_status || "2xx";
  $("#success-json").value = ex.success_json || "";
  updateTotalHint();
  $("#method").value = ex.method;
  $("#headers").value = ex.headers.map(([k, v]) => `${k}: ${v}`).join("\n");
  $("#follow").checked = ex.follow_redirects;
  $("#total").value = ex.total_requests;
  $("#concurrency").value = ex.concurrency;
  $("#rps").value = ex.rate_limit;
  $("#timeout").value = ex.timeout;
  document.querySelector(`input[name="connection"][value="${ex.connection}"]`).checked = true;
  $("#proxy-section").hidden = ex.connection !== "proxies";
  $("#proxy-mode").value = ex.proxy_mode;
  $("#include-direct").checked = ex.include_direct;
  S.selectedProxies = new Set(ex.proxy_ids.filter((id) => S.proxies.some((p) => p.id === id)));
  renderProxies();
}
$("#example").addEventListener("click", applyExample);

// ---------------------------------------------------------- suivi du test
function openTest(run) {
  clearTimeout(S.pollTimer);
  S.test = run;
  S.cursor = 0;
  S.tasks = new Map();
  S.summary = null;
  closeDetail();
  $("#f-route").innerHTML =
    '<option value="all">Toutes</option>' +
    run.routes.map((r) => `<option value="${esc(r.id)}">${esc(r.label)}</option>`).join("");
  $("#f-status").value = "all";
  $("#test-title").textContent =
    `${run.config.method} ${run.config.url}` + (run.config.url2 ? ` → ${run.config.url2}` : "") +
    ` · critère : ${run.criterion || ""}`;
  $("#test-id").textContent = run.id;
  $("#export-csv").disabled = $("#export-json").disabled = false;
  $("#history").value = run.id;
  poll();
}

async function poll() {
  if (!S.test) return;
  const id = S.test.id;
  try {
    const data = await api(`/api/tests/${id}/results?cursor=${S.cursor}`);
    if (!S.test || S.test.id !== id) return;
    S.cursor = data.cursor;
    for (const t of data.tasks) S.tasks.set(t.id, t);
    S.summary = data.summary;
    S.test.state = data.state;
    queueRender();
    if (S.selectedTask && data.tasks.some((t) => t.id === S.selectedTask)) refreshDetail();
    if (ACTIVE.has(data.state)) {
      S.pollTimer = setTimeout(poll, 400);
    } else {
      loadHistory();
    }
  } catch (err) {
    showError(`Suivi interrompu : ${err.message}`);
    S.pollTimer = setTimeout(poll, 2000);
  }
}

function queueRender() {
  if (S.renderQueued) return;
  S.renderQueued = true;
  requestAnimationFrame(() => {
    S.renderQueued = false;
    renderAll();
  });
}

function renderAll() {
  const running = S.test && ACTIVE.has(S.test.state);
  $("#start").disabled = !!running;
  $("#stop").disabled = !running || S.test.state === "stopping";
  const badge = $("#state-badge");
  const state = S.test ? S.test.state : "idle";
  badge.className = `badge ${state}`;
  badge.textContent = S.test ? STATE_LABELS[state] || state : "Aucun test";
  renderStats();
  renderCompare();
  renderStatusFilter();
  renderTasks();
}

function renderStats() {
  const s = S.summary && S.summary.totals;
  if (!s) {
    $("#stats").innerHTML = "";
    $("#progress-bar").style.width = "0";
    return;
  }
  const pct = s.planned ? Math.min(100, (100 * (s.completed + s.cancelled + s.not_started)) / s.planned) : 0;
  $("#progress-bar").style.width = `${pct}%`;
  const items = [
    [s.true, "true"],
    [s.false, "false"],
    [s.planned, "prévues"],
    [s.completed, "terminées"],
    [s.running, "en cours"],
    [s.pending || s.not_started, s.not_started ? "non lancées" : "en attente"],
    [s.responses, "réponses HTTP"],
    [s.errors, "sans réponse"],
    ...(s.cancelled ? [[s.cancelled, "annulées (arrêt)"]] : []),
    [s.actual_rps, "tâches/s réelles"],
    [`${s.duration_s} s`, "durée"],
  ];
  $("#stats").innerHTML = items
    .map(([v, l]) => `<div class="stat ${l === "true" ? "stat-true" : l === "false" ? "stat-false" : ""}"><b>${esc(v)}</b><span>${l}</span></div>`)
    .join("");
}

function renderCompare() {
  const routes = (S.summary && S.summary.routes) || [];
  const selected = $("#f-route").value;
  $("#compare-body").innerHTML = routes.length
    ? routes
        .map((r) => {
          const codes = Object.entries(r.status_codes)
            .map(([c, n]) => `<span class="chip code c${c[0]}" title="${n} × ${c}">${c}×${n}</span>`)
            .join("");
          let errs = Object.entries(r.error_types)
            .map(([k, v]) => `<span class="chip code cerr" title="${esc(v.label)}">${esc(k)}×${v.count}</span>`)
            .join("");
          if (S.test && S.test.config.url2 && Object.keys(r.failed_steps || {}).length) {
            errs += Object.entries(r.failed_steps)
              .map(([k, n]) => `<span class="chip code crun" title="Échecs réseau à l'étape ${k}">étape ${k}×${n}</span>`)
              .join("");
          }
          const l = r.latency_ms;
          return `<tr data-route="${esc(r.route_id)}" class="${selected === r.route_id ? "selected" : ""}">
            <td class="mono label-cell" title="${esc(r.label)}">${esc(r.label)}</td>
            <td class="num">${r.completed}${r.cancelled ? ` <span class="muted">(+${r.cancelled} ann.)</span>` : ""}</td>
            <td class="num"><b class="ok-text">${r.true}</b></td>
            <td class="num"><b class="bad-text">${r.false}</b></td>
            <td class="num">${r.success_rate === null ? "–" : r.success_rate + " %"}</td>
            <td class="chips">${codes || '<span class="muted">–</span>'}</td>
            <td class="chips">${errs || '<span class="muted">–</span>'}</td>
            <td class="num">${fmtMs(l.min)}</td><td class="num">${fmtMs(l.avg)}</td>
            <td class="num">${fmtMs(l.p50)}</td><td class="num">${fmtMs(l.p95)}</td><td class="num">${fmtMs(l.max)}</td>
          </tr>`;
        })
        .join("")
    : '<tr><td colspan="12" class="muted">—</td></tr>';
}
$("#compare-body").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-route]");
  if (!tr) return;
  const sel = $("#f-route");
  sel.value = sel.value === tr.dataset.route ? "all" : tr.dataset.route;
  queueRender();
});

function renderStatusFilter() {
  const sel = $("#f-status");
  const current = sel.value || "all";
  const codes = new Set();
  const errs = new Map();
  for (const r of (S.summary && S.summary.routes) || []) {
    Object.keys(r.status_codes).forEach((c) => codes.add(c));
    Object.entries(r.error_types).forEach(([k, v]) => errs.set(k, v.label));
  }
  const opts = [
    ["all", "Tous"], ["true", "Résultat true"], ["false", "Résultat false"],
    ...(S.test && S.test.config.url2
      ? [["step1", "Échec réseau à l'étape 1"], ["step2", "Échec réseau à l'étape 2"]]
      : []),
    ["2xx", "2xx succès"], ["3xx", "3xx redirection"], ["4xx", "4xx erreur client"],
    ["5xx", "5xx erreur serveur"], ["response", "Avec réponse HTTP"], ["error", "Sans réponse (erreur)"],
    ["running", "En cours"],
    ...[...codes].sort().map((c) => [c, `Code ${c}`]),
    ...[...errs].map(([k, l]) => [`err:${k}`, l]),
  ];
  const sig = opts.map((o) => o[0]).join("|");
  if (sel.dataset.sig !== sig) {
    sel.innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
    sel.dataset.sig = sig;
    sel.value = opts.some((o) => o[0] === current) ? current : "all";
  }
}

function statusMatches(t, f) {
  if (!f || f === "all") return true;
  const code = t.status_code;
  if (f === "error") return t.state === "error";
  if (f === "running") return t.state === "running";
  if (f === "response") return code !== null && code !== undefined;
  if (/^\dxx$/.test(f)) return code !== null && code !== undefined && String(code)[0] === f[0];
  if (/^\d+$/.test(f)) return code === Number(f);
  if (f.startsWith("err:")) return t.error_type === f.slice(4);
  if (f === "true" || f === "false") return t.success === (f === "true");
  if (f === "step1" || f === "step2") return t.failed_step === Number(f.slice(-1));
  return true;
}

function renderTasks() {
  const route = $("#f-route").value;
  const status = $("#f-status").value;
  const all = [...S.tasks.values()];
  const filtered = all.filter((t) => (route === "all" || t.route_id === route) && statusMatches(t, status));
  filtered.sort((a, b) => b.id - a.id);
  const shown = filtered.slice(0, MAX_ROWS);
  $("#table-info").textContent = S.test
    ? `${filtered.length} tâche(s) affichée(s) sur ${all.length}` +
      (filtered.length > MAX_ROWS ? ` — seules les ${MAX_ROWS} plus récentes sont listées (l'export contient tout)` : "") +
      " · plus récentes en haut · cliquez une ligne pour le détail"
    : "";
  $("#tasks-body").innerHTML = shown
    .map((t) => {
      const twoSteps = S.test && S.test.config.url2;
      const fmtCode = (c, failed) => (c ?? (failed ? "ERR" : "–"));
      let code;
      if (t.state === "running") code = "…";
      else if (t.state === "cancelled") code = "annulée";
      else if (twoSteps) {
        code = `${fmtCode(t.step1_status_code, t.failed_step === 1)} → ` +
          (t.failed_step === 1 ? "—" : fmtCode(t.status_code, t.failed_step === 2));
      } else code = fmtCode(t.status_code, true);
      const result =
        t.success === true ? '<span class="code c2">true</span>'
        : t.success === false ? '<span class="code cerr">false</span>'
        : '<span class="code crun">…</span>';
      let tail;
      if (t.state === "running") tail = '<span class="muted">en cours…</span>';
      else if (t.state === "error" || t.state === "cancelled") tail = `<span class="danger">${esc(t.error_label || t.error_type)}</span>`;
      else if (t.success === false) tail = `<span class="warn-text">${esc(t.success_reason)}</span> <span class="muted">· ${esc(t.final_url)}</span>`;
      else tail = `${esc(t.final_url)}${t.redirect_count ? ` <span class="muted">(${t.redirect_count} redir.)</span>` : ""}`;
      return `<tr data-id="${t.id}" class="${S.selectedTask === t.id ? "selected" : ""}">
        <td class="num">${t.id}</td>
        <td class="mono" title="${esc(t.proxy)}">${esc(t.proxy)}</td>
        <td>${result}</td>
        <td><span class="code ${codeClass(t)}">${esc(code)}</span></td>
        <td class="num">${t.state === "running" ? "…" : fmtMs(t.elapsed_ms)}</td>
        <td class="num">${fmtBytes(t.body_bytes)}</td>
        <td class="url" title="${esc(t.success_reason || "")}">${tail}</td>
      </tr>`;
    })
    .join("");
}
$("#f-route").addEventListener("change", queueRender);
$("#f-status").addEventListener("change", queueRender);
$("#tasks-body").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (tr) openDetail(Number(tr.dataset.id));
});

function exportUrl(format) {
  const q = new URLSearchParams({ format, route: $("#f-route").value, status: $("#f-status").value });
  return `/api/tests/${encodeURIComponent(S.test.id)}/export?${q}`;
}
$("#export-csv").addEventListener("click", () => S.test && (window.location.href = exportUrl("csv")));
$("#export-json").addEventListener("click", () => S.test && (window.location.href = exportUrl("json")));

// ----------------------------------------------------------------- détail
async function openDetail(id) {
  S.selectedTask = id;
  $("#detail").hidden = false;
  queueRender();
  await refreshDetail();
}
async function refreshDetail() {
  if (!S.test || !S.selectedTask) return;
  try {
    S.detailData = await api(`/api/tests/${S.test.id}/tasks/${S.selectedTask}`);
  } catch (err) {
    S.detailData = { error_label: err.message };
  }
  renderDetail();
}
function closeDetail() {
  S.selectedTask = null;
  S.detailData = null;
  $("#detail").hidden = true;
  queueRender();
}
$("#detail-close").addEventListener("click", closeDetail);
$("#detail-refresh").addEventListener("click", refreshDetail);
document.addEventListener("keydown", (e) => e.key === "Escape" && closeDetail());
document.querySelectorAll(".tabs button").forEach((b) =>
  b.addEventListener("click", () => {
    S.detailTab = b.dataset.tab;
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
    renderDetail();
  })
);

function headerTable(list) {
  if (!list || !list.length) return '<p class="muted">Aucun.</p>';
  return `<table class="hdr">${list.map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("")}</table>`;
}

function cookieList(names) {
  return names && names.length
    ? names.map((n) => `<code>${esc(n)}</code>`).join(" ")
    : '<span class="muted">aucun</span>';
}

function stepTitle(st, count) {
  if (count < 2) return "";
  const role = st.step === 1 ? "initialisation de la session" : "requête vérifiée";
  return `<h3 class="step-title">Étape ${st.step} — ${role}<br><span class="mono small muted">${esc(st.url)}</span></h3>`;
}

function renderDetail() {
  const t = S.detailData;
  if (!t) return;
  const steps = t.steps && t.steps.length ? t.steps : [t];
  const n = steps.length;
  const verdict = t.success === true ? "true" : t.success === false ? "false" : t.state === "running" ? "en cours" : "—";
  $("#detail-title").textContent = `Tâche #${t.id ?? ""} — ${verdict}`;
  const body = $("#detail-body");
  const tab = S.detailTab;
  if (tab === "summary") {
    let html = "";
    if (t.success !== null && t.success !== undefined) {
      html += `<div class="verdict ${t.success ? "verdict-true" : "verdict-false"}">
        <b>${t.success ? "true" : "false"}</b> — ${esc(t.success_reason)}
        ${t.failed_step ? `<br><span class="small">Étape en échec : <b>${t.failed_step}</b> (${esc(t.error_type)})</span>` : ""}
      </div>`;
    }
    if (t.note) html += `<div class="note">${esc(t.note)}</div>`;
    if (t.error_detail) {
      html += `<div class="error-box"><b>${esc(t.error_label)}</b><br><span class="mono small">${esc(t.error_detail)}</span></div><br>`;
    }
    const rows = [
      ["Connexion", t.proxy],
      ["Critère", S.test && S.test.criterion],
      ["Durée totale", t.elapsed_ms !== null && t.elapsed_ms !== undefined ? `${fmtMs(t.elapsed_ms)} ms` : "—"],
      ["Démarrée à", t.started_at ? new Date(t.started_at * 1000).toLocaleTimeString("fr-FR", { hour12: false }) + "." + String(Math.floor((t.started_at % 1) * 1000)).padStart(3, "0") : "—"],
    ];
    html += `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? "—")}</dd>`).join("")}</dl>`;
    html += `<h2>${n > 1 ? "Étapes" : "Requête"}</h2><div class="table-wrap"><table class="steps">
      <thead><tr><th>#</th><th>Requête</th><th>Code</th><th class="num">Temps</th><th>Cookies envoyés</th><th>Cookies reçus</th></tr></thead><tbody>`;
    for (const st of steps) {
      const code = st.status_code !== null && st.status_code !== undefined
        ? `<span class="code c${String(st.status_code)[0]}">${st.status_code}</span> ${esc(st.reason || "")}`
        : st.error_type ? `<span class="code cerr">ERR</span> <span class="danger">${esc(st.error_label)}</span>` : "…";
      const sent = [...new Set([...(st.cookies_sent || []), ...(st.cookies_sent_final || [])])];
      html += `<tr><td>${st.step ?? 1}</td>
        <td class="mono wrap">${esc(t.method)} ${esc(st.url)}${st.final_url && st.final_url !== st.url ? `<br><span class="muted">→ ${esc(st.final_url)}</span>` : ""}</td>
        <td>${code}</td><td class="num">${fmtMs(st.elapsed_ms)} ms</td>
        <td>${cookieList(sent)}</td><td>${cookieList(st.cookies_set)}</td></tr>`;
    }
    if (n === 1 && S.test && S.test.config.url2 && t.failed_step === 1) {
      html += `<tr><td>2</td><td class="mono wrap">${esc(S.test.config.url2)}</td><td colspan="4" class="muted">non exécutée (étape 1 en échec)</td></tr>`;
    }
    html += "</tbody></table></div>";
    const jar = t.cookies || [];
    html += `<h2>Cookies de la session</h2>`;
    html += jar.length
      ? `<div class="table-wrap"><table class="steps"><thead><tr><th>Nom</th><th>Domaine</th><th>Chemin</th><th>Secure</th><th>HttpOnly</th><th>Valeur</th></tr></thead><tbody>${jar
          .map((c) => `<tr><td class="mono">${esc(c.name)}</td><td class="mono">${esc(c.domain)}</td><td class="mono">${esc(c.path)}</td>
            <td>${c.secure ? "oui" : "non"}</td><td>${c.http_only ? "oui" : "non"}</td><td class="muted">masquée</td></tr>`)
          .join("")}</tbody></table></div>
        <p class="muted small">Le client envoie un cookie seulement si le domaine, le chemin et l'attribut Secure
          (HTTPS uniquement) correspondent à la requête.</p>`
      : '<p class="muted">Aucun cookie reçu.</p>';
    body.innerHTML = html;
  } else if (tab === "headers") {
    body.innerHTML = steps
      .map((st) => {
        let html = stepTitle(st, n);
        html += `<h2>En-têtes de réponse</h2>${headerTable(st.response_headers)}<br>`;
        html += `<h2>En-têtes envoyés (1re requête)</h2>${headerTable(st.request_headers)}`;
        if (st.final_request_headers) html += `<br><h2>En-têtes envoyés (dernière requête)</h2>${headerTable(st.final_request_headers)}`;
        return html;
      })
      .join("<hr>") + '<p class="muted small">Valeurs des cookies masquées (••••).</p>';
  } else if (tab === "redirects") {
    body.innerHTML = steps
      .map((st) => {
        const chain = st.redirects || [];
        let html = stepTitle(st, n);
        if (!chain.length) {
          return html + '<p class="muted">Aucune redirection.</p>' +
            (st.final_url ? `<p>URL finale : <span class="mono">${esc(st.final_url)}</span></p>` : "");
        }
        html += `<ol class="chain">${chain
          .map(
            (h) => `<li><span class="code c${String(h.status_code)[0]}">${h.status_code}</span>
              <span class="mono">${esc(h.url)}</span><br>
              <span class="muted small">→ Location : </span><span class="mono">${esc(h.location)}</span>
              ${h.followed ? "" : ' <b class="danger small">(non suivie)</b>'}
              <br><span class="muted small">cookies envoyés : </span>${cookieList(h.cookies_sent)}
              <span class="muted small"> · reçus : </span>${cookieList(h.cookies_set)}</li>`
          )
          .join("")}${
          st.final_url && chain.some((h) => h.followed)
            ? `<li><span class="code ${codeClass(st)}">${esc(st.status_code)}</span> <span class="mono">${esc(st.final_url)}</span> <span class="muted small">(final)</span></li>`
            : ""
        }</ol>`;
        return html;
      })
      .join("<hr>");
  } else if (tab === "body") {
    body.innerHTML = steps
      .map((st, i) => {
        let html = stepTitle(st, n);
        if (t.method === "HEAD") return html + '<p class="muted">Requête HEAD : le serveur ne renvoie pas de corps.</p>';
        if (st.body_preview === null || st.body_preview === undefined) return html + '<p class="muted">Aucun corps reçu.</p>';
        const info = `${fmtBytes(st.body_bytes)} reçus · aperçu des ${st.body_preview.length} premiers caractères` +
          (st.body_binary ? " · contenu binaire probable" : "");
        return html + `<p class="muted small">${esc(info)} — texte brut, rien n'est exécuté ; valeurs de cookies masquées.</p><pre class="box" data-step="${i}"></pre>`;
      })
      .join("<hr>");
    body.querySelectorAll("pre[data-step]").forEach((pre) => {
      pre.textContent = steps[Number(pre.dataset.step)].body_preview;
    });
  }
}

// ---------------------------------------------------------------- historique
async function loadHistory() {
  try {
    const list = await api("/api/tests");
    const sel = $("#history");
    const current = S.test ? S.test.id : "";
    sel.innerHTML =
      '<option value="">—</option>' +
      list
        .map((r) => {
          const d = new Date(r.created_at * 1000).toLocaleTimeString("fr-FR", { hour12: false });
          const urls = esc(r.config.url) + (r.config.url2 ? ` → ${esc(r.config.url2)}` : "");
          return `<option value="${esc(r.id)}">${d} · ${esc(r.config.method)} ${urls} · ${esc(STATE_LABELS[r.state] || r.state)}</option>`;
        })
        .join("");
    sel.value = current;
  } catch {
    /* ignore */
  }
}
$("#history").addEventListener("change", async (e) => {
  if (!e.target.value) return;
  const run = await api(`/api/tests/${encodeURIComponent(e.target.value)}`);
  openTest(run);
});

// ------------------------------------------------------------------ démarrage
(async function init() {
  try {
    S.info = await api("/api/info");
    $("#total").max = S.info.limits.total_requests;
    $("#concurrency").max = S.info.limits.concurrency;
    await loadProxies();
    if (S.info.example) {
      $("#example").hidden = false;
      $("#example-urls").innerHTML = [S.info.example.url, ...S.info.example.other_urls]
        .map((u) => `<option value="${esc(u)}">`)
        .join("");
      applyExample();
    }
    await loadHistory();
    const tests = await api("/api/tests");
    if (tests.length) openTest(tests[0]);
    renderAll();
  } catch (err) {
    showError(`Impossible de contacter le serveur : ${err.message}`);
  }
})();
