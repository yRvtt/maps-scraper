/* Simplified LinkedIn Profile CRM Controller */

const state = {
  activeTab: "collect",
  mode: "auto", // "auto" (all active free APIs) | "account" (LinkedIn Playwright only)
  workerRunning: false,
  lastLogId: 0,
  activeCampaigns: 0,
  searchTimer: null,
  apifyUsdLabel: null,
};

const $ = (id) => document.getElementById(id);

const PROFILE_API_CATALOG = [
  {
    id: "brightdata",
    name: "Bright Data",
    quota: "5.000 perfis/mês grátis",
    desc: "Maior cota mensal gratuita (sem cartão de crédito). Renova todo mês.",
    signup: "https://brightdata.com",
    field: "brightdata_api_key",
    cfgFlag: "brightdata_configured",
    cfgMask: "brightdata_masked",
  },
  {
    id: "apify",
    name: "Apify",
    quota: "~1.100 perfis/mês grátis",
    desc: "US$ 5/mês grátis com harvestapi (~US$ 0,004/perfil). Sem cartão.",
    signup: "https://console.apify.com/account/integrations",
    field: "apify_api_token",
    cfgFlag: "apify_token_configured",
    cfgMask: "apify_token_masked",
  },
  {
    id: "pdl",
    name: "People Data Labs",
    quota: "100 perfis/mês grátis",
    desc: "Base B2B estruturada que renova todo mês. Sem cartão.",
    signup: "https://www.peopledatalabs.com",
    field: "pdl_api_key",
    cfgFlag: "pdl_configured",
    cfgMask: "pdl_masked",
  },
  {
    id: "scrapecreators",
    name: "ScrapeCreators",
    quota: "100 créditos grátis",
    desc: "Créditos gratuitos no cadastro para perfis públicos do LinkedIn.",
    signup: "https://scrapecreators.com",
    field: "scrapecreators_api_key",
    cfgFlag: "scrapecreators_configured",
    cfgMask: "scrapecreators_masked",
  },
  {
    id: "enrichlayer",
    name: "Enrich Layer",
    quota: "100–500 créditos grátis",
    desc: "Sucessor do Proxycurl com créditos de teste ao cadastrar.",
    signup: "https://enrichlayer.com",
    field: "enrichlayer_api_key",
    cfgFlag: "enrichlayer_configured",
    cfgMask: "enrichlayer_masked",
  },
];

const SEARCH_API_CATALOG = [
  {
    id: "serper",
    name: "Serper (Google)",
    quota: "2.500 buscas grátis",
    desc: "Encontra links br.linkedin.com/in/ no Google sem gastar créditos de perfil.",
    signup: "https://serper.dev",
    field: "serper_api_key",
    cfgFlag: "serper_configured",
    cfgMask: "serper_masked",
  },
  {
    id: "tavily",
    name: "Tavily",
    quota: "1.000 buscas/mês grátis",
    desc: "Busca web com filtro de domínio LinkedIn. Renova todo mês, sem cartão.",
    signup: "https://tavily.com",
    field: "tavily_api_key",
    cfgFlag: "tavily_configured",
    cfgMask: "tavily_masked",
  },
  {
    id: "serpapi",
    name: "SerpApi",
    quota: "250 buscas/mês grátis",
    desc: "Busca Google confiável com plano gratuito recorrente mensal.",
    signup: "https://serpapi.com",
    field: "serpapi_api_key",
    cfgFlag: "serpapi_configured",
    cfgMask: "serpapi_masked",
  },
];

const FRIENDLY_NAMES = {
  brightdata: "Bright Data",
  apify: "Apify",
  pdl: "People Data Labs",
  scrapecreators: "ScrapeCreators",
  enrichlayer: "Enrich Layer",
  account: "Conta LinkedIn",
  serper: "Serper",
  tavily: "Tavily",
  serpapi: "SerpApi",
};

