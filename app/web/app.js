const $ = (id) => document.getElementById(id);
const state = { me: null, offset: 0, limit: 50, total: 0 };

async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  if (response.status === 401) { showLogin(); throw new Error("Faça login para continuar."); }
  if (!response.ok) {
    let detail = `Erro ${response.status}`;
    try { detail = (await response.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return response.status === 204 ? null : response.json();
}

function showLogin() {
  $("login").hidden = false;
  $("app").hidden = true;
}

function say(id, text, kind) {
  const node = $(id);
  node.textContent = text || "";
  node.className = "msg" + (kind ? " " + kind : "");
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function boot() {
  try {
    state.me = await api("GET", "/api/me");
  } catch (e) { showLogin(); return; }
  $("login").hidden = true;
  $("app").hidden = false;
  $("who-email").textContent = state.me.email;
  const plan = $("who-plan");
  if (state.me.role === "admin") {
    plan.textContent = "admin";
    plan.className = "pill ok";
    document.querySelectorAll(".admin-only").forEach((el) => (el.hidden = false));
    loadClients();
  } else {
    plan.textContent = state.me.active ? `ativo até ${state.me.expires_at}` : "assinatura expirada";
    plan.className = "pill " + (state.me.active ? "ok" : "bad");
  }
  loadCompanies();
  loadPeople();
}

function filters() {
  const params = new URLSearchParams();
  const q = $("q").value.trim();
  const category = $("category").value.trim();
  if (q) params.set("q", q);
  if (category) params.set("category", category);
  if ($("has-email").checked) params.set("has_email", "true");
  if ($("has-phone").checked) params.set("has_phone", "true");
  return params;
}

async function loadCompanies() {
  const params = filters();
  params.set("limit", state.limit);
  params.set("offset", state.offset);
  try {
    const data = await api("GET", "/api/companies?" + params.toString());
    state.total = data.total;
    const body = $("empresas-body");
    body.replaceChildren();
    if (!data.items.length) {
      body.innerHTML = '<tr><td colspan="7" class="empty">Nenhuma empresa encontrada.</td></tr>';
    }
    for (const row of data.items) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${esc(row.name)}</td>
        <td>${esc(row.category)}</td>
        <td>${esc(row.phone)}</td>
        <td>${esc(row.emails)}</td>
        <td class="wrap">${row.website ? `<a href="${esc(row.website)}" target="_blank" rel="noopener noreferrer">${esc(host(row.website))}</a>` : ""}</td>
        <td>${row.rating ? esc(row.rating) : ""}${row.review_count ? ` <span class="muted">(${row.review_count})</span>` : ""}</td>
        <td class="wrap">${esc(row.address)}</td>`;
      body.appendChild(tr);
    }
    const from = state.total ? state.offset + 1 : 0;
    const to = Math.min(state.offset + state.limit, state.total);
    $("page-info").textContent = `${from}–${to} de ${state.total}`;
    $("prev").disabled = state.offset === 0;
    $("next").disabled = to >= state.total;
  } catch (e) {
    say("empresas-msg", e.message, "bad");
  }
}

function host(url) {
  try { return new URL(url).host.replace(/^www\./, ""); } catch (e) { return url; }
}

function peopleFilters() {
  const params = new URLSearchParams();
  const q = $("p-q").value.trim();
  const company = $("p-company").value.trim();
  const location = $("p-location").value.trim();
  if (q) params.set("q", q);
  if (company) params.set("company", company);
  if (location) params.set("location", location);
  if ($("p-has-email").checked) params.set("has_email", "true");
  return params;
}

const peopleState = { offset: 0, limit: 50, total: 0 };

async function loadPeople() {
  const params = peopleFilters();
  params.set("limit", peopleState.limit);
  params.set("offset", peopleState.offset);
  try {
    const data = await api("GET", "/api/people?" + params.toString());
    peopleState.total = data.total;
    const body = $("pessoas-body");
    body.replaceChildren();
    if (!data.available) {
      body.innerHTML = '<tr><td colspan="6" class="empty">A base de pessoas ainda não foi criada. Rode uma coleta do LinkedIn.</td></tr>';
      $("p-page-info").textContent = "";
      return;
    }
    if (!data.items.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">Nenhuma pessoa encontrada.</td></tr>';
    }
    for (const row of data.items) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${esc(row.name)}</td>
        <td class="wrap">${esc(row.role || row.headline)}</td>
        <td>${esc(row.company)}</td>
        <td>${esc(row.location)}</td>
        <td>${esc(row.email)}</td>
        <td>${row.url ? `<a href="${esc(row.url)}" target="_blank" rel="noopener noreferrer">abrir</a>` : ""}</td>`;
      body.appendChild(tr);
    }
    const from = peopleState.total ? peopleState.offset + 1 : 0;
    const to = Math.min(peopleState.offset + peopleState.limit, peopleState.total);
    $("p-page-info").textContent = `${from}–${to} de ${peopleState.total}`;
    $("p-prev").disabled = peopleState.offset === 0;
    $("p-next").disabled = to >= peopleState.total;
  } catch (e) {
    say("pessoas-msg", e.message, "bad");
  }
}

async function exportPeople() {
  const params = peopleFilters();
  say("pessoas-msg", "Gerando arquivo...");
  try {
    const response = await fetch("/api/people/export.csv?" + params.toString(), { credentials: "same-origin" });
    if (!response.ok) {
      let detail = `Erro ${response.status}`;
      try { detail = (await response.json()).detail || detail; } catch (e) {}
      throw new Error(detail);
    }
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = (response.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || "pessoas.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    say("pessoas-msg", "Download iniciado.", "ok");
  } catch (e) {
    say("pessoas-msg", e.message, "bad");
  }
}

async function exportCsv() {
  const params = filters();
  say("empresas-msg", "Gerando arquivo...");
  try {
    const response = await fetch("/api/companies/export.csv?" + params.toString(), { credentials: "same-origin" });
    if (!response.ok) {
      let detail = `Erro ${response.status}`;
      try { detail = (await response.json()).detail || detail; } catch (e) {}
      throw new Error(detail);
    }
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = (response.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || "empresas.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    say("empresas-msg", "Download iniciado.", "ok");
  } catch (e) {
    say("empresas-msg", e.message, "bad");
  }
}

async function loadClients() {
  try {
    const data = await api("GET", "/api/admin/clients");
    const body = $("clients-body");
    body.replaceChildren();
    if (!data.items.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Nenhum cliente ainda.</td></tr>';
      return;
    }
    for (const row of data.items) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${esc(row.name)}</td>
        <td>${esc(row.emails.join(", "))}</td>
        <td>${esc(row.expires_at || "—")}</td>
        <td><span class="pill ${row.active ? "ok" : "bad"}">${row.active ? "ativo" : row.status === "blocked" ? "bloqueado" : "expirado"}</span></td>
        <td>
          <button class="ghost" data-extend="${row.id}">+30 dias</button>
          <button class="ghost" data-toggle="${row.id}" data-blocked="${row.status === "blocked" ? 1 : 0}">${row.status === "blocked" ? "Desbloquear" : "Bloquear"}</button>
        </td>`;
      body.appendChild(tr);
    }
    body.querySelectorAll("[data-extend]").forEach((button) =>
      button.addEventListener("click", async () => {
        await api("POST", `/api/admin/clients/${button.dataset.extend}/extend`, { days: 30 });
        loadClients();
      })
    );
    body.querySelectorAll("[data-toggle]").forEach((button) =>
      button.addEventListener("click", async () => {
        await api("POST", `/api/admin/clients/${button.dataset.toggle}/status`, { blocked: button.dataset.blocked !== "1" });
        loadClients();
      })
    );
  } catch (e) {
    say("client-msg", e.message, "bad");
  }
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  say("login-msg", "");
  try {
    await api("POST", "/api/login", { email: $("login-email").value, password: $("login-password").value });
    $("login-password").value = "";
    boot();
  } catch (e) {
    say("login-msg", e.message, "bad");
  }
});

$("logout").addEventListener("click", async () => {
  await api("POST", "/api/logout");
  location.reload();
});

document.querySelectorAll(".tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((other) => other.classList.toggle("active", other === tab));
    document.querySelectorAll(".tab-panel").forEach((panel) => (panel.hidden = panel.id !== "tab-" + tab.dataset.tab));
    if (tab.dataset.tab === "clientes") loadClients();
    if (tab.dataset.tab === "pessoas") loadPeople();
    if (tab.dataset.tab === "coletas") loadCollect();
  })
);

let searchTimer = 0;
function onFilter() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.offset = 0; loadCompanies(); }, 250);
}
$("q").addEventListener("input", onFilter);
$("category").addEventListener("input", onFilter);
$("has-email").addEventListener("change", onFilter);
$("has-phone").addEventListener("change", onFilter);
$("prev").addEventListener("click", () => { state.offset = Math.max(0, state.offset - state.limit); loadCompanies(); });
$("next").addEventListener("click", () => { state.offset += state.limit; loadCompanies(); });
$("export").addEventListener("click", exportCsv);

let peopleTimer = 0;
function onPeopleFilter() {
  clearTimeout(peopleTimer);
  peopleTimer = setTimeout(() => { peopleState.offset = 0; loadPeople(); }, 250);
}
$("p-q").addEventListener("input", onPeopleFilter);
$("p-company").addEventListener("input", onPeopleFilter);
$("p-location").addEventListener("input", onPeopleFilter);
$("p-has-email").addEventListener("change", onPeopleFilter);
$("p-prev").addEventListener("click", () => { peopleState.offset = Math.max(0, peopleState.offset - peopleState.limit); loadPeople(); });
$("p-next").addEventListener("click", () => { peopleState.offset += peopleState.limit; loadPeople(); });
$("p-export").addEventListener("click", exportPeople);

async function loadCollect() {
  try {
    const data = await api("GET", "/api/collect/maps/jobs");
    const body = $("collect-body");
    body.replaceChildren();
    $("collect-state").textContent = data.engine ? "" : "motor do Maps parado (python services/maps/scripts/engine.py start)";
    if (!data.engine) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Motor do Maps não está respondendo em http://localhost:8080.</td></tr>';
      return;
    }
    if (!data.jobs.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Nenhuma coleta ainda.</td></tr>';
      return;
    }
    const labels = { pending: "aguardando", working: "em andamento", ok: "concluída", failed: "falhou" };
    for (const job of data.jobs) {
      const tr = document.createElement("tr");
      const when = job.date ? new Date(job.date) : null;
      tr.innerHTML = `
        <td>${esc(job.name)}</td>
        <td><span class="pill ${job.status === "ok" ? "ok" : job.status === "failed" ? "bad" : ""}">${labels[job.status] || esc(job.status)}</span></td>
        <td>${job.places || 0}</td>
        <td>${when && !isNaN(when) ? when.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : ""}</td>
        <td class="wrap">${esc(job.error)}</td>`;
      body.appendChild(tr);
    }
  } catch (e) {
    say("collect-msg", e.message, "bad");
  }
}

$("collect-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  say("collect-msg", "Criando coleta...");
  try {
    await api("POST", "/api/collect/maps/jobs", {
      what: $("col-what").value,
      where: $("col-where").value,
      depth: Number($("col-depth").value) || 5,
    });
    say("collect-msg", "Coleta iniciada. O resultado aparece aqui quando terminar (alguns minutos).", "ok");
    loadCollect();
  } catch (e) {
    say("collect-msg", e.message, "bad");
  }
});

$("collect-refresh").addEventListener("click", loadCollect);
$("collect-import").addEventListener("click", async () => {
  try {
    const totals = await api("POST", "/api/admin/import-maps");
    say("collect-msg", `importados: ${totals.new} novos, ${totals.updated} atualizados (${totals.files} arquivos)`, "ok");
    loadCompanies();
  } catch (e) {
    say("collect-msg", e.message, "bad");
  }
});

$("client-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  say("client-msg", "");
  try {
    await api("POST", "/api/admin/clients", {
      name: $("c-name").value,
      email: $("c-email").value,
      password: $("c-password").value,
      days: Number($("c-days").value) || 30,
    });
    $("client-form").reset();
    $("c-days").value = 30;
    say("client-msg", "Cliente criado.", "ok");
    loadClients();
  } catch (e) {
    say("client-msg", e.message, "bad");
  }
});

$("import-maps").addEventListener("click", async () => {
  say("import-msg", "Importando...");
  try {
    const totals = await api("POST", "/api/admin/import-maps");
    $("import-msg").textContent = `arquivos ${totals.files} · novos ${totals.new} · atualizados ${totals.updated}`;
    loadCompanies();
  } catch (e) {
    $("import-msg").textContent = e.message;
  }
});

boot();
