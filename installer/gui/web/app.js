(() => {
  const state = {
    meta: {},
    projectPath: "",
    selectedEnv: "",
    analysis: null,
    selectedModules: new Set(["eufi-core", "eufi-device-settings", "eufi-security", "eufi-wifi", "eufi-ap", "eufi-web-dashboard", "eufi-ota"]),
    moduleOptions: {},
    lastPlan: null,
    lastReport: null,
  };

  const $ = (id) => document.getElementById(id);

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, kind = "ok") {
    $("toastArea").innerHTML = `<div class="toast ${kind}">${esc(msg)}</div>`;
  }

  function switchTab(tabId) {
    document.querySelectorAll(".step-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabId);
    });
    document.querySelectorAll(".tab-view").forEach((v) => {
      v.classList.toggle("active", v.id === `tab-${tabId}`);
    });
  }

  function api() {
    if (!window.pywebview || !window.pywebview.api) {
      throw new Error("PyWebView bridge is not ready yet.");
    }
    return window.pywebview.api;
  }

  async function pickFolder() {
    const res = await api().select_project_folder();
    if (res.ok && res.path) {
      $("projectPathInput").value = res.path;
      await analyzeProject(res.path);
    }
  }

  async function loadSample() {
    if (!state.meta.sample_project) {
      toast("Projeto de exemplo não encontrado.", "warn");
      return;
    }
    $("projectPathInput").value = state.meta.sample_project;
    await analyzeProject(state.meta.sample_project);
  }

  async function analyzeProject(path, envName = "") {
    const target = (path || $("projectPathInput").value || "").trim();
    if (!target) {
      toast("Informe ou selecione a pasta de um projeto.", "warn");
      return;
    }
    state.projectPath = target;
    const res = await api().analyze_project(target, envName || null);
    if (!res.ok) {
      toast(`Erro ao analisar projeto: ${res.error}`, "err");
      return;
    }
    state.analysis = res;
    state.selectedEnv = res.project.selected_env || "";

    // Initialize saved module options
    for (const m of res.modules) {
      state.moduleOptions[m.id] = state.moduleOptions[m.id] || {};
      for (const opt of m.options || []) {
        if (state.moduleOptions[m.id][opt.key] === undefined) {
          state.moduleOptions[m.id][opt.key] =
            m.saved_options && m.saved_options[opt.key] !== undefined
              ? m.saved_options[opt.key]
              : opt.default;
        }
      }
    }

    renderOverview();
    renderModules();
    renderBackups();
    toast(`Projeto '${res.project.name}' analisado com sucesso.`, "ok");
  }

  function renderOverview() {
    const a = state.analysis;
    if (!a) return;
    $("emptyState").style.display = "none";
    $("projectOverviewContent").style.display = "block";

    const p = a.project;
    const d = a.diagnostics;
    $("projName").textContent = p.name;
    $("projPathDisplay").textContent = p.root_path;
    $("metaType").textContent = p.project_type.toUpperCase();
    $("metaPlatform").textContent = p.detected_platform || "—";
    $("metaBoard").textContent = `${p.detected_board || "—"} (${p.board_family})`;
    $("metaFramework").textContent = p.detected_framework || "—";
    $("metaInstalled").textContent = `${p.installed_modules.length} instalado(s)`;
    $("metaPioCli").textContent = d.capabilities.pio_cli_available ? "Disponível" : "Não encontrado";

    const cb = $("compatBadge");
    cb.className = `badge ${d.compatible ? "ok" : "err"}`;
    cb.textContent = d.compatible ? "Compatível" : "Incompatível";

    const envSel = $("envSelect");
    envSel.innerHTML = (p.environments || [])
      .map((e) => `<option value="${esc(e.name)}" ${e.name === p.selected_env ? "selected" : ""}>${esc(e.name)}</option>`)
      .join("") || `<option value="">(nenhum)</option>`;
    envSel.onchange = () => analyzeProject(state.projectPath, envSel.value);

    $("diagnosticsList").innerHTML = (d.items || []).map((item) => `
      <div class="diag-item ${esc(item.severity)}">
        <div class="diag-title">[${esc(item.severity.toUpperCase())}] ${esc(item.title)}</div>
        <div class="muted">${esc(item.message)}</div>
        ${item.recommendation ? `<div class="diag-rec">Recomendação: ${esc(item.recommendation)}</div>` : ""}
      </div>`).join("");
  }

  function renderModules() {
    const a = state.analysis;
    if (!a) return;
    const grid = $("modulesGrid");
    grid.innerHTML = a.modules.map((m) => {
      const checked = state.selectedModules.has(m.id);
      const optsHtml = (m.options || []).map((o) => {
        const cur = state.moduleOptions[m.id]?.[o.key] ?? o.default;
        if (o.option_type === "choice") {
          return `<div class="opt-row"><span title="${esc(o.description)}">${esc(o.label)}</span>
            <select data-opt-mod="${esc(m.id)}" data-opt-key="${esc(o.key)}">
              ${(o.choices || []).map((c) => `<option value="${esc(c)}" ${String(cur) === String(c) ? "selected" : ""}>${esc(c)}</option>`).join("")}
            </select></div>`;
        }
        return `<div class="opt-row"><span title="${esc(o.description)}">${esc(o.label)}</span>
          <input type="${o.option_type === "int" ? "number" : "text"}" data-opt-mod="${esc(m.id)}" data-opt-key="${esc(o.key)}" value="${esc(cur)}" /></div>`;
      }).join("");

      return `
        <div class="mod-card ${checked ? "selected" : ""}">
          <div class="mod-top">
            <div>
              <label class="checkbox-label">
                <input type="checkbox" data-mod-check="${esc(m.id)}" ${checked ? "checked" : ""} ${m.required ? "disabled" : ""} />
                <span class="mod-title">${esc(m.name)}</span>
              </label>
              <div class="muted" style="margin-top:3px"><code>${esc(m.id)}</code> · v${esc(m.version)}</div>
            </div>
            <div class="row">
              <span class="badge ${m.trust_level === "official" ? "info" : "warn"}">${esc(m.trust_level)}</span>
              ${m.installed ? `<span class="badge ok">Instalado</span>` : ""}
            </div>
          </div>
          <p class="muted">${esc(m.description)}</p>
          <div class="muted">Dependências: <code>${(m.dependencies.modules || []).join(", ") || "nenhuma"}</code></div>
          ${optsHtml ? `<div class="mod-opts">${optsHtml}</div>` : ""}
          ${m.installed ? `<div class="row" style="margin-top:auto"><button class="btn btn-danger" data-uninst="${esc(m.id)}">Desinstalar</button></div>` : ""}
        </div>`;
    }).join("");

    grid.querySelectorAll("input[data-mod-check]").forEach((cb) => {
      cb.onchange = () => {
        const id = cb.dataset.modCheck;
        if (cb.checked) state.selectedModules.add(id);
        else state.selectedModules.delete(id);
        renderModules();
      };
    });

    grid.querySelectorAll("[data-opt-mod]").forEach((el) => {
      el.onchange = () => {
        const mid = el.dataset.optMod;
        const key = el.dataset.optKey;
        const val = el.type === "number" ? Number(el.value) : el.value;
        state.moduleOptions[mid] = state.moduleOptions[mid] || {};
        state.moduleOptions[mid][key] = val;
      };
    });

    grid.querySelectorAll("button[data-uninst]").forEach((btn) => {
      btn.onclick = async () => {
        const mid = btn.dataset.uninst;
        if (!confirm(`Criar backup e desinstalar o módulo '${mid}'? Arquivos do usuário não serão removidos.`)) return;
        const res = await api().run_uninstall(state.projectPath, [mid], false);
        if (!res.ok) return toast(res.error, "err");
        state.lastReport = res.report;
        await analyzeProject(state.projectPath, state.selectedEnv);
        renderLastReport();
        switchTab("backups");
        toast(res.report.success ? `Módulo '${mid}' desinstalado com sucesso.` : res.report.errors.join("; "), res.report.success ? "ok" : "err");
      };
    });
  }

  async function generatePreview() {
    if (!state.projectPath) return toast("Analise um projeto primeiro.", "warn");
    const selected = Array.from(state.selectedModules);
    if (!selected.length) return toast("Selecione pelo menos um módulo.", "warn");
    const overwrite = $("chkOverwriteConflicts").checked;
    const res = await api().preview_install(
      state.projectPath,
      selected,
      state.moduleOptions,
      state.selectedEnv || null,
      overwrite
    );
    if (!res.ok) return toast(`Erro na prévia: ${res.error}`, "err");
    state.lastPlan = res.plan;
    renderPreview();
    switchTab("preview");
  }

  function renderPreview() {
    const plan = state.lastPlan;
    if (!plan) return;
    const s = plan.summary;
    $("previewSubtitle").textContent = `Módulos resolvidos (${plan.resolved_modules.length}): ${plan.resolved_modules.join(", ")}`;
    $("previewStats").innerHTML = `
      <span class="badge ok">Criar: ${s.create}</span>
      <span class="badge info">Atualizar: ${s.update}</span>
      <span class="badge info">Patch: ${s.patch}</span>
      <span class="badge">Ignorar (inalterados): ${s.skip}</span>
      <span class="badge ${s.conflicts ? "err" : "ok"}">Conflitos: ${s.conflicts}</span>
    `;

    $("previewWarnings").innerHTML = (plan.warnings || []).map((w) =>
      `<div class="toast warn">${esc(w)}</div>`
    ).join("");

    $("previewConflicts").innerHTML = (plan.conflicts || []).map((c) =>
      `<div class="toast err"><strong>Conflito em ${esc(c.path)}:</strong> ${esc(c.reason)} — ${esc(c.resolution_hint)}</div>`
    ).join("");

    $("previewActionsList").innerHTML = (plan.file_actions || []).map((a) => `
      <div class="action-row">
        <div class="action-head">
          <div><code>${esc(a.path)}</code> <span class="muted">(${esc(a.reason)})</span></div>
          <span class="badge ${a.action === "conflict" ? "err" : a.action === "skip" ? "" : "info"}">${esc(a.action.toUpperCase())}</span>
        </div>
        ${a.diff_preview ? `<pre class="code-block">${esc(a.diff_preview)}</pre>` : ""}
      </div>`).join("");

    $("btnConfirmInstall").disabled = !plan.can_proceed;
  }

  async function confirmInstall() {
    if (!state.projectPath) return;
    const btn = $("btnConfirmInstall");
    btn.disabled = true;
    btn.textContent = "Instalando...";
    try {
      const res = await api().run_install(
        state.projectPath,
        Array.from(state.selectedModules),
        state.moduleOptions,
        state.selectedEnv || null,
        $("chkOverwriteConflicts").checked,
        $("chkCompileTest").checked
      );
      if (!res.ok) return toast(`Erro: ${res.error}`, "err");
      state.lastReport = res.report;
      await analyzeProject(state.projectPath, state.selectedEnv);
      renderLastReport();
      switchTab("backups");
      toast(res.report.success ? "Instalação concluída com backup!" : "Instalação falhou — verifique o relatório.", res.report.success ? "ok" : "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Criar Backup & Instalar Módulos";
    }
  }

  function renderLastReport() {
    const r = state.lastReport;
    if (!r) return;
    $("lastReportCard").style.display = "block";
    const b = $("reportStatusBadge");
    b.className = `badge ${r.success ? "ok" : "err"}`;
    b.textContent = r.success ? `${r.operation.toUpperCase()} OK` : `${r.operation.toUpperCase()} FALHOU`;

    let html = `
      <div class="stats-row">
        <span class="badge info">Backup: ${esc(r.backup_id || "—")}</span>
        <span class="badge ok">Criados: ${r.created_files.length}</span>
        <span class="badge info">Atualizados: ${r.updated_files.length}</span>
        <span class="badge info">Patched: ${r.patched_files.length}</span>
        <span class="badge">Removidos: ${r.removed_files.length}</span>
        <span class="badge">Ignorados: ${r.skipped_files.length}</span>
      </div>`;
    if (r.errors?.length) {
      html += r.errors.map((e) => `<div class="toast err">${esc(e)}</div>`).join("");
    }
    if (r.warnings?.length) {
      html += r.warnings.map((w) => `<div class="toast warn">${esc(w)}</div>`).join("");
    }
    if (r.build_test) {
      const bt = r.build_test;
      html += `<div class="toast ${bt.success ? "ok" : "warn"}"><strong>Teste de compilação:</strong> ${bt.executed ? (bt.success ? "SUCESSO" : "FALHOU") : esc(bt.reason)}</div>`;
      if (bt.output) html += `<pre class="code-block">${esc(bt.output)}</pre>`;
    }
    $("reportDetails").innerHTML = html;
    if (r.integration_snippet) {
      $("snippetWrap").style.display = "block";
      $("integrationSnippet").textContent = r.integration_snippet;
    } else {
      $("snippetWrap").style.display = "none";
    }
  }

  function renderBackups() {
    const a = state.analysis;
    const list = $("backupsList");
    if (!a || !a.backups.length) {
      list.innerHTML = `<p class="muted">Nenhum backup criado ainda para este projeto.</p>`;
      return;
    }
    list.innerHTML = a.backups.map((bk) => `
      <div class="backup-row">
        <div>
          <strong>${esc(bk.backup_id)}</strong>
          <div class="muted">${esc(bk.created_at)} · Motivo: ${esc(bk.reason)} · ${bk.file_count} arquivos (${Math.round(bk.size_bytes / 1024)} KB)</div>
        </div>
        <button class="btn btn-secondary" data-restore="${esc(bk.backup_id)}">Restaurar</button>
      </div>`).join("");

    list.querySelectorAll("button[data-restore]").forEach((btn) => {
      btn.onclick = async () => {
        const bid = btn.dataset.restore;
        if (!confirm(`Restaurar o projeto exatamente para o estado do backup '${bid}'?`)) return;
        const res = await api().restore_project_backup(state.projectPath, bid);
        if (!res.ok) return toast(`Falha na restauração: ${res.error}`, "err");
        await analyzeProject(state.projectPath, state.selectedEnv);
        toast(`Backup '${bid}' restaurado com sucesso.`, "ok");
      };
    });
  }

  // Wire UI events
  document.querySelectorAll(".step-btn").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });
  $("btnBrowse").onclick = pickFolder;
  $("btnEmptyBrowse").onclick = pickFolder;
  $("btnLoadSample").onclick = loadSample;
  $("btnEmptySample").onclick = loadSample;
  $("btnAnalyze").onclick = () => analyzeProject();
  $("btnGoModules").onclick = () => switchTab("modules");
  $("btnSelectRecommended").onclick = () => {
    if (!state.analysis) return;
    state.selectedModules = new Set(state.analysis.modules.map((m) => m.id));
    renderModules();
  };
  $("btnGeneratePreview").onclick = generatePreview;
  $("btnRefreshPreview").onclick = generatePreview;
  $("chkOverwriteConflicts").onchange = generatePreview;
  $("btnConfirmInstall").onclick = confirmInstall;
  $("btnRefreshBackups").onclick = () => analyzeProject(state.projectPath, state.selectedEnv);

  window.addEventListener("pywebviewready", async () => {
    try {
      state.meta = await api().get_app_meta();
      $("versionLabel").textContent = `v${state.meta.version} · ESP32 Arduino / PlatformIO`;
      if (state.meta.initial_project) {
        $("projectPathInput").value = state.meta.initial_project;
        await analyzeProject(state.meta.initial_project);
      }
    } catch (e) {
      toast(`Falha na inicialização: ${e.message}`, "err");
    }
  });
})();