function toast(msg, isError = false) {
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = msg;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

function detailText(data, status) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (item && (item.msg || item.detail)) || JSON.stringify(item))
      .join("; ");
  }
  if (detail) return JSON.stringify(detail);
  return typeof data === "string" && data.trim() ? data : `HTTP ${status}`;
}

async function api(url, options = {}) {
  const opts = { credentials: "same-origin", ...options };
  if (typeof opts.body === "string" && !opts.headers) {
    opts.headers = { "Content-Type": "application/json" };
  }
  const resp = await fetch(url, opts);
  const isJson = (resp.headers.get("content-type") || "").includes("application/json");
  const data = isJson ? await resp.json() : await resp.text();
  if (!resp.ok) {
    throw new Error(detailText(data, resp.status));
  }
  return data;
}

function esc(s) {
  if (s == null) return "";
  return String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function initials(name) {
  const p = (name || "?").trim().split(/\s+/);
  return ((p[0]?.[0] || "") + (p[1]?.[0] || "")).toUpperCase() || "?";
}

/* ================= Navigation ================= */
function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  if (tab === "profiles") loadProfiles();
  if (tab === "apis") loadApisPage();
  if (tab === "collect") {
    loadOverview();
    loadCampaigns();
  }
}

/* ================= Tab 1: Coleta 24/7 ================= */
async function loadOverview() {
  try {
    const data = await api(`/api/overview?provider=${encodeURIComponent(state.mode)}`);
    const { stats, limits, worker } = data;

    $("kpi-profiles").textContent = stats.profiles;
    $("nav-profiles-count").textContent = stats.profiles;
    $("kpi-pending").textContent = stats.queue.pending;
    $("kpi-today").textContent = stats.usage.today_profiles;
    $("kpi-day-limit").parentElement.style.display = limits.max_profiles_per_day > 0 ? "inline" : "none";
    $("kpi-day-limit").textContent = limits.max_profiles_per_day;

    const pool = limits.pool_providers || [];
    const search = limits.search_providers || [];
    const totalApis = new Set([...pool, ...search]).size;
    $("nav-apis-count").textContent = totalApis;

    // Clear visual chips showing EXACTLY what is connected and ready
    const chipsBox = $("active-apis-chips");
    if (state.mode === "account") {
      chipsBox.innerHTML = limits.account_connected
        ? `<span class="chip chip-active"><span class="chip-dot"></span>Conta LinkedIn conectada</span>`
        : `<span class="chip">Nenhuma conta conectada</span>`;
    } else if (pool.length === 0 && search.length === 0) {
      chipsBox.innerHTML = `<span class="chip">Nenhuma API configurada — vá em APIs & Conexões</span>`;
    } else {
      const pChips = pool.map((id) => `<span class="chip chip-active"><span class="chip-dot"></span>${esc(FRIENDLY_NAMES[id] || id)}</span>`);
      const sOnly = search.filter((id) => !pool.includes(id));
      const sChips = sOnly.map((id) => `<span class="chip chip-active"><span class="chip-dot"></span>${esc(FRIENDLY_NAMES[id] || id)} (busca)</span>`);
      chipsBox.innerHTML = [...pChips, ...sChips].join("");
    }

    $("account-callout").style.display =
      state.mode === "account" && !limits.account_connected ? "flex" : "none";

    state.activeCampaigns = Number(limits.active_campaigns || 0);
    state.workerRunning = Boolean(worker.running);

    const pill = $("sidebar-worker-pill");
    pill.classList.toggle("running", state.workerRunning);
    $("sidebar-worker-label").textContent = state.workerRunning ? "Coletando 24/7" : "Worker parado";

    const toggleBtn = $("btn-worker-toggle");
    if (state.workerRunning) {
      toggleBtn.className = "btn btn-danger";
      toggleBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg><span>Pausar</span>`;
    } else {
      toggleBtn.className = "btn btn-primary";
      toggleBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg><span>Iniciar 24/7</span>`;
    }
    $("btn-worker-once").disabled = state.workerRunning;
    $("worker-last-message").textContent = worker.last_message || "Pronto para iniciar.";
  } catch (err) {
    toast(err.message, true);
  }
}

