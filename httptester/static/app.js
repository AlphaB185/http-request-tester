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
["#proxy-mode", "#include-direct", "#total"].forEach((s) => $(s).addEventListener("input", updateTotalHint));

function routeCount() {
  if (connectionMode() === "direct") return 1;
  return S.selectedProxies.size + ($("#include-direct").checked ? 1 : 0);
}
function updateTotalHint() {
  const n = routeCount();
  const total = Number($("#total").value) || 0;
  const compare = $("#proxy-mode").value === "compare" && n > 1;
  $("#total-hint").textContent = compare
    ? `Total : ${total} × ${n} connexions = ${total * n} requêtes.`
    : n > 1 ? `Les ${total} requêtes sont réparties sur ${n} connexions.` : "";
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
  return {
    url: $("#url").value.trim(),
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
  $("#test-title").textContent = `${run.config.method} ${run.config.url}`;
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
    [s.planned, "prévues"],
    [s.completed, "terminées"],
    [s.running, "en cours"],
    [s.pending || s.not_started, s.not_started ? "non lancées" : "en attente"],
    [s.responses, "réponses HTTP"],
    [s.errors, "sans réponse"],
    ...(s.cancelled ? [[s.cancelled, "annulées (arrêt)"]] : []),
    [s.actual_rps, "req/s réelles"],
    [`${s.duration_s} s`, "durée"],
  ];
  $("#stats").innerHTML = items.map(([v, l]) => `<div class="stat"><b>${esc(v)}</b><span>${l}</span></div>`).join("");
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
          const errs = Object.entries(r.error_types)
            .map(([k, v]) => `<span class="chip code cerr" title="${esc(v.label)}">${esc(k)}×${v.count}</span>`)
            .join("");
          const l = r.latency_ms;
          return `<tr data-route="${esc(r.route_id)}" class="${selected === r.route_id ? "selected" : ""}">
            <td class="mono label-cell" title="${esc(r.label)}">${esc(r.label)}</td>
            <td class="num">${r.completed}${r.cancelled ? ` <span class="muted">(+${r.cancelled} ann.)</span>` : ""}</td>
            <td class="num">${r.success_rate === null ? "–" : r.success_rate + " %"}</td>
            <td class="chips">${codes || '<span class="muted">–</span>'}</td>
            <td class="chips">${errs || '<span class="muted">–</span>'}</td>
            <td class="num">${fmtMs(l.min)}</td><td class="num">${fmtMs(l.avg)}</td>
            <td class="num">${fmtMs(l.p50)}</td><td class="num">${fmtMs(l.p95)}</td><td class="num">${fmtMs(l.max)}</td>
          </tr>`;
        })
        .join("")
    : '<tr><td colspan="10" class="muted">—</td></tr>';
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
    ["all", "Tous"], ["2xx", "2xx succès"], ["3xx", "3xx redirection"], ["4xx", "4xx erreur client"],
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
      const code =
        t.state === "running" ? "…" : t.status_code ?? (t.state === "cancelled" ? "annulée" : "ERR");
      const tail =
        t.status_code !== null && t.status_code !== undefined
          ? `${esc(t.final_url)}${t.redirect_count ? ` <span class="muted">(${t.redirect_count} redir.)</span>` : ""}` +
            (t.error_label ? ` <span class="danger">${esc(t.error_label)}</span>` : "")
          : t.state === "running"
          ? '<span class="muted">en cours…</span>'
          : `<span class="danger">${esc(t.error_label || t.error_type)}</span>`;
      return `<tr data-id="${t.id}" class="${S.selectedTask === t.id ? "selected" : ""}">
        <td class="num">${t.id}</td>
        <td class="mono" title="${esc(t.proxy)}">${esc(t.proxy)}</td>
        <td><span class="code ${codeClass(t)}">${esc(code)}</span></td>
        <td class="num">${t.state === "running" ? "…" : fmtMs(t.elapsed_ms)}</td>
        <td class="num">${fmtBytes(t.body_bytes)}</td>
        <td class="url">${tail}</td>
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

function renderDetail() {
  const t = S.detailData;
  if (!t) return;
  $("#detail-title").textContent = `Tâche #${t.id ?? ""} — ${t.status_code ?? (t.state === "running" ? "en cours" : "sans réponse")}`;
  const body = $("#detail-body");
  const tab = S.detailTab;
  if (tab === "summary") {
    const rows = [
      ["Connexion", t.proxy],
      ["Requête", `${t.method} ${t.url}`],
      ["État", t.state],
      ["Code HTTP", t.status_code !== null && t.status_code !== undefined ? `${t.status_code} ${t.reason || ""}` : "—"],
      ["Version HTTP", t.http_version],
      ["Temps total", t.elapsed_ms !== null ? `${fmtMs(t.elapsed_ms)} ms` : "—"],
      ["Premier octet (en-têtes)", t.ttfb_ms !== null ? `${fmtMs(t.ttfb_ms)} ms` : "—"],
      ["URL finale", t.final_url],
      ["Redirections suivies", t.redirect_count],
      ["Type de contenu", t.content_type],
      ["Taille du corps", t.body_bytes !== null ? `${fmtBytes(t.body_bytes)}${t.body_truncated ? " (lecture limitée)" : ""}` : "—"],
      ["Démarrée à", t.started_at ? new Date(t.started_at * 1000).toLocaleTimeString("fr-FR", { hour12: false }) + "." + String(Math.floor((t.started_at % 1) * 1000)).padStart(3, "0") : "—"],
    ];
    let html = "";
    if (t.note) html += `<div class="note">${esc(t.note)}</div>`;
    if (t.error_type) {
      html += `<div class="error-box"><b>${esc(t.error_label)}</b> <span class="mono">[${esc(t.error_type)}]</span>` +
        (t.error_detail ? `<br><span class="mono small">${esc(t.error_detail)}</span>` : "") + "</div><br>";
    }
    html += `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? "—")}</dd>`).join("")}</dl>`;
    body.innerHTML = html;
  } else if (tab === "headers") {
    let html = `<h2>En-têtes de réponse</h2>${headerTable(t.response_headers)}<br>`;
    html += `<h2>En-têtes envoyés (1re requête)</h2>${headerTable(t.request_headers)}`;
    if (t.final_request_headers) html += `<br><h2>En-têtes envoyés (dernière requête)</h2>${headerTable(t.final_request_headers)}`;
    body.innerHTML = html;
  } else if (tab === "redirects") {
    const chain = t.redirects || [];
    if (!chain.length) {
      body.innerHTML = '<p class="muted">Aucune redirection.</p>' +
        (t.final_url ? `<p>URL finale : <span class="mono">${esc(t.final_url)}</span></p>` : "");
    } else {
      body.innerHTML = `<ol class="chain">${chain
        .map(
          (h, i) => `<li><span class="code c${String(h.status_code)[0]}">${h.status_code}</span>
            <span class="mono">${esc(h.url)}</span><br>
            <span class="muted small">→ Location : </span><span class="mono">${esc(h.location)}</span>
            ${h.followed ? "" : ' <b class="danger small">(non suivie)</b>'}</li>`
        )
        .join("")}${
        t.final_url && chain.some((h) => h.followed)
          ? `<li><span class="code ${codeClass(t)}">${esc(t.status_code)}</span> <span class="mono">${esc(t.final_url)}</span> <span class="muted small">(final)</span></li>`
          : ""
      }</ol>`;
    }
  } else if (tab === "body") {
    if (t.method === "HEAD") {
      body.innerHTML = '<p class="muted">Requête HEAD : le serveur ne renvoie pas de corps.</p>';
    } else if (t.body_preview === null || t.body_preview === undefined) {
      body.innerHTML = '<p class="muted">Aucun corps reçu.</p>';
    } else {
      const info = `${fmtBytes(t.body_bytes)} reçus · aperçu des ${t.body_preview.length} premiers caractères` +
        (t.body_binary ? " · contenu binaire probable" : "");
      body.innerHTML = `<p class="muted small">${esc(info)} — affiché comme texte brut, rien n'est exécuté.</p><pre class="box"></pre>`;
      body.querySelector("pre").textContent = t.body_preview;
    }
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
          return `<option value="${esc(r.id)}">${d} · ${esc(r.config.method)} ${esc(r.config.url)} · ${esc(STATE_LABELS[r.state] || r.state)}</option>`;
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
