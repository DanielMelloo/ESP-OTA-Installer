(() => {
  const state = {
    meta: {},
    projectPath: "",
    selectedEnv: "",
    analysis: null,
    selectedModules: new Set([
      "eufi-core",
      "eufi-device-settings",
      "eufi-security",
      "eufi-wifi",
      "eufi-ap",
      "eufi-web-dashboard",
      "eufi-ota",
    ]),
    moduleOptions: {},
    lastPlan: null,
    lastReport: null,
    devices: [],
    selectedPort: "",
    pioSeq: 0,
    pioTimer: null,
    pioLastAction: "",
    installTimer: null,
    installLogSeq: 0,
    serialSeq: 0,
    serialConnected: false,
    serialTimer: null,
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

  function renderStructuredErrorHtml(info, fallbackMsg = "Operação falhou.") {
    if (!info || typeof info !== "object") {
      return `<div class="toast err">${esc(fallbackMsg)}</div>`;
    }
    const code = info.code ? `<strong>[${esc(info.code)}]</strong> ` : "";
    const msg = esc(info.message || fallbackMsg);
    const cause = info.probable_cause
      ? `<div class="muted" style="margin-top:4px;">Causa provável: ${esc(info.probable_cause)}</div>`
      : "";
    const action = info.suggested_action
      ? `<div style="margin-top:4px;"><strong>Próximo passo:</strong> ${esc(info.suggested_action)}</div>`
      : "";
    const refs = [info.operation_id && `op=${info.operation_id}`, info.diagnostic_id && `diag=${info.diagnostic_id}`]
      .filter(Boolean)
      .join(" · ");
    const details =
      info.details || refs
        ? `<details style="margin-top:6px;"><summary class="muted" style="cursor:pointer;">Detalhes técnicos${refs ? ` (${esc(refs)})` : ""}</summary><pre class="code-block" style="margin-top:4px;">${esc(info.details || refs)}</pre></details>`
        : "";
    return `<div class="toast err">${code}${msg}${cause}${action}${details}</div>`;
  }

  function showError(res, fallbackMsg = "Operação falhou.") {
    if (res && typeof res === "object" && res.error_info) {
      $("toastArea").innerHTML = renderStructuredErrorHtml(res.error_info, res.error || fallbackMsg);
      return;
    }
    const text = (res && typeof res === "object" ? res.error : res) || fallbackMsg;
    toast(text, "err");
  }

  async function copyText(text, btnEl = null) {
    const payload = String(text ?? "");
    let copied = false;
    try {
      if (window.pywebview?.api?.copy_to_clipboard) {
        const res = await api().copy_to_clipboard(payload);
        copied = Boolean(res?.ok);
      }
    } catch (_) {}
    if (!copied && navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(payload);
        copied = true;
      } catch (_) {}
    }
    if (!copied) {
      const ta = document.createElement("textarea");
      ta.value = payload;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      copied = document.execCommand("copy");
      document.body.removeChild(ta);
    }
    if (btnEl && copied) {
      const prev = btnEl.dataset.origLabel || btnEl.textContent;
      btnEl.dataset.origLabel = prev;
      btnEl.textContent = "Copiado ✓";
      btnEl.classList.add("copied");
      clearTimeout(btnEl._copyTimer);
      btnEl._copyTimer = setTimeout(() => {
        btnEl.textContent = prev;
        btnEl.classList.remove("copied");
      }, 1500);
    }
    if (!copied) {
      toast("Não foi possível copiar para a área de transferência.", "warn");
    }
  }

  function switchTab(tabId) {
    document.querySelectorAll(".step-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabId);
    });
    document.querySelectorAll(".tab-view").forEach((v) => {
      v.classList.toggle("active", v.id === `tab-${tabId}`);
    });
    if (tabId === "device") {
      refreshDevices();
    }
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

    // If project already has EUFI modules, pre-select installed modules so user clearly sees what is new to add.
    // On fresh projects, pre-select standard suite while keeping opt-in NAT Router unchecked by default (PRD §7).
    const installedIds = res.modules.filter((m) => m.installed).map((m) => m.id);
    if (installedIds.length > 0) {
      state.selectedModules = new Set(installedIds);
    } else {
      state.selectedModules = new Set(
        res.modules.filter((m) => m.id !== "eufi-nat-router").map((m) => m.id)
      );
    }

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
    $("flashProjectHint").textContent = `Projeto ativo: ${res.project.name} (${res.project.selected_env || "default"})`;
    toast(`Projeto '${res.project.name}' analisado com sucesso.`, "ok");
  }

  function renderIncompleteOpsBanner() {
    const host = $("incompleteOpsBanner");
    if (!host) return;
    const ops = state.analysis?.incomplete_operations || [];
    if (!ops.length) {
      host.innerHTML = "";
      return;
    }
    const op = ops[0];
    const bkBtn = op.backup_id
      ? `<button type="button" class="btn btn-primary" id="btnRecoverIncompleteBackup">Restaurar Backup (${esc(op.backup_id)})</button>`
      : "";
    host.innerHTML = `
      <div class="toast warn" style="margin-bottom:12px;">
        <strong>Operação anterior interrompida detectada (${ops.length})</strong>
        <div style="margin-top:4px;">Operação <code>${esc(op.operation_id)}</code> (${esc(op.operation)}) parou na etapa <strong>${esc(op.stage)}</strong>.</div>
        <div class="row" style="margin-top:8px;">
          ${bkBtn}
          <button type="button" class="btn btn-secondary" id="btnDismissIncompleteOp">Marcar como Resolvida</button>
        </div>
      </div>`;
    if ($("btnRecoverIncompleteBackup") && op.backup_id) {
      $("btnRecoverIncompleteBackup").onclick = async () => {
        if (!confirm(`Restaurar o backup '${op.backup_id}' e marcar a operação interrompida como resolvida?`)) return;
        const r = await api().restore_project_backup(state.projectPath, op.backup_id);
        if (!r.ok) return showError(r, "Falha ao restaurar backup.");
        await api().resolve_incomplete_operation(state.projectPath, op.operation_id, "rolled_back");
        await analyzeProject(state.projectPath, state.selectedEnv);
        toast(`Backup '${op.backup_id}' restaurado e operação marcada como resolvida.`, "ok");
      };
    }
    if ($("btnDismissIncompleteOp")) {
      $("btnDismissIncompleteOp").onclick = async () => {
        const r = await api().resolve_incomplete_operation(state.projectPath, op.operation_id, "abandoned");
        if (!r.ok) return showError(r, "Falha ao marcar operação como resolvida.");
        await analyzeProject(state.projectPath, state.selectedEnv);
        toast("Operação interrompida marcada como resolvida.", "ok");
      };
    }
  }

  async function runDoctorCheck() {
    const box = $("doctorResultBox");
    if (!box) return;
    box.style.display = "block";
    box.innerHTML = `<div class="toast info">Executando verificação de saúde (EUFI Doctor)...</div>`;
    const res = await api().run_health_check(state.projectPath || null);
    if (!res.ok) {
      box.style.display = "none";
      return showError(res, "Falha ao executar Health Check.");
    }
    const rep = res.report;
    const rows = (rep.checks || [])
      .map(
        (c) =>
          `<div class="diag-item ${c.status === "error" ? "err" : c.status === "warning" ? "warn" : c.status === "ok" ? "ok" : "info"}">
            <span class="badge ${c.status === "error" ? "err" : c.status === "warning" ? "warn" : c.status === "ok" ? "ok" : "info"}">${esc(c.status.toUpperCase())}</span>
            <div><strong>${esc(c.name)}:</strong> ${esc(c.message)}${c.recommendation ? `<div class="muted">→ ${esc(c.recommendation)}</div>` : ""}</div>
          </div>`
      )
      .join("");
    box.innerHTML = `
      <div class="toast ${rep.healthy ? "ok" : "warn"}" style="margin-bottom:8px;">
        <strong>EUFI Doctor: ${rep.healthy ? "SAUDÁVEL" : "ATENÇÃO NECESSÁRIA"}</strong>
      </div>
      ${rows}`;
  }

  function renderOverview() {
    const a = state.analysis;
    if (!a) return;
    $("emptyState").style.display = "none";
    $("projectOverviewContent").style.display = "block";

    const p = a.project;
    const d = a.diagnostics;
    $("projName").textContent = p.name;
    renderIncompleteOpsBanner();
    $("projPathDisplay").textContent = p.root_path;
    $("metaType").textContent = p.project_type.toUpperCase();
    $("metaPlatform").textContent = p.detected_platform || "—";
    const confMap = { high: "alta", low: "baixa", none: "desconhecida" };
    const confLabel = confMap[p.board_detection_confidence] || "";
    const srcLabel = p.board_detection_source ? ` · ${p.board_detection_source}` : "";
    $("metaBoard").textContent = `${p.detected_board || "—"} (${p.board_family}${confLabel ? ` · conf. ${confLabel}${srcLabel}` : ""})`;
    $("metaFramework").textContent = p.detected_framework || "—";
    $("metaInstalled").textContent = `${p.installed_modules.length} instalado(s)`;
    $("metaPioCli").textContent = d.capabilities.pio_cli_available ? "Disponível" : "Não encontrado";

    const cb = $("compatBadge");
    cb.className = `badge ${d.compatible ? "ok" : "err"}`;
    cb.textContent = d.compatible ? "Compatível" : "Incompatível";

    const envSel = $("envSelect");
    envSel.innerHTML =
      (p.environments || [])
        .map(
          (e) =>
            `<option value="${esc(e.name)}" ${e.name === p.selected_env ? "selected" : ""}>${esc(e.name)}</option>`
        )
        .join("") || `<option value="">(nenhum)</option>`;
    envSel.onchange = () => analyzeProject(state.projectPath, envSel.value);

    $("diagnosticsList").innerHTML = (d.items || [])
      .map(
        (item) => `
      <div class="diag-item ${esc(item.severity)}">
        <div class="diag-title">[${esc(item.severity.toUpperCase())}] ${esc(item.title)}</div>
        <div class="muted">${esc(item.message)}</div>
        ${item.recommendation ? `<div class="diag-rec">Recomendação: ${esc(item.recommendation)}</div>` : ""}
      </div>`
      )
      .join("");
  }

  function renderModules() {
    const a = state.analysis;
    if (!a) return;
    const installedSet = new Set(a.modules.filter((m) => m.installed).map((m) => m.id));
    const newlySelected = Array.from(state.selectedModules).filter((id) => !installedSet.has(id));

    $("modulesSummaryPills").innerHTML = `
      <span class="badge ok">Já instalados: ${installedSet.size}</span>
      <span class="badge info">Novos a adicionar: ${newlySelected.length}</span>
      <span class="badge">Disponíveis no catálogo: ${a.modules.length}</span>
    `;
    if (installedSet.size > 0) {
      $("btnGeneratePreview").textContent =
        newlySelected.length > 0
          ? `Gerar Prévia (+${newlySelected.length} novo${newlySelected.length > 1 ? "s" : ""}) →`
          : "Revalidar / Atualizar Opções →";
    } else {
      $("btnGeneratePreview").textContent = "Gerar Prévia de Alterações →";
    }

    const grid = $("modulesGrid");
    grid.innerHTML = a.modules
      .map((m) => {
        const checked = state.selectedModules.has(m.id) || m.installed;
        const lockedCheck = m.required || m.installed;
        const optsHtml = (m.options || [])
          .map((o) => {
            const cur = state.moduleOptions[m.id]?.[o.key] ?? o.default;
            if (o.option_type === "bool") {
              return `<div class="opt-row"><span title="${esc(o.description)}">${esc(o.label)}</span>
            <input type="checkbox" style="width:auto" data-opt-mod="${esc(m.id)}" data-opt-key="${esc(o.key)}" ${cur ? "checked" : ""} /></div>`;
            }
            if (o.option_type === "choice") {
              return `<div class="opt-row"><span title="${esc(o.description)}">${esc(o.label)}</span>
            <select data-opt-mod="${esc(m.id)}" data-opt-key="${esc(o.key)}">
              ${(o.choices || [])
                .map(
                  (c) =>
                    `<option value="${esc(c)}" ${String(cur) === String(c) ? "selected" : ""}>${esc(c)}</option>`
                )
                .join("")}
            </select></div>`;
            }
            return `<div class="opt-row"><span title="${esc(o.description)}">${esc(o.label)}</span>
          <div class="opt-input-wrap">
            <input type="${o.option_type === "int" ? "number" : "text"}" data-opt-mod="${esc(m.id)}" data-opt-key="${esc(o.key)}" value="${esc(cur)}" />
            <button type="button" class="btn-copy-mini" data-copy-opt-mod="${esc(m.id)}" data-copy-opt-key="${esc(o.key)}" title="Copiar valor">Copiar</button>
          </div></div>`;
          })
          .join("");

        return `
        <div class="mod-card ${checked ? "selected" : ""}">
          <div class="mod-top">
            <div>
              <label class="checkbox-label" title="${m.installed ? "Módulo já instalado — use Desinstalar para remover" : ""}">
                <input type="checkbox" data-mod-check="${esc(m.id)}" ${checked ? "checked" : ""} ${lockedCheck ? "disabled" : ""} />
                <span class="mod-title">${esc(m.name)}</span>
              </label>
              <div class="muted" style="margin-top:3px"><code>${esc(m.id)}</code> · v${esc(m.version)}</div>
            </div>
            <div class="row">
              <span class="badge ${m.trust_level === "official" ? "info" : "warn"}">${esc(m.trust_level)}</span>
              ${m.installed ? `<span class="badge ok">Já instalado</span>` : (checked ? `<span class="badge info">Adicionar</span>` : "")}
            </div>
          </div>
          <p class="muted">${esc(m.description)}</p>
          <div class="muted">Dependências: <code>${(m.dependencies.modules || []).join(", ") || "nenhuma"}</code></div>
          ${optsHtml ? `<div class="mod-opts">${optsHtml}</div>` : ""}
          ${m.installed ? `<div class="row" style="margin-top:auto"><button class="btn btn-danger" data-uninst="${esc(m.id)}">Desinstalar</button></div>` : ""}
        </div>`;
      })
      .join("");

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
        const val =
          el.type === "checkbox"
            ? el.checked
            : el.type === "number"
              ? Number(el.value)
              : el.value;
        state.moduleOptions[mid] = state.moduleOptions[mid] || {};
        state.moduleOptions[mid][key] = val;
      };
    });

    grid.querySelectorAll("button[data-copy-opt-mod]").forEach((btn) => {
      btn.onclick = () => {
        const mid = btn.dataset.copyOptMod;
        const key = btn.dataset.copyOptKey;
        const inp = grid.querySelector(`input[data-opt-mod="${CSS.escape(mid)}"][data-opt-key="${CSS.escape(key)}"]`);
        copyText(inp ? inp.value : "", btn);
      };
    });

    grid.querySelectorAll("button[data-uninst]").forEach((btn) => {
      btn.onclick = async () => {
        const mid = btn.dataset.uninst;
        if (
          !confirm(
            `Criar backup e desinstalar o módulo '${mid}'? Seu código próprio será preservado.`
          )
        )
          return;
        const res = await api().run_uninstall(state.projectPath, [mid], false);
        if (!res.ok) return toast(res.error, "err");
        state.lastReport = res.report;
        await analyzeProject(state.projectPath, state.selectedEnv);
        renderLastReport();
        switchTab("backups");
        toast(
          res.report.success
            ? `Módulo '${mid}' desinstalado com sucesso.`
            : res.report.errors.join("; "),
          res.report.success ? "ok" : "err"
        );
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
      <span class="badge info">Patch automático: ${s.patch}</span>
      <span class="badge">Ignorar (inalterados): ${s.skip}</span>
      <span class="badge ${s.conflicts ? "err" : "ok"}">Conflitos: ${s.conflicts}</span>
    `;

    $("previewWarnings").innerHTML = (plan.warnings || [])
      .map((w) => `<div class="toast warn">${esc(w)}</div>`)
      .join("");

    $("previewConflicts").innerHTML = (plan.conflicts || [])
      .map(
        (c) =>
          `<div class="toast err"><strong>Conflito em ${esc(c.path)}:</strong> ${esc(c.reason)} — ${esc(c.resolution_hint)}</div>`
      )
      .join("");

    $("previewActionsList").innerHTML = (plan.file_actions || [])
      .map(
        (a, idx) => `
      <div class="action-row">
        <div class="action-head">
          <div><code>${esc(a.path)}</code> <span class="muted">(${esc(a.reason)})</span></div>
          <span class="badge ${a.action === "conflict" ? "err" : a.action === "skip" ? "" : "info"}">${esc(a.action.toUpperCase())}</span>
        </div>
        ${
          a.diff_preview
            ? `<div class="copyable-box"><div class="box-toolbar"><span class="box-label">Diff: ${esc(a.path)}</span><button type="button" class="btn-copy-top" data-copy-diff="${idx}">Copiar</button></div><pre class="code-block" id="diffBox-${idx}">${esc(a.diff_preview)}</pre></div>`
            : ""
        }
      </div>`
      )
      .join("");

    $("previewActionsList")
      .querySelectorAll("button[data-copy-diff]")
      .forEach((btn) => {
        btn.onclick = () => {
          const box = $(`diffBox-${btn.dataset.copyDiff}`);
          copyText(box ? box.textContent : "", btn);
        };
      });

    $("btnConfirmInstall").disabled = !plan.can_proceed;
  }

  function formatElapsed(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const mm = String(Math.floor(s / 60)).padStart(2, "0");
    const ss = String(s % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function updateInstallProgress(pct, stage, status = "active") {
    const box = $("installProgressBox");
    box.style.display = "block";
    $("installProgressStage").textContent = stage || "Instalando...";
    $("installProgressPct").textContent = `${Math.round(pct || 0)}%`;
    const fill = $("installProgressFill");
    fill.style.width = `${Math.max(3, Math.min(100, Number(pct) || 0))}%`;
    fill.className = `progress-fill ${status}`;
  }

  function updatePioProgress(pct, stage, elapsedSec, status = "active") {
    const box = $("pioProgressBox");
    box.style.display = "block";
    $("pioProgressStage").textContent = stage || "Executando...";
    $("pioProgressPct").textContent = `${Math.round(pct || 0)}%`;
    $("pioProgressElapsed").textContent = formatElapsed(elapsedSec);
    const fill = $("pioProgressFill");
    fill.style.width = `${Math.max(3, Math.min(100, Number(pct) || 0))}%`;
    fill.className = `progress-fill ${status}`;
  }

  async function confirmInstall() {
    if (!state.projectPath) return;
    const btn = $("btnConfirmInstall");
    btn.disabled = true;
    btn.textContent = "Instalando...";
    updateInstallProgress(5, "Iniciando instalação...", "active");
    state.installLogSeq = 0;
    $("installLogConsole").textContent = "";
    if ($("chkCompileTest").checked) {
      $("installLogBox").style.display = "block";
      $("btnToggleInstallLog").textContent = "Ocultar log ▴";
    }

    const startRes = await api().start_install_async(
      state.projectPath,
      Array.from(state.selectedModules),
      state.moduleOptions,
      state.selectedEnv || null,
      $("chkOverwriteConflicts").checked,
      $("chkCompileTest").checked,
      state.lastPlan?.plan_fingerprint || null
    );
    if (!startRes.ok) {
      btn.disabled = false;
      btn.textContent = "Criar Backup & Instalar Módulos";
      updateInstallProgress(0, startRes.error, "err");
      return showError(startRes, "Erro ao iniciar instalação.");
    }

    if (state.installTimer) clearInterval(state.installTimer);
    state.installTimer = setInterval(async () => {
      const st = await api().poll_install_progress(state.installLogSeq);
      if (!st.ok) return;
      if (st.log_lines && st.log_lines.length) {
        const el = $("installLogConsole");
        el.textContent += (el.textContent ? "\n" : "") + st.log_lines.join("\n");
        el.scrollTop = el.scrollHeight;
        state.installLogSeq = st.log_seq;
      }
      $("btnCancelInstallBuild").style.display =
        st.running && st.progress >= 84 ? "inline-block" : "none";
      if (st.running) {
        updateInstallProgress(st.progress, st.stage, "active");
        return;
      }
      clearInterval(state.installTimer);
      state.installTimer = null;
      btn.disabled = false;
      btn.textContent = "Criar Backup & Instalar Módulos";

      if (st.error) {
        updateInstallProgress(st.progress || 100, st.error, "err");
        return showError(st, "Erro durante a instalação.");
      }
      if (st.result) {
        state.lastReport = st.result;
        updateInstallProgress(
          st.result.success ? 100 : st.progress,
          st.stage,
          st.result.success ? "ok" : "err"
        );
        await analyzeProject(state.projectPath, state.selectedEnv);
        renderLastReport();
        switchTab("backups");
        toast(
          st.result.success
            ? "Instalação concluída (backup criado e main.cpp integrado automaticamente)!"
            : "Instalação falhou — verifique o relatório.",
          st.result.success ? "ok" : "err"
        );
      }
    }, 180);
  }

  function renderLastReport() {
    const r = state.lastReport;
    if (!r) return;
    $("lastReportCard").style.display = "block";
    const b = $("reportStatusBadge");
    b.className = `badge ${r.success ? "ok" : "err"}`;
    b.textContent = r.success
      ? `${r.operation.toUpperCase()} OK`
      : `${r.operation.toUpperCase()} FALHOU`;

    let html = `
      <div class="stats-row">
        <span class="badge info">Backup: ${esc(r.backup_id || "—")}</span>
        <span class="badge ok">Criados: ${r.created_files.length}</span>
        <span class="badge info">Atualizados: ${r.updated_files.length}</span>
        <span class="badge info">Patched: ${r.patched_files.length} (${esc((r.patched_files || []).join(", ") || "nenhum")})</span>
        <span class="badge">Removidos: ${r.removed_files.length}</span>
        <span class="badge">Ignorados: ${r.skipped_files.length}</span>
      </div>`;
    if (r.structured_errors?.length) {
      html += r.structured_errors
        .map((se) => renderStructuredErrorHtml(se, se.message || "Erro na operação"))
        .join("");
    } else if (r.errors?.length) {
      html += r.errors.map((e) => `<div class="toast err">${esc(e)}</div>`).join("");
    }
    if (r.log_path) {
      html += `<div class="muted" style="margin-top:4px;">Log estruturado salvo em: <code>${esc(r.log_path)}</code></div>`;
    }
    if (r.warnings?.length) {
      html += r.warnings.map((w) => `<div class="toast warn">${esc(w)}</div>`).join("");
    }
    if (r.build_test) {
      const bt = r.build_test;
      html += `<div class="toast ${bt.success ? "ok" : "warn"}"><strong>Teste de compilação:</strong> ${bt.executed ? (bt.success ? "SUCESSO" : "FALHOU") : esc(bt.reason)}</div>`;
      if (bt.output) {
        html += `<div class="copyable-box"><div class="box-toolbar"><span class="box-label">Saída da Compilação de Teste</span><button type="button" class="btn-copy-top" id="btnCopyBuildReport">Copiar</button></div><pre class="code-block" id="buildReportOutput">${esc(bt.output)}</pre></div>`;
      }
    }
    $("reportDetails").innerHTML = html;
    if ($("btnCopyBuildReport")) {
      $("btnCopyBuildReport").onclick = () =>
        copyText($("buildReportOutput").textContent, $("btnCopyBuildReport"));
    }
    $("autoInjectNote").style.display =
      r.operation === "install" && r.success ? "block" : "none";
  }

  function renderBackups() {
    const a = state.analysis;
    const list = $("backupsList");
    const summary = $("backupsSummary");
    if (!a || !a.backups.length) {
      summary.textContent = "Nenhum backup armazenado neste projeto.";
      list.innerHTML = `<p class="muted">Nenhum backup criado ainda para este projeto.</p>`;
      return;
    }
    const totalKb = Math.round(
      a.backups.reduce((acc, bk) => acc + (bk.size_bytes || 0), 0) / 1024
    );
    summary.textContent = `${a.backups.length} backup(s) salvos · ${totalKb} KB ocupados em .eufi/backups`;

    list.innerHTML = a.backups
      .map(
        (bk, idx) => `
      <div class="backup-row">
        <div>
          <strong>${esc(bk.backup_id)}</strong> ${idx === 0 ? `<span class="badge ok">Mais recente</span>` : ""}
          <div class="muted">${esc(bk.created_at)} · Motivo: ${esc(bk.reason)} · ${bk.file_count} arquivos (${Math.round(bk.size_bytes / 1024)} KB)</div>
        </div>
        <div class="row">
          <button class="btn btn-secondary" data-restore="${esc(bk.backup_id)}">Restaurar</button>
          <button class="btn btn-danger" data-del-backup="${esc(bk.backup_id)}">Excluir</button>
        </div>
      </div>`
      )
      .join("");

    list.querySelectorAll("button[data-restore]").forEach((btn) => {
      btn.onclick = async () => {
        const bid = btn.dataset.restore;
        if (
          !confirm(
            `Restaurar o projeto exatamente para o estado do backup '${bid}'?`
          )
        )
          return;
        const res = await api().restore_project_backup(state.projectPath, bid);
        if (!res.ok) return showError(res, "Falha na restauração.");
        await analyzeProject(state.projectPath, state.selectedEnv);
        toast(`Backup '${bid}' restaurado com sucesso.`, "ok");
      };
    });

    list.querySelectorAll("button[data-del-backup]").forEach((btn) => {
      btn.onclick = async () => {
        const bid = btn.dataset.delBackup;
        if (!confirm(`Apagar permanentemente o backup '${bid}'?`)) return;
        const res = await api().delete_project_backup(state.projectPath, bid);
        if (!res.ok) return toast(`Falha ao excluir backup: ${res.error}`, "err");
        await analyzeProject(state.projectPath, state.selectedEnv);
        toast(`Backup '${bid}' excluído (${Math.round((res.freed_bytes || 0) / 1024)} KB liberados).`, "ok");
      };
    });
  }

  // --- DEVICES, COMPILE/FLASH & LIVE SERIAL MONITOR ---

  async function refreshDevices() {
    const res = await api().list_devices();
    if (!res.ok) {
      toast(`Erro ao listar dispositivos: ${res.error}`, "err");
      return;
    }
    state.devices = res.devices || [];

    if (
      !state.selectedPort ||
      !state.devices.some((d) => d.port === state.selectedPort)
    ) {
      const preferred =
        state.devices.find((d) => d.is_likely_esp) || state.devices[0];
      state.selectedPort = preferred ? preferred.port : "";
    }
    renderDevices();
  }

  function renderDevices() {
    const list = $("devicesList");
    const sel = $("portSelect");

    if (!state.devices.length) {
      list.innerHTML = `<div class="muted">Nenhum dispositivo serial detectado. Conecte o ESP32 via USB e clique em <strong>Atualizar Portas</strong>.</div>`;
      sel.innerHTML = `<option value="">(nenhuma porta detectada)</option>`;
      return;
    }

    list.innerHTML = state.devices
      .map(
        (d) => `
      <div class="device-card ${d.port === state.selectedPort ? "selected" : ""}" data-port="${esc(d.port)}">
        <div>
          <strong>${esc(d.port)}</strong>
          <div class="muted">${esc(d.description || "Porta Serial")}</div>
          <div class="muted" style="font-size:0.74rem">${esc(d.hwid)}</div>
        </div>
        <span class="badge ${d.is_likely_esp ? "ok" : ""}">${d.is_likely_esp ? "ESP / USB-UART" : "Serial"}</span>
      </div>`
      )
      .join("");

    list.querySelectorAll(".device-card").forEach((card) => {
      card.onclick = () => {
        state.selectedPort = card.dataset.port;
        renderDevices();
      };
    });

    sel.innerHTML = state.devices
      .map(
        (d) =>
          `<option value="${esc(d.port)}" ${d.port === state.selectedPort ? "selected" : ""}>${esc(d.port)} — ${esc(d.description)}</option>`
      )
      .join("");
    sel.onchange = () => {
      state.selectedPort = sel.value;
      renderDevices();
    };
  }

  function showDeviceAdvice(advice, rawError = "") {
    const box = $("deviceErrorAdvice");
    if (!advice && !rawError) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    const sev = advice?.severity === "warning" ? "warning" : "error";
    const title = advice?.title || "Erro na comunicação com o dispositivo";
    const cause = advice?.cause || "";
    const steps = advice?.steps || [];
    box.className = `advice-card ${sev}`;
    box.style.display = "block";
    box.innerHTML = `
      <div class="advice-head">
        <div>
          <div class="advice-title">${esc(title)}</div>
          ${cause ? `<div class="muted" style="margin-top:2px">${esc(cause)}</div>` : ""}
        </div>
        <div class="row">
          <button type="button" class="btn btn-secondary" style="padding:4px 10px;font-size:0.78rem" id="btnCopyAdvice">Copiar Diagnóstico</button>
          <button type="button" class="btn btn-ghost" style="padding:4px 8px;font-size:0.78rem" id="btnCloseAdvice">Fechar</button>
        </div>
      </div>
      ${
        steps.length
          ? `<ol class="advice-steps">${steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>`
          : ""
      }
      ${rawError ? `<div class="advice-raw"><strong>Detalhe técnico:</strong> <code>${esc(rawError)}</code></div>` : ""}
    `;
    $("btnCloseAdvice").onclick = () => showDeviceAdvice(null, "");
    $("btnCopyAdvice").onclick = () => {
      const full = [
        title,
        cause,
        ...steps.map((s, i) => `${i + 1}. ${s}`),
        rawError ? `Detalhe técnico: ${rawError}` : "",
      ]
        .filter(Boolean)
        .join("\n");
      copyText(full, $("btnCopyAdvice"));
    };
  }

  async function startPio(action) {
    if (!state.projectPath) {
      toast("Selecione e analise um projeto antes de compilar ou gravar.", "warn");
      return;
    }
    if ((action === "upload" || action === "uploadfs" || action === "erase") && !state.selectedPort) {
      toast("Conecte e selecione uma porta COM antes de executar esta operação.", "warn");
      return;
    }
    if (action === "erase") {
      const ok = confirm(
        `ATENÇÃO: Isso vai apagar TODA a memória flash do ESP32 na porta ${state.selectedPort} (firmware, credenciais NVS, Wi-Fi salvo e LittleFS).\n\nSerá necessário compilar e gravar o firmware novamente depois.\n\nDeseja continuar?`
      );
      if (!ok) return;
    }

    const speedVal = $("uploadSpeedSelect").value;
    const speed = speedVal ? Number(speedVal) : null;
    const consoleEl = $("pioConsole");
    consoleEl.textContent = "";
    showDeviceAdvice(null, "");
    state.pioSeq = 0;
    state.pioLastAction = action;

    const res = await api().start_pio_action(
      state.projectPath,
      action,
      state.selectedEnv || null,
      state.selectedPort || null,
      speed
    );
    if (!res.ok) {
      toast(res.error, "err");
      showDeviceAdvice(res.advice, res.error);
      consoleEl.textContent = `ERRO: ${res.error}`;
      return;
    }

    setPioBusy(true, action);
    updatePioProgress(5, `Iniciando ${action}...`, 0, "active");
    if (state.pioTimer) clearInterval(state.pioTimer);
    state.pioTimer = setInterval(pollPio, 300);
  }

  function setPioBusy(busy, action = "") {
    $("btnPioCompile").disabled = busy;
    $("btnPioUpload").disabled = busy;
    $("btnPioUploadFs").disabled = busy;
    if ($("btnPioErase")) $("btnPioErase").disabled = busy;
    $("btnPioCancel").style.display = busy ? "inline-block" : "none";
    const badge = $("pioStatusBadge");
    if (busy) {
      badge.className = "badge info";
      badge.textContent = `Executando ${action}...`;
    }
  }

  async function pollPio() {
    const res = await api().poll_pio_output(state.pioSeq);
    if (!res.ok) return;
    const consoleEl = $("pioConsole");
    if (res.lines && res.lines.length) {
      consoleEl.textContent += (consoleEl.textContent ? "\n" : "") + res.lines.join("\n");
      consoleEl.scrollTop = consoleEl.scrollHeight;
      state.pioSeq = res.seq;
    }
    if (res.running) {
      updatePioProgress(res.progress, res.stage, res.elapsed_sec, "active");
    } else {
      clearInterval(state.pioTimer);
      state.pioTimer = null;
      setPioBusy(false);
      const ok = res.returncode === 0;
      updatePioProgress(
        ok ? 100 : res.progress,
        res.stage,
        res.elapsed_sec,
        ok ? "ok" : "err"
      );
      const badge = $("pioStatusBadge");
      badge.className = `badge ${ok ? "ok" : "err"}`;
      badge.textContent = ok ? `${res.action.toUpperCase()} OK` : `${res.action.toUpperCase()} FALHOU`;
      toast(
        ok
          ? `${res.action.toUpperCase()} concluído com sucesso!`
          : `${res.action.toUpperCase()} falhou (código ${res.returncode}).`,
        ok ? "ok" : "err"
      );
      if (!ok) {
        const lastLines = ($("pioConsole").textContent || "").split("\n").slice(-4).join(" | ");
        showDeviceAdvice(res.advice, res.advice ? "" : lastLines);
      } else {
        showDeviceAdvice(null, "");
      }
      if (
        ok &&
        state.pioLastAction === "upload" &&
        $("chkAutoMonitorAfterFlash").checked &&
        state.selectedPort
      ) {
        autoOpenSerialAfterUpload();
      }
    }
  }

  async function autoOpenSerialAfterUpload() {
    const consoleEl = $("serialConsole");
    consoleEl.textContent = `[Monitor] Upload concluído! Aguardando ${state.selectedPort} liberar após reset do ESP32...`;
    consoleEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const baud = Number($("baudSelect").value) || 115200;
    const maxAttempts = 4;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      await new Promise((r) => setTimeout(r, attempt === 1 ? 1300 : 900));
      if (state.serialConnected) return;
      const res = await api().serial_connect(state.selectedPort, baud);
      if (res.ok) {
        state.serialConnected = true;
        updateSerialUi(true, state.selectedPort, baud);
        showDeviceAdvice(null, "");
        if (!state.serialTimer) {
          state.serialTimer = setInterval(pollSerial, 250);
        }
        return;
      }
      if (attempt < maxAttempts) {
        consoleEl.textContent += `\n[Monitor] Tentativa ${attempt}/${maxAttempts} aguardando porta ${state.selectedPort}...`;
      } else {
        toast(res.error, "err");
        showDeviceAdvice(res.advice, res.error);
      }
    }
  }

  async function connectSerial() {
    if (!state.selectedPort) {
      toast("Selecione uma porta COM para o monitor serial.", "warn");
      return;
    }
    const baud = Number($("baudSelect").value) || 115200;
    showDeviceAdvice(null, "");
    const res = await api().serial_connect(state.selectedPort, baud);
    if (!res.ok) {
      toast(res.error, "err");
      showDeviceAdvice(res.advice, res.error);
      return;
    }
    state.serialConnected = true;
    updateSerialUi(true, state.selectedPort, baud);
    if (!state.serialTimer) {
      state.serialTimer = setInterval(pollSerial, 250);
    }
  }

  async function disconnectSerial() {
    await api().serial_disconnect();
    state.serialConnected = false;
    updateSerialUi(false, "", 0);
  }

  function updateSerialUi(connected, port, baud) {
    const badge = $("serialStatusBadge");
    const btn = $("btnSerialToggle");
    if (connected) {
      badge.className = "badge ok";
      badge.textContent = `Conectado (${port} @ ${baud})`;
      btn.textContent = "Desconectar";
      btn.className = "btn btn-danger";
    } else {
      badge.className = "badge";
      badge.textContent = "Desconectado";
      btn.textContent = "Conectar Serial";
      btn.className = "btn btn-primary";
    }
  }

  async function pollSerial() {
    const res = await api().poll_serial(state.serialSeq);
    if (!res.ok) return;
    if (res.connected !== state.serialConnected) {
      state.serialConnected = res.connected;
      updateSerialUi(res.connected, res.port, res.baudrate);
      if (!res.connected && (res.advice || res.last_error)) {
        showDeviceAdvice(res.advice, res.last_error);
      }
    }
    if (res.lines && res.lines.length) {
      const el = $("serialConsole");
      if (el.textContent === "Monitor serial desconectado.") el.textContent = "";
      el.textContent += (el.textContent ? "\n" : "") + res.lines.join("\n");
      if ($("chkSerialAutoScroll").checked) {
        el.scrollTop = el.scrollHeight;
      }
      state.serialSeq = res.seq;
    }

    const pills = $("detectedNetworkPills");
    let pillHtml = "";
    if (res.detected_ap_ssid) {
      pillHtml += `<span class="badge info">AP: ${esc(res.detected_ap_ssid)}</span>`;
    }
    for (const ip of res.detected_ips || []) {
      pillHtml += `<button class="btn btn-secondary" style="padding:3px 9px;font-size:0.75rem" data-open-ip="http://${esc(ip)}">Abrir http://${esc(ip)}</button>`;
    }
    if (pills.dataset.lastHtml !== pillHtml) {
      pills.dataset.lastHtml = pillHtml;
      pills.innerHTML = pillHtml;
      pills.querySelectorAll("button[data-open-ip]").forEach((btn) => {
        btn.onclick = () => api().open_url_in_browser(btn.dataset.openIp);
      });
    }
  }

  // Wire UI events
  document.querySelectorAll(".step-btn").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });
  $("btnCopyProjectPath").onclick = () =>
    copyText($("projectPathInput").value, $("btnCopyProjectPath"));
  $("btnCopyDiagnostics").onclick = () => {
    const items = state.analysis?.diagnostics?.items || [];
    const txt = items
      .map((i) => `[${i.severity.toUpperCase()}] ${i.title}: ${i.message}${i.recommendation ? ` | Recomendação: ${i.recommendation}` : ""}`)
      .join("\n");
    copyText(txt, $("btnCopyDiagnostics"));
  };
  $("btnCopyPioConsole").onclick = () =>
    copyText($("pioConsole").textContent, $("btnCopyPioConsole"));
  $("btnCopySerialConsole").onclick = () =>
    copyText($("serialConsole").textContent, $("btnCopySerialConsole"));
  $("btnCopySerialInput").onclick = () =>
    copyText($("serialSendInput").value, $("btnCopySerialInput"));

  $("btnBrowse").onclick = pickFolder;
  $("btnEmptyBrowse").onclick = pickFolder;
  $("btnLoadSample").onclick = loadSample;
  $("btnEmptySample").onclick = loadSample;
  $("btnAnalyze").onclick = () => analyzeProject();
  $("btnGoModules").onclick = () => switchTab("modules");
  $("btnGoFlashFromReport").onclick = () => switchTab("device");
  $("btnSelectMinimal").onclick = () => {
    if (!state.analysis) return;
    const installedIds = state.analysis.modules.filter((m) => m.installed).map((m) => m.id);
    state.selectedModules = new Set(["eufi-core", ...installedIds]);
    renderModules();
  };
  $("btnSelectRecommended").onclick = () => {
    if (!state.analysis) return;
    state.selectedModules = new Set(state.analysis.modules.map((m) => m.id));
    renderModules();
  };
  $("btnGeneratePreview").onclick = generatePreview;
  $("btnRefreshPreview").onclick = generatePreview;
  $("chkOverwriteConflicts").onchange = generatePreview;
  $("btnConfirmInstall").onclick = confirmInstall;
  $("btnToggleInstallLog").onclick = () => {
    const box = $("installLogBox");
    const show = box.style.display === "none";
    box.style.display = show ? "block" : "none";
    $("btnToggleInstallLog").textContent = show
      ? "Ocultar log ▴"
      : "Ver log da instalação / compilação ▾";
    if (show) {
      const el = $("installLogConsole");
      el.scrollTop = el.scrollHeight;
    }
  };
  $("btnCopyInstallLog").onclick = () =>
    copyText($("installLogConsole").textContent, $("btnCopyInstallLog"));
  $("btnCancelInstallBuild").onclick = async () => {
    if (!confirm("Cancelar a compilação de teste? Os módulos já instalados serão mantidos.")) return;
    const r = await api().cancel_install_build();
    if (!r.ok) toast(r.error, "warn");
  };
  $("btnRefreshBackups").onclick = () => analyzeProject(state.projectPath, state.selectedEnv);
  $("btnPruneBackups").onclick = async () => {
    if (!state.projectPath) return;
    const keep = Number($("pruneKeepSelect").value) || 3;
    const count = state.analysis?.backups?.length || 0;
    if (count <= keep) {
      return toast(`Nada a limpar: existem ${count} backup(s) e o limite está em ${keep}.`, "warn");
    }
    if (!confirm(`Apagar ${count - keep} backup(s) obsoleto(s), mantendo apenas os ${keep} mais recentes?`)) return;
    const res = await api().prune_project_backups(state.projectPath, keep);
    if (!res.ok) return toast(`Erro ao limpar backups: ${res.error}`, "err");
    await analyzeProject(state.projectPath, state.selectedEnv);
    toast(`${res.removed_count} backup(s) obsoleto(s) apagado(s) (${Math.round((res.freed_bytes || 0) / 1024)} KB liberados).`, "ok");
  };
  $("btnClearAllBackups").onclick = async () => {
    if (!state.projectPath) return;
    const count = state.analysis?.backups?.length || 0;
    if (!count) return toast("Não há backups para apagar.", "warn");
    if (!confirm(`Apagar TODOS os ${count} backup(s) deste projeto? Esta ação não pode ser desfeita.`)) return;
    const res = await api().prune_project_backups(state.projectPath, 0);
    if (!res.ok) return toast(`Erro ao apagar backups: ${res.error}`, "err");
    await analyzeProject(state.projectPath, state.selectedEnv);
    toast(`Todos os ${res.removed_count} backup(s) foram apagados (${Math.round((res.freed_bytes || 0) / 1024)} KB liberados).`, "ok");
  };

  if ($("btnHealthCheck")) $("btnHealthCheck").onclick = runDoctorCheck;
  $("btnRefreshDevices").onclick = refreshDevices;
  $("btnPioCompile").onclick = () => startPio("compile");
  $("btnPioUpload").onclick = () => startPio("upload");
  $("btnPioUploadFs").onclick = () => startPio("uploadfs");
  if ($("btnPioErase")) $("btnPioErase").onclick = () => startPio("erase");
  $("btnPioCancel").onclick = () => api().cancel_pio_action();

  $("btnSerialToggle").onclick = () => {
    if (state.serialConnected) disconnectSerial();
    else connectSerial();
  };
  $("btnSerialReset").onclick = async () => {
    const r = await api().serial_reset_esp();
    if (!r.ok) toast(r.error, "warn");
  };
  $("btnSerialClear").onclick = async () => {
    await api().serial_clear();
    $("serialConsole").textContent = "";
  };
  $("serialSendForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const inp = $("serialSendInput");
    const txt = inp.value;
    if (!txt) return;
    const r = await api().serial_send(txt);
    if (!r.ok) return toast(r.error, "warn");
    inp.value = "";
  };

  window.addEventListener("pywebviewready", async () => {
    try {
      state.meta = await api().get_app_meta();
      $("versionLabel").textContent = `v${state.meta.version} · ESP32 Arduino / PlatformIO`;
      await refreshDevices();
      if (state.meta.initial_project) {
        $("projectPathInput").value = state.meta.initial_project;
        await analyzeProject(state.meta.initial_project);
      }
    } catch (e) {
      toast(`Falha na inicialização: ${e.message}`, "err");
    }
  });
})();