async function loadCampaigns() {
  try {
    const data = await api("/api/campaigns");
    const items = data.items || [];
    const activeCount = items.filter((c) => c.enabled).length;
    $("campaigns-count-pill").textContent = `${activeCount} ativo(s)`;

    const box = $("campaigns-list");
    if (!items.length) {
      box.innerHTML = `<div class="empty-inline">Nenhum alvo cadastrado. Digite acima o que você quer buscar (ex: Neo4j).</div>`;
      return;
    }

    const scopeLabel = { br: "Brasil", global: "Mundo todo", us: "EUA", gb: "Reino Unido" };
    box.innerHTML = items
      .map(
        (c) => `
        <div class="target-row">
          <div class="target-info">
            <div class="target-title">
              ${esc(c.keywords)}
              ${c.location ? `<span style="color:var(--muted)">· ${esc(c.location)}</span>` : ""}
              ${c.extra_terms ? `<span style="color:var(--muted)">· ${esc(c.extra_terms)}</span>` : ""}
              <span class="pill ${c.enabled ? "pill-green" : "pill-muted"}" style="margin-left:6px">${esc(scopeLabel[c.country_code] || c.country_code)}</span>
            </div>
            <div class="target-meta">
              ${c.discovered_count} perfis achados · pág. ${c.pages_fetched}/${c.max_pages}
              ${c.last_error ? `· <span style="color:var(--red)">${esc(c.last_error)}</span>` : ""}
            </div>
          </div>
          <div class="target-actions">
            <button class="btn btn-secondary btn-xs" data-camp-discover="${c.id}">Buscar +1 pág.</button>
            <button class="btn btn-ghost btn-xs" data-camp-toggle="${c.id}" data-enabled="${c.enabled ? "1" : "0"}">${c.enabled ? "Pausar" : "Ativar"}</button>
            <button class="icon-btn" data-camp-del="${c.id}" title="Excluir">✕</button>
          </div>
        </div>`
      )
      .join("");

    box.querySelectorAll("[data-camp-discover]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const res = await api(`/api/campaigns/${btn.dataset.campDiscover}/discover`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ provider: state.mode, pages: 1 }),
          });
          toast(res.message);
          loadCampaigns();
          loadOverview();
          pollLogs();
        } catch (err) {
          toast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    box.querySelectorAll("[data-camp-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/campaigns/${btn.dataset.campToggle}/toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: btn.dataset.enabled !== "1" }),
        });
        loadCampaigns();
        loadOverview();
      });
    });

    box.querySelectorAll("[data-camp-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/campaigns/${btn.dataset.campDel}`, { method: "DELETE" });
        toast("Alvo removido.");
        loadCampaigns();
        loadOverview();
      });
    });
  } catch (err) {
    toast(err.message, true);
  }
}

async function pollLogs() {
  try {
    const data = await api(`/api/logs?since_id=${state.lastLogId}`);
    if (data.entries && data.entries.length > 0) {
      const box = $("log-console");
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      for (const e of data.entries) {
        const line = document.createElement("div");
        line.className = "log-line";
        line.innerHTML = `<span class="log-time">${esc(e.timestamp)}</span><span class="log-${esc(e.level)}">${esc(e.message)}</span>`;
        box.appendChild(line);
      }
      state.lastLogId = data.last_id;
      if (atBottom) box.scrollTop = box.scrollHeight;
    }
  } catch {
    // silent retry
  }
}

