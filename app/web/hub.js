/* Leads Hub: empresas do Maps, coleta e clientes, no shell do painel.
   IIFE para não colidir com os nomes globais do app.js do LinkedIn. */
(() => {
  const el = (id) => document.getElementById(id);
  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const msg = (id, text, kind) => {
    const node = el(id);
    if (!node) return;
    node.textContent = text || "";
    node.className = "hub-msg" + (kind ? " " + kind : "");
  };

  async function call(method, path, body) {
    const response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
    });
    if (response.status === 401) {
      showLogin();
      throw new Error("Faça login para continuar.");
    }
    if (!response.ok) {
      let detail = `Erro ${response.status}`;
      try { detail = (await response.json()).detail || detail; } catch (e) {}
      throw new Error(detail);
    }
    return response.status === 204 ? null : response.json();
  }

  function showLogin() { el("hub-login").hidden = false; }
  function hideLogin() { el("hub-login").hidden = true; }

  /* ---------- Empresas ---------- */
  const companies = { offset: 0, limit: 50, total: 0 };

  function companyParams() {
    const params = new URLSearchParams();
    const q = el("hub-q").value.trim();
    const category = el("hub-category").value.trim();
    if (q) params.set("q", q);
    if (category) params.set("category", category);
    if (el("hub-has-email").checked) params.set("has_email", "true");
    if (el("hub-has-phone").checked) params.set("has_phone", "true");
    return params;
  }

  function host(url) {
    try { return new URL(url).host.replace(/^www\./, ""); } catch (e) { return url; }
  }

  async function loadCompanies() {
    const params = companyParams();
    params.set("limit", companies.limit);
    params.set("offset", companies.offset);
    try {
      const data = await call("GET", "/api/companies?" + params.toString());
      companies.total = data.total;
      const body = el("hub-companies-body");
      body.replaceChildren();
      if (!data.items.length) {
        body.innerHTML = '<tr><td colspan="7" class="hub-empty">Nenhuma empresa encontrada.</td></tr>';
      }
      for (const row of data.items) {
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td><strong>${esc(row.name)}</strong></td>
          <td>${esc(row.category)}</td>
          <td>${esc(row.phone)}</td>
          <td>${esc(row.emails)}</td>
          <td>${row.website ? `<a href="${esc(row.website)}" target="_blank" rel="noopener noreferrer">${esc(host(row.website))}</a>` : ""}</td>
          <td>${row.rating ? esc(row.rating) : ""}${row.review_count ? ` <span class="hub-dim">(${row.review_count})</span>` : ""}</td>
          <td class="hub-wrap">${esc(row.address)}</td>`;
        body.appendChild(tr);
      }
      const from = companies.total ? companies.offset + 1 : 0;
      const to = Math.min(companies.offset + companies.limit, companies.total);
      el("hub-page-info").textContent = `${from}–${to} de ${companies.total}`;
      el("hub-companies-count").textContent = `${companies.total} empresas`;
      el("hub-prev").disabled = companies.offset === 0;
      el("hub-next").disabled = to >= companies.total;
    } catch (e) {
      msg("hub-companies-msg", e.message, "bad");
    }
  }

  async function downloadFile(url, msgId) {
    msg(msgId, "Gerando arquivo...");
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) {
        let detail = `Erro ${response.status}`;
        try { detail = (await response.json()).detail || detail; } catch (e) {}
        throw new Error(detail);
      }
      const blob = await response.blob();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = (response.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || "leads.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();
      msg(msgId, "Download iniciado.", "ok");
    } catch (e) {
      msg(msgId, e.message, "bad");
    }
  }

  function peopleParams() {
    const params = new URLSearchParams();
    const q = (el("filter-q")?.value || "").trim();
    const company = (el("filter-company")?.value || "").trim();
    const location = (el("filter-location")?.value || "").trim();
    const skill = (el("filter-skill")?.value || "").trim();
    if (q) params.set("q", q);
    if (company) params.set("company", company);
    if (location) params.set("location", location);
    if (skill) params.set("skill", skill);
    return params;
  }

  /* ---------- Coleta Maps ---------- */
  const JOB_LABELS = { pending: "aguardando", working: "em andamento", ok: "concluída", failed: "falhou" };

  async function loadJobs() {
    try {
      const data = await call("GET", "/api/collect/maps/jobs");
      const body = el("hub-jobs-body");
      body.replaceChildren();
      if (!data.engine) {
        body.innerHTML = '<tr><td colspan="5" class="hub-empty">Motor do Maps parado: python services/maps/scripts/engine.py start</td></tr>';
        return;
      }
      if (!data.jobs.length) {
        body.innerHTML = '<tr><td colspan="5" class="hub-empty">Nenhuma coleta ainda.</td></tr>';
        return;
      }
      for (const job of data.jobs) {
        const tr = document.createElement("tr");
        const when = job.date ? new Date(job.date) : null;
        const kind = job.status === "ok" ? "ok" : job.status === "failed" ? "bad" : "warn";
        tr.innerHTML = `
          <td>${esc(job.name)}</td>
          <td><span class="hub-pill ${kind}">${JOB_LABELS[job.status] || esc(job.status)}</span></td>
          <td>${job.places || 0}</td>
          <td>${when && !isNaN(when) ? when.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : ""}</td>
          <td class="hub-wrap">${esc(job.error)}</td>`;
        body.appendChild(tr);
      }
    } catch (e) {
      msg("hub-jobs-msg", e.message, "bad");
    }
  }

  /* ---------- Clientes ---------- */
  async function loadClients() {
    try {
      const data = await call("GET", "/api/admin/clients");
      const body = el("hub-clients-body");
      body.replaceChildren();
      if (!data.items.length) {
        body.innerHTML = '<tr><td colspan="5" class="hub-empty">Nenhum cliente ainda.</td></tr>';
        return;
      }
      for (const row of data.items) {
        const tr = document.createElement("tr");
        const label = row.active ? "ativo" : row.status === "blocked" ? "bloqueado" : "expirado";
        tr.innerHTML = `
          <td><strong>${esc(row.name)}</strong></td>
          <td>${esc(row.emails.join(", "))}</td>
          <td>${esc(row.expires_at || "—")}</td>
          <td><span class="hub-pill ${row.active ? "ok" : "bad"}">${label}</span></td>
          <td class="hub-actions">
            <button class="btn btn-ghost btn-sm" data-extend="${row.id}">+30 dias</button>
            <button class="btn btn-ghost btn-sm" data-toggle="${row.id}" data-blocked="${row.status === "blocked" ? 1 : 0}">${row.status === "blocked" ? "Desbloquear" : "Bloquear"}</button>
          </td>`;
        body.appendChild(tr);
      }
      body.querySelectorAll("[data-extend]").forEach((button) =>
        button.addEventListener("click", async () => {
          await call("POST", `/api/admin/clients/${button.dataset.extend}/extend`, { days: 30 });
          loadClients();
        })
      );
      body.querySelectorAll("[data-toggle]").forEach((button) =>
        button.addEventListener("click", async () => {
          await call("POST", `/api/admin/clients/${button.dataset.toggle}/status`, { blocked: button.dataset.blocked !== "1" });
          loadClients();
        })
      );
    } catch (e) {
      msg("hub-clients-msg", e.message, "bad");
    }
  }

  /* ---------- Boot ---------- */
  async function boot() {
    let user = null;
    try {
      const response = await fetch("/api/me", { credentials: "same-origin" });
      if (response.ok) user = await response.json();
    } catch (e) {}
    if (!user) { showLogin(); return; }
    hideLogin();
    if (user.role !== "admin") document.querySelectorAll(".hub-admin").forEach((node) => (node.hidden = true));
    const badge = el("nav-companies-count");
    if (badge && user.totals) badge.textContent = user.totals.companies ?? 0;
    loadCompanies();
  }

  el("hub-login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    msg("hub-login-msg", "");
    try {
      await call("POST", "/api/login", { email: el("hub-email").value, password: el("hub-password").value });
      location.reload();
    } catch (e) {
      msg("hub-login-msg", e.message, "bad");
    }
  });

  const debounce = (fn) => {
    let timer = 0;
    return () => { clearTimeout(timer); timer = setTimeout(fn, 250); };
  };
  el("hub-q").addEventListener("input", debounce(() => { companies.offset = 0; loadCompanies(); }));
  el("hub-category").addEventListener("input", debounce(() => { companies.offset = 0; loadCompanies(); }));
  el("hub-has-email").addEventListener("change", () => { companies.offset = 0; loadCompanies(); });
  el("hub-has-phone").addEventListener("change", () => { companies.offset = 0; loadCompanies(); });
  el("hub-prev").addEventListener("click", () => { companies.offset = Math.max(0, companies.offset - companies.limit); loadCompanies(); });
  el("hub-next").addEventListener("click", () => { companies.offset += companies.limit; loadCompanies(); });
  el("hub-export-companies").addEventListener("click", () =>
    downloadFile("/api/companies/export.xlsx?" + companyParams().toString(), "hub-companies-msg")
  );
  el("hub-export-companies-csv").addEventListener("click", () =>
    downloadFile("/api/companies/export.csv?" + companyParams().toString(), "hub-companies-msg")
  );
  el("hub-export-people").addEventListener("click", () =>
    downloadFile("/api/people/export.xlsx?" + peopleParams().toString(), "hub-people-msg")
  );
  el("hub-export-people-csv").addEventListener("click", () =>
    downloadFile("/api/people/export.csv?" + peopleParams().toString(), "hub-people-msg")
  );

  el("hub-col-start").addEventListener("click", async () => {
    msg("hub-jobs-msg", "Criando coleta...");
    try {
      await call("POST", "/api/collect/maps/jobs", {
        what: el("hub-col-what").value,
        where: el("hub-col-where").value,
        depth: Number(el("hub-col-depth").value) || 5,
      });
      msg("hub-jobs-msg", "Coleta iniciada. O resultado aparece aqui quando terminar.", "ok");
      loadJobs();
    } catch (e) {
      msg("hub-jobs-msg", e.message, "bad");
    }
  });
  el("hub-jobs-refresh").addEventListener("click", loadJobs);
  el("hub-import-maps").addEventListener("click", async () => {
    try {
      const totals = await call("POST", "/api/admin/import-maps");
      msg("hub-jobs-msg", `importados: ${totals.new} novos, ${totals.updated} atualizados (${totals.files} arquivos)`, "ok");
      loadCompanies();
    } catch (e) {
      msg("hub-jobs-msg", e.message, "bad");
    }
  });

  el("hub-c-create").addEventListener("click", async () => {
    msg("hub-clients-msg", "");
    try {
      await call("POST", "/api/admin/clients", {
        name: el("hub-c-name").value,
        email: el("hub-c-email").value,
        password: el("hub-c-password").value,
        days: Number(el("hub-c-days").value) || 30,
      });
      msg("hub-clients-msg", "Cliente criado.", "ok");
      loadClients();
      loadCompanies();
    } catch (e) {
      msg("hub-clients-msg", e.message, "bad");
    }
  });

  document.querySelectorAll('.nav-item[data-tab="companies"]').forEach((b) => b.addEventListener("click", loadCompanies));
  document.querySelectorAll('.nav-item[data-tab="mapscollect"]').forEach((b) => b.addEventListener("click", loadJobs));
  document.querySelectorAll('.nav-item[data-tab="clients"]').forEach((b) => b.addEventListener("click", loadClients));

  boot();
})();