/* ================= Tab 3: Visual APIs & Conexões ================= */
async function loadApisPage() {
  try {
    const [settings, accStatus] = await Promise.all([
      api("/api/settings"),
      api("/api/account/status"),
    ]);

    // Populate advanced limits
    $("cfg-actor-id").value = settings.apify_actor_id || "";
    $("cfg-input-mode").value = settings.apify_input_mode || "urls";
    $("cfg-max-usd").value = settings.free_tier_max_monthly_usd;
    $("cfg-max-day").value = settings.max_profiles_per_day;
    $("cfg-bd-max-day").value = settings.brightdata_max_per_day;
    $("cfg-batch-size").value = settings.batch_size;
    $("cfg-acc-max-day").value = settings.account_max_profiles_per_day;
    $("cfg-acc-delay").value = settings.account_delay_seconds;
    $("cfg-acc-headless").value = settings.account_headless ? "true" : "false";

    // Render Profile API cards + LinkedIn Account card
    const profCards = PROFILE_API_CATALOG.map((item) => {
      const ok = Boolean(settings[item.cfgFlag]);
      const mask = settings[item.cfgMask] || "";
      const extraLine =
        item.id === "apify" && ok && state.apifyUsdLabel
          ? `<div class="api-mask">${esc(state.apifyUsdLabel)}</div>`
          : ok
            ? `<div class="api-mask">Chave ativa: ${esc(mask)}</div>`
            : "";
      return `
        <div class="api-card ${ok ? "connected" : ""}">
          <div class="api-card-top">
            <div>
              <div class="api-name">${esc(item.name)}</div>
              <div class="api-quota">${esc(item.quota)}</div>
            </div>
            <span class="pill ${ok ? "pill-green" : "pill-muted"}">${ok ? "Ativa" : "Disponível"}</span>
          </div>
          <p class="api-desc">${esc(item.desc)}</p>
          ${extraLine}
          <div class="api-input-row">
            <input type="password" class="input" id="key-${item.id}" placeholder="${ok ? "Trocar chave..." : "Cole sua chave grátis aqui"}" />
            <button class="btn btn-primary btn-sm" data-save-key="${item.field}" data-input-id="key-${item.id}">Salvar</button>
          </div>
          <div class="api-card-footer">
            <span>${ok ? "Entra no rodízio automático" : "Custo US$ 0"}</span>
            <a href="${item.signup}" target="_blank" rel="noopener">Pegar chave grátis ↗</a>
          </div>
        </div>`;
    });

    // Add Account Playwright card at the end of Profile APIs
    const accOk = Boolean(accStatus.connected);
    profCards.push(`
      <div class="api-card ${accOk ? "connected" : ""}">
        <div class="api-card-top">
          <div>
            <div class="api-name">Conta LinkedIn (Local)</div>
            <div class="api-quota">~${accStatus.max_profiles_per_day} perfis/dia grátis</div>
          </div>
          <span class="pill ${accOk ? "pill-green" : "pill-muted"}">${accStatus.login_in_progress ? "Fazendo login..." : accOk ? "Conectada" : "Desconectada"}</span>
        </div>
        <p class="api-desc">Abre o navegador para você fazer login manualmente (não salva senha). Evite usar sua conta pessoal principal.</p>
        <div class="api-input-row">
          <button class="btn btn-secondary btn-sm" id="btn-card-acc-login" ${accStatus.login_in_progress ? "disabled" : ""} style="flex:1">
            ${accOk ? "Reconectar Conta" : "Conectar Conta (Login Manual)"}
          </button>
          ${accOk ? `<button class="btn btn-ghost btn-sm" id="btn-card-acc-logout">Sair</button>` : ""}
        </div>
        <div class="api-card-footer">
          <span>Pausa de ${accStatus.delay_seconds}s entre perfis</span>
          <span>Playwright local</span>
        </div>
      </div>`);

    $("profile-apis-grid").innerHTML = profCards.join("");

    // Render Search API cards
    $("search-apis-grid").innerHTML = SEARCH_API_CATALOG.map((item) => {
      const ok = Boolean(settings[item.cfgFlag]);
      const mask = settings[item.cfgMask] || "";
      return `
        <div class="api-card ${ok ? "connected" : ""}">
          <div class="api-card-top">
            <div>
              <div class="api-name">${esc(item.name)}</div>
              <div class="api-quota">${esc(item.quota)}</div>
            </div>
            <span class="pill ${ok ? "pill-green" : "pill-muted"}">${ok ? "Ativa" : "Disponível"}</span>
          </div>
          <p class="api-desc">${esc(item.desc)}</p>
          ${ok ? `<div class="api-mask">Chave ativa: ${esc(mask)}</div>` : ""}
          <div class="api-input-row">
            <input type="password" class="input" id="key-${item.id}" placeholder="${ok ? "Trocar chave..." : "Cole sua chave grátis aqui"}" />
            <button class="btn btn-primary btn-sm" data-save-key="${item.field}" data-input-id="key-${item.id}">Salvar</button>
          </div>
          <div class="api-card-footer">
            <span>Economiza créditos de perfil</span>
            <a href="${item.signup}" target="_blank" rel="noopener">Pegar chave grátis ↗</a>
          </div>
        </div>`;
    }).join("");

    // Bind inline Save Key buttons
    document.querySelectorAll("[data-save-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const val = $(btn.dataset.inputId).value.trim();
        if (!val) return toast("Cole a chave antes de salvar.", true);
        btn.disabled = true;
        try {
          await api("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ [btn.dataset.saveKey]: val }),
          });
          toast("Chave salva e ativada no Pool!");
          await loadApisPage();
          await loadOverview();
        } catch (err) {
          toast(err.message, true);
        } finally {
          btn.disabled = false;
        }
      });
    });

    const loginBtn = $("btn-card-acc-login");
    if (loginBtn) {
      loginBtn.addEventListener("click", triggerAccountLogin);
    }
    const logoutBtn = $("btn-card-acc-logout");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        await api("/api/account/logout", { method: "POST" });
        toast("Conta desconectada.");
        loadApisPage();
        loadOverview();
      });
    }
  } catch (err) {
    toast(err.message, true);
  }
}

async function triggerAccountLogin() {
  try {
    const res = await api("/api/account/login", { method: "POST" });
    toast(res.message);
    loadApisPage();
    loadOverview();
  } catch (err) {
    // Servidor sem tela (VPS) não abre navegador: manda para o cookie.
    switchTab("apis");
    const field = $("li-at");
    if (field) field.focus();
    toast("Navegador indisponível aqui. Cole o cookie li_at na aba APIs & Conexões.", true);
  }
}

/* ================= Tab 2: Base de Perfis ================= */
function buildFilterParams() {
  const params = new URLSearchParams();
  const map = {
    q: $("filter-q").value.trim(),
    company: $("filter-company").value.trim(),
    skill: $("filter-skill").value.trim(),
    location: $("filter-location").value.trim(),
  };
  for (const [k, v] of Object.entries(map)) {
    if (v) params.set(k, v);
  }
  return params;
}

let profilesOffset = 0;
const PROFILES_PAGE = 200;

async function loadProfiles(append = false) {
  try {
    if (!append) profilesOffset = 0;
    const params = buildFilterParams();
    params.set("limit", String(PROFILES_PAGE));
    params.set("offset", String(profilesOffset));
    const data = await api(`/api/profiles?${params.toString()}`);
    const tbody = $("profiles-tbody");
    const empty = $("profiles-empty-state");
    $("profiles-result-count").textContent = `${data.count} perfil(is) encontrado(s)`;
    $("nav-profiles-count").textContent = data.count;

    if (!data.items || !data.items.length) {
      if (!append) {
        tbody.innerHTML = "";
        empty.classList.add("visible");
      }
      $("profiles-shown").textContent = "";
      $("btn-profiles-more").style.display = "none";
      return;
    }

    empty.classList.remove("visible");
    const rows = data.items
      .map(
        (p) => `
        <tr data-pid="${p.id}">
          <td>
            <div class="profile-cell">
              <div class="avatar">${esc(initials(p.full_name))}</div>
              <div>
                <div class="profile-name">${esc(p.full_name)}</div>
                <div class="profile-sub">/${esc(p.public_id)}</div>
              </div>
            </div>
          </td>
          <td>${esc(p.current_role || p.headline || "—")}</td>
          <td>${esc(p.current_company || "—")}</td>
          <td>${esc(p.location || p.country || "—")}</td>
          <td><div class="chip-list">${(p.skills || []).slice(0, 3).map((s) => `<span class="chip">${esc(s)}</span>`).join("")}</div></td>
          <td style="color:var(--muted)">Ver →</td>
        </tr>`
      )
      .join("");

    if (append) tbody.insertAdjacentHTML("beforeend", rows);
    else tbody.innerHTML = rows;

    tbody.querySelectorAll("tr:not([data-bound])").forEach((tr) => {
      tr.dataset.bound = "1";
      tr.addEventListener("click", () => openProfileDrawer(tr.dataset.pid));
    });

    profilesOffset += data.items.length;
    $("profiles-shown").textContent = `${Math.min(profilesOffset, data.count)} de ${data.count}`;
    $("btn-profiles-more").style.display = profilesOffset < data.count ? "" : "none";
  } catch (err) {
    toast(err.message, true);
  }
}

async function openProfileDrawer(id) {
  $("drawer-backdrop").classList.add("open");
  $("profile-drawer").classList.add("open");
  $("drawer-name").textContent = "Carregando...";
  $("drawer-headline").textContent = "";
  $("drawer-body").innerHTML = `<p style="color:var(--muted)">Buscando detalhes...</p>`;
  try {
    const p = await api(`/api/profiles/${id}`);
    $("drawer-name").textContent = p.full_name;
    $("drawer-headline").textContent = p.headline || p.current_role || "";
    const expHtml = (p.experiences || []).length
      ? `<div class="timeline">${p.experiences.map((e) => `<div class="timeline-item"><h5>${esc(e.title || "Cargo")} · ${esc(e.company_name || "")}</h5><div class="tl-dates">${esc(e.start_date || "?")} — ${esc(e.is_current ? "Atual" : e.end_date || "?")}</div>${e.description ? `<p>${esc(e.description)}</p>` : ""}</div>`).join("")}</div>`
      : `<p style="color:var(--muted)">Sem experiências registradas.</p>`;
    const eduHtml = (p.educations || []).length
      ? `<div class="timeline">${p.educations.map((ed) => `<div class="timeline-item"><h5>${esc(ed.school_name || "Instituição")}</h5><div class="tl-dates">${esc([ed.degree, ed.field_of_study].filter(Boolean).join(" · "))}</div></div>`).join("")}</div>`
      : `<p style="color:var(--muted)">Sem formação registrada.</p>`;

    $("drawer-body").innerHTML = `
      <div class="drawer-section">
        <h4>Resumo</h4>
        <div class="meta-grid">
          <div class="meta-item"><span>Empresa</span><strong>${esc(p.current_company || "—")}</strong></div>
          <div class="meta-item"><span>Local</span><strong>${esc(p.location || p.country || "—")}</strong></div>
          <div class="meta-item"><span>E-mail</span><strong>${esc(p.email || "—")}</strong></div>
          <div class="meta-item"><span>LinkedIn</span><a href="${esc(p.linkedin_url)}" target="_blank" rel="noopener">${esc(p.public_id)} ↗</a></div>
        </div>
      </div>
      ${p.about ? `<div class="drawer-section"><h4>Sobre</h4><p>${esc(p.about)}</p></div>` : ""}
      <div class="drawer-section"><h4>Experiências (${(p.experiences || []).length})</h4>${expHtml}</div>
      <div class="drawer-section"><h4>Formação (${(p.educations || []).length})</h4>${eduHtml}</div>
      <div class="drawer-section"><h4>Skills (${(p.skills || []).length})</h4><div class="chip-list">${(p.skills || []).map((s) => `<span class="chip">${esc(s)}</span>`).join("")}</div></div>
      <details class="raw-json"><summary>Ver JSON bruto</summary><pre>${esc(JSON.stringify(p.raw_json || {}, null, 2))}</pre></details>
    `;
  } catch (err) {
    $("drawer-body").innerHTML = `<p style="color:var(--red)">${esc(err.message)}</p>`;
  }
}

/* ================= Events ================= */
function wireEvents() {
  document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  $("btn-profiles-more").addEventListener("click", () => loadProfiles(true));
  $("btn-goto-apis").addEventListener("click", () => switchTab("apis"));
  $("btn-quick-account-login").addEventListener("click", triggerAccountLogin);
  const cookieBtn = $("btn-save-cookie");
  if (cookieBtn) {
    cookieBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/account/cookie", {
          method: "POST",
          body: JSON.stringify({ li_at: $("li-at").value, jsessionid: $("jsessionid").value }),
        });
        $("li-at").value = "";
        $("jsessionid").value = "";
        toast(res.connected ? "Sessão salva por cookie." : "Não salvou.");
        loadApisPage();
        loadOverview();
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  // Segmented mode switch
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      state.mode = b.dataset.mode;
      document.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === b));
      loadOverview();
    });
  });

  // Single Start / Pause button
  $("btn-worker-toggle").addEventListener("click", async () => {
    try {
      if (state.workerRunning) {
        await api("/api/worker/stop", { method: "POST" });
        toast("Pausando worker...");
      } else {
        const pending = Number($("kpi-pending").textContent || "0");
        if (pending === 0 && state.activeCampaigns === 0) {
          toast("Digite primeiro o que você quer buscar no campo 'O que coletar'.", true);
          $("camp-keywords").focus();
          return;
        }
        await api("/api/worker/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider: state.mode }),
        });
        toast("Coleta 24/7 iniciada!");
      }
      loadOverview();
      pollLogs();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("btn-worker-once").addEventListener("click", async () => {
    const btn = $("btn-worker-once");
    btn.disabled = true;
    try {
      const res = await api("/api/worker/run-once", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: state.mode }),
      });
      toast(`${res.message}`);
      loadOverview();
      pollLogs();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Create target
  $("btn-create-campaign").addEventListener("click", async () => {
    const kw = $("camp-keywords").value.trim();
    if (!kw) return toast("Digite o que você quer buscar (ex: Neo4j).", true);
    const btn = $("btn-create-campaign");
    btn.disabled = true;
    btn.textContent = "Buscando...";
    try {
      const res = await api("/api/campaigns", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          keywords: kw,
          location: $("camp-location").value.trim() || null,
          extra_terms: $("camp-extra").value.trim() || null,
          country_code: $("camp-country").value,
          max_pages: 10,
          discover_now: true,
          provider: state.mode,
        }),
      });
      $("camp-keywords").value = "";
      $("camp-location").value = "";
      $("camp-extra").value = "";
      if (res.discovery && res.discovery.error) {
        toast(`Alvo salvo! ${res.discovery.error}`, true);
      } else if (res.discovery) {
        toast(res.discovery.message);
      } else {
        toast("Alvo adicionado!");
      }
      loadCampaigns();
      loadOverview();
      pollLogs();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "+ Buscar";
    }
  });

  $("btn-retry-failed").addEventListener("click", async () => {
    const res = await api("/api/queue/retry-failed", { method: "POST" });
    toast(`${res.requeued} item(ns) devolvido(s) para a fila.`);
    loadOverview();
  });

  $("btn-clear-logs").addEventListener("click", async () => {
    await api("/api/logs/clear", { method: "POST" });
    $("log-console").innerHTML = "";
  });

  // Check quotas on APIs page
  $("btn-check-all-quotas").addEventListener("click", async () => {
    try {
      const q = await api("/api/quota?provider=apify");
      if (q.remote && q.remote.monthly_used_usd != null) {
        state.apifyUsdLabel = `Uso mensal: US$ ${Number(q.remote.monthly_used_usd).toFixed(2)} / US$ ${Number(q.remote.effective_cap_usd).toFixed(2)}`;
      }
      const pool = await api("/api/quota?provider=auto");
      toast(pool.remote.reason);
      loadApisPage();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Save advanced limits
  $("btn-save-limits").addEventListener("click", async () => {
    const num = (id) => {
      const n = Number($(id).value);
      return Number.isFinite(n) ? n : null;
    };
    try {
      await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          apify_actor_id: $("cfg-actor-id").value.trim() || null,
          apify_input_mode: $("cfg-input-mode").value,
          free_tier_max_monthly_usd: num("cfg-max-usd"),
          max_profiles_per_day: num("cfg-max-day"),
          brightdata_max_per_day: num("cfg-bd-max-day"),
          batch_size: num("cfg-batch-size"),
          account_max_profiles_per_day: num("cfg-acc-max-day"),
          account_delay_seconds: num("cfg-acc-delay"),
          account_headless: $("cfg-acc-headless").value === "true",
        }),
      });
      toast("Limites salvos!");
      loadOverview();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Drawer
  const closeDrawer = () => {
    $("drawer-backdrop").classList.remove("open");
    $("profile-drawer").classList.remove("open");
  };
  $("btn-close-drawer").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);

  // Import modal
  $("btn-open-import").addEventListener("click", () => $("modal-import").classList.add("open"));
  document.querySelectorAll("[data-close-modal]").forEach((b) =>
    b.addEventListener("click", () => $(b.dataset.closeModal).classList.remove("open"))
  );
  document.querySelectorAll(".modal-tab[data-mtab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".modal-tab[data-mtab]").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".mtab-pane").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      $(`mtab-${tab.dataset.mtab}`).classList.add("active");
    });
  });

  $("btn-submit-urls").addEventListener("click", async () => {
    const urls = $("input-urls-textarea").value.split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
    if (!urls.length) return toast("Cole ao menos 1 URL.", true);
    const res = await api("/api/queue/enqueue", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ urls, tags: $("input-urls-tags").value.trim() || null }),
    });
    toast(`+${res.added} URL(s) adicionada(s) na fila!`);
    $("input-urls-textarea").value = "";
    $("modal-import").classList.remove("open");
    loadOverview();
  });

  $("file-urls-input").addEventListener("change", (e) => {
    $("file-urls-label").textContent = e.target.files[0]?.name || "Clique para escolher arquivo .txt ou .csv";
  });
  $("file-profiles-input").addEventListener("change", (e) => {
    $("file-profiles-label").textContent = e.target.files[0]?.name || "Clique para escolher .json, .jsonl ou Connections.csv";
  });

  $("btn-upload-urls").addEventListener("click", async () => {
    const file = $("file-urls-input").files[0];
    if (!file) return toast("Escolha um arquivo .txt ou .csv.", true);
    const fd = new FormData();
    fd.append("file", file);
    const res = await api("/api/import/urls", { method: "POST", body: fd });
    toast(`+${res.added} URL(s) importada(s)!`);
    $("modal-import").classList.remove("open");
    loadOverview();
  });

  $("btn-upload-profiles").addEventListener("click", async () => {
    const file = $("file-profiles-input").files[0];
    if (!file) return toast("Escolha um arquivo .json, .jsonl ou .csv.", true);
    const fd = new FormData();
    fd.append("file", file);
    const res = await api("/api/import/profiles", { method: "POST", body: fd });
    toast(`${res.created} perfis criados, ${res.updated} atualizados!`);
    $("modal-import").classList.remove("open");
    loadOverview();
    if (state.activeTab === "profiles") loadProfiles();
  });

  // Search & Export
  ["filter-q", "filter-company", "filter-skill", "filter-location"].forEach((id) => {
    $(id).addEventListener("input", () => {
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(loadProfiles, 200);
    });
  });
  $("btn-clear-filters").addEventListener("click", () => {
    ["filter-q", "filter-company", "filter-skill", "filter-location"].forEach((id) => ($(id).value = ""));
    loadProfiles();
  });
  document.querySelectorAll("[data-export]").forEach((b) => {
    b.addEventListener("click", () => {
      const p = buildFilterParams();
      p.set("format", b.dataset.export);
      window.location.href = `/api/export?${p.toString()}`;
    });
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  await Promise.all([loadOverview(), loadCampaigns()]);
  pollLogs();
  setInterval(() => {
    pollLogs();
    if (state.activeTab === "collect") {
      loadOverview();
      loadCampaigns();
    }
  }, 3000);
});
