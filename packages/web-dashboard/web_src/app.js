(() => {
  const state = {
    token: sessionStorage.getItem("eufi_token") || "",
    sections: [],
    activeTab: "overview",
    security: { provisioned: true, authenticated: false, recovery_pin: 0, recovery_hold_ms: 5000 },
  };

  const $ = (id) => document.getElementById(id);

  function headers(extra = {}) {
    const h = { ...extra };
    if (state.token) h["Authorization"] = `Bearer ${state.token}`;
    return h;
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: headers(opts.headers || {}),
    });
    const data = await res.json().catch(() => ({ ok: false, message: res.statusText }));
    if (res.status === 401 || res.status === 403) {
      if (data.error === "provisioning_required") {
        openAuthModal(true);
      } else if (res.status === 401) {
        state.token = "";
        sessionStorage.removeItem("eufi_token");
        openAuthModal(false);
      }
    }
    if (!res.ok) throw new Error(data.message || data.error || `HTTP ${res.status}`);
    return data;
  }

  function showBanner(msg, type = "info") {
    const area = $("bannerArea");
    area.innerHTML = `<div class="banner ${type}">${escapeHtml(msg)}</div>`;
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function updateAuthUi() {
    const badge = $("authBadge");
    const btn = $("btnAuthAction");
    btn.style.display = "inline-block";
    if (!state.security.provisioned) {
      badge.className = "pill warn";
      badge.textContent = "Setup Required";
      btn.textContent = "Provision Now";
      btn.onclick = () => openAuthModal(true);
    } else if (state.security.authenticated) {
      badge.className = "pill ok";
      badge.textContent = "Authenticated";
      btn.textContent = "Sign Out";
      btn.onclick = async () => {
        try { await api("/api/security/logout", { method: "POST" }); } catch (_) {}
        state.token = "";
        sessionStorage.removeItem("eufi_token");
        await refreshSecurity();
      };
    } else {
      badge.className = "pill";
      badge.textContent = "Read-Only";
      btn.textContent = "Sign In";
      btn.onclick = () => openAuthModal(false);
    }
  }

  function openAuthModal(isProvision) {
    $("authModal").style.display = "flex";
    $("authError").textContent = "";
    $("authPassword").value = "";
    $("authPasswordConfirm").value = "";
    $("authModalTitle").textContent = isProvision ? "Initial Device Provisioning" : "Administrator Sign In";
    $("authModalDesc").textContent = isProvision
      ? "No default password exists. Create a strong password (min 8 chars) to secure this ESP32."
      : "Enter your device administrator password to modify settings or perform OTA updates.";
    $("authConfirmWrap").style.display = isProvision ? "flex" : "none";
    $("authForm").dataset.mode = isProvision ? "provision" : "login";
  }

  function closeAuthModal() {
    $("authModal").style.display = "none";
  }

  $("btnAuthCancel").onclick = closeAuthModal;
  $("authForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const mode = ev.target.dataset.mode;
    const pwd = $("authPassword").value;
    if (mode === "provision" && pwd !== $("authPasswordConfirm").value) {
      $("authError").textContent = "Passwords do not match.";
      return;
    }
    try {
      const endpoint = mode === "provision" ? "/api/security/provision" : "/api/security/login";
      const data = await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pwd }),
      });
      state.token = data.token || "";
      sessionStorage.setItem("eufi_token", state.token);
      closeAuthModal();
      await refreshSecurity();
      showBanner(mode === "provision" ? "Device provisioned securely." : "Signed in.", "ok");
      renderActiveTab();
    } catch (e) {
      $("authError").textContent = e.message;
    }
  };

  async function refreshSecurity() {
    try {
      const data = await api("/api/security/status");
      state.security = data;
      updateAuthUi();
      if (!data.provisioned) {
        showBanner("First-boot security provisioning required before changing settings or uploading OTA.", "warn");
      }
    } catch (_) {
      // Security module may not be installed
      $("authBadge").textContent = "No Security Module";
      $("btnAuthAction").style.display = "none";
    }
  }

  async function loadSections() {
    const data = await api("/api/dashboard/sections");
    state.sections = (data.sections || []).sort((a, b) => (a.order || 99) - (b.order || 99));
    renderNav();
  }

  function renderNav() {
    const nav = $("navTabs");
    nav.innerHTML = "";
    for (const sec of state.sections) {
      const btn = document.createElement("button");
      btn.className = "nav-btn" + (sec.id === state.activeTab ? " active" : "");
      btn.textContent = sec.title;
      btn.onclick = () => {
        state.activeTab = sec.id;
        renderNav();
        renderActiveTab();
      };
      nav.appendChild(btn);
    }
  }

  async function renderActiveTab() {
    const vc = $("viewContainer");
    vc.innerHTML = `<div class="card muted">Loading ${escapeHtml(state.activeTab)}...</div>`;
    try {
      if (state.activeTab === "overview") return await renderOverview(vc);
      if (state.activeTab === "wifi") return await renderWifi(vc);
      if (state.activeTab === "ap") return await renderAp(vc);
      if (state.activeTab === "nat") return await renderNat(vc);
      if (state.activeTab === "security") return await renderSecurity(vc);
      if (state.activeTab === "ota") return await renderOta(vc);
      if (state.activeTab === "settings") return await renderSettings(vc);
      return renderCustomSection(vc, state.sections.find((s) => s.id === state.activeTab));
    } catch (e) {
      vc.innerHTML = `<div class="banner err">${escapeHtml(e.message)}</div>`;
    }
  }

  async function renderOverview(vc) {
    const d = await api("/api/system/overview");
    if (d.module_status?.device?.name) $("deviceTitle").textContent = d.module_status.device.name;
    const ms = d.module_status || {};
    vc.innerHTML = `
      <div class="grid">
        <div class="card">
          <h3>Hardware & System</h3>
          <div class="kv"><span>Chip</span><strong>${escapeHtml(d.chip_model)} (${d.chip_cores} cores)</strong></div>
          <div class="kv"><span>EUFI Version</span><strong>${escapeHtml(d.framework_version)}</strong></div>
          <div class="kv"><span>Uptime</span><strong>${d.uptime_sec}s</strong></div>
          <div class="kv"><span>Free Heap</span><strong>${Math.round((d.free_heap_bytes || 0) / 1024)} KB</strong></div>
        </div>
        <div class="card">
          <h3>Connectivity</h3>
          <div class="kv"><span>Wi-Fi STA</span><strong>${ms.wifi ? (ms.wifi.connected ? ms.wifi.ip : ms.wifi.status) : "Not installed"}</strong></div>
          <div class="kv"><span>Access Point</span><strong>${ms.ap ? (ms.ap.active ? `${ms.ap.ssid} (${ms.ap.ip})` : "Off") : "Not installed"}</strong></div>
          <div class="kv"><span>Security</span><strong>${ms.security ? (ms.security.provisioned ? "Provisioned" : "Setup Required") : "Not installed"}</strong></div>
          <div class="kv"><span>OTA Partition</span><strong>${ms.ota ? ms.ota.running_partition : "Not installed"}</strong></div>
        </div>
      </div>
      <div class="card">
        <div class="row" style="justify-content:space-between">
          <h3>Installed Firmware Modules (${(d.modules || []).length})</h3>
          <button class="btn btn-danger" id="btnReboot">Reboot Device</button>
        </div>
        <div>${(d.modules || []).map((m) => `<span class="pill" style="margin:3px">${escapeHtml(m.name)} v${escapeHtml(m.version)}</span>`).join("")}</div>
      </div>`;
    $("btnReboot").onclick = async () => {
      if (!confirm("Reboot the ESP32 now?")) return;
      try {
        await api("/api/system/reboot", { method: "POST" });
        showBanner("Device is rebooting...", "warn");
      } catch (e) { showBanner(e.message, "err"); }
    };
  }

  async function renderWifi(vc) {
    const st = await api("/api/wifi/status");
    vc.innerHTML = `
      <div class="card">
        <h2>Wi-Fi Station</h2>
        <div class="kv"><span>Status</span><strong>${escapeHtml(st.status)}</strong></div>
        <div class="kv"><span>SSID</span><strong>${escapeHtml(st.ssid || st.saved_ssid || "—")}</strong></div>
        <div class="kv"><span>IP Address</span><strong>${escapeHtml(st.ip || "—")}</strong></div>
        <div class="kv"><span>Signal (RSSI)</span><strong>${st.connected ? `${st.rssi} dBm` : "—"}</strong></div>
        <div class="row" style="margin-top:12px">
          <button class="btn btn-primary" id="btnScanWifi">Scan Networks</button>
          <button class="btn btn-ghost" id="btnDiscWifi">Disconnect</button>
        </div>
      </div>
      <div class="card">
        <h3>Connect to Network</h3>
        <div id="wifiScanList" class="muted" style="margin-bottom:10px">Click "Scan Networks" to discover nearby SSIDs.</div>
        <form id="wifiForm">
          <label class="field"><span>SSID</span><input id="wfSsid" value="${escapeHtml(st.saved_ssid || "")}" required /></label>
          <label class="field"><span>Password</span><input id="wfPass" type="password" placeholder="Leave blank for open network" /></label>
          <button class="btn btn-primary" type="submit">Save & Connect</button>
        </form>
      </div>`;
    $("btnScanWifi").onclick = async () => {
      const box = $("wifiScanList");
      box.textContent = "Scanning...";
      try {
        const res = await api("/api/wifi/scan");
        box.innerHTML = (res.networks || []).map((n) =>
          `<div class="net-item" data-ssid="${escapeHtml(n.ssid)}"><span><strong>${escapeHtml(n.ssid)}</strong> <span class="muted">(${escapeHtml(n.encryption)})</span></span><span>${n.rssi} dBm</span></div>`
        ).join("") || "No networks found.";
        box.querySelectorAll(".net-item").forEach((el) => {
          el.onclick = () => { $("wfSsid").value = el.dataset.ssid; };
        });
      } catch (e) { box.textContent = e.message; }
    };
    $("btnDiscWifi").onclick = async () => {
      try {
        await api("/api/wifi/disconnect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ forget: false }) });
        showBanner("Disconnected from Wi-Fi.", "info");
        renderWifi(vc);
      } catch (e) { showBanner(e.message, "err"); }
    };
    $("wifiForm").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("/api/wifi/connect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ssid: $("wfSsid").value, password: $("wfPass").value, persist: true }),
        });
        showBanner("Wi-Fi credentials saved and connection initiated.", "ok");
      } catch (e) { showBanner(e.message, "err"); }
    };
  }

  async function renderAp(vc) {
    const st = await api("/api/ap/status");
    vc.innerHTML = `
      <div class="banner info">${escapeHtml(st.routing_note)}</div>
      <div class="card">
        <h2>Access Point & Network Mode</h2>
        <div class="kv"><span>Active Mode</span><strong>${escapeHtml(st.mode)}</strong></div>
        <div class="kv"><span>AP IP</span><strong>${escapeHtml(st.ip || "—")}</strong></div>
        <div class="kv"><span>Connected Clients</span><strong>${st.clients}</strong></div>
        <div class="kv"><span>NAT / Internet Routing</span><strong>${st.nat_routing_supported ? "Available" : "Not Enabled"}</strong></div>
      </div>
      <div class="card">
        <h3>Configure Access Point</h3>
        <form id="apForm">
          <label class="field"><span>Network Mode</span>
            <select id="apMode">
              <option value="sta" ${st.configured_mode === "sta" ? "selected" : ""}>Station Only (STA)</option>
              <option value="ap" ${st.configured_mode === "ap" ? "selected" : ""}>Access Point Only (AP)</option>
              <option value="ap_sta" ${st.configured_mode === "ap_sta" ? "selected" : ""}>AP + Station (AP+STA)</option>
            </select>
          </label>
          <label class="field"><span>AP SSID</span><input id="apSsid" value="${escapeHtml(st.ssid)}" required /></label>
          <label class="field"><span>AP Password (min 8 chars, blank = keep current)</span><input id="apPass" type="password" /></label>
          <label class="field"><span>Channel (1-13)</span><input id="apChan" type="number" min="1" max="13" value="${st.channel}" /></label>
          <button class="btn btn-primary" type="submit">Apply Configuration</button>
        </form>
      </div>`;
    $("apForm").onsubmit = async (ev) => {
      ev.preventDefault();
      const body = { mode: $("apMode").value, ssid: $("apSsid").value, channel: Number($("apChan").value) };
      if ($("apPass").value) body.password = $("apPass").value;
      try {
        await api("/api/ap/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        showBanner("Access Point settings updated.", "ok");
        renderAp(vc);
      } catch (e) { showBanner(e.message, "err"); }
    };
  }

  async function renderNat(vc) {
    const st = await api("/api/nat/status");
    vc.innerHTML = `
      <div class="banner ${st.active ? "ok" : st.supported ? "info" : "warn"}">${escapeHtml(st.note || "Internet Routing (NAT)")}</div>
      <div class="card">
        <h2>Internet Routing (NAT)</h2>
        <div class="kv"><span>SDK NAPT Support</span><strong>${st.supported ? "Available" : "Not Compiled in SDK"}</strong></div>
        <div class="kv"><span>NAT Status</span><strong>${st.active ? "Active (Sharing Internet)" : "Inactive"}</strong></div>
        <div class="kv"><span>Upstream STA IP / DNS</span><strong>${escapeHtml(st.sta_ip || "—")} / ${escapeHtml(st.sta_dns || "—")}</strong></div>
        <div class="kv"><span>AP Gateway IP / Clients</span><strong>${escapeHtml(st.ap_ip || "—")} (${st.ap_clients || 0})</strong></div>
      </div>
      <div class="card">
        <h3>Configure Internet Sharing</h3>
        <form id="natForm">
          <label class="field"><span>Enable NAT Internet Sharing</span>
            <select id="natEnabled">
              <option value="true" ${st.enabled ? "selected" : ""}>Enabled (when STA connected & AP+STA active)</option>
              <option value="false" ${!st.enabled ? "selected" : ""}>Disabled</option>
            </select>
          </label>
          <label class="field"><span>AP Subnet Gateway IP</span><input id="natApIp" value="${escapeHtml(st.ap_subnet_ip || "192.168.40.1")}" required /></label>
          <button class="btn btn-primary" type="submit" ${!st.supported ? "disabled" : ""}>Save NAT Settings</button>
        </form>
      </div>`;
    $("natForm").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("/api/nat/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: $("natEnabled").value === "true", ap_subnet_ip: $("natApIp").value }),
        });
        showBanner("Internet Routing (NAT) configuration updated.", "ok");
        renderNat(vc);
      } catch (e) { showBanner(e.message, "err"); }
    };
  }

  async function renderSecurity(vc) {
    const st = await api("/api/security/status");
    vc.innerHTML = `
      <div class="card">
        <h2>Security & Recovery</h2>
        <div class="kv"><span>Provisioning Status</span><strong>${st.provisioned ? "Provisioned" : "First-Boot Setup Required"}</strong></div>
        <div class="kv"><span>Recovery GPIO Pin</span><strong>${st.recovery_pin >= 0 ? `GPIO ${st.recovery_pin} (hold ${st.recovery_hold_ms / 1000}s)` : "Disabled"}</strong></div>
        <p class="muted">Credentials are stored in ESP32 NVS as salted SHA-256 hashes and are never returned by the API.</p>
        ${!st.provisioned ? `<button class="btn btn-primary" id="btnStartProv">Start Initial Provisioning</button>` : ""}
      </div>
      ${st.provisioned ? `
      <div class="card">
        <h3>Change Administrator Password</h3>
        <form id="pwdForm">
          <label class="field"><span>Current Password</span><input id="curPwd" type="password" required /></label>
          <label class="field"><span>New Password (min 8 chars)</span><input id="newPwd" type="password" minlength="8" required /></label>
          <button class="btn btn-primary" type="submit">Update Password</button>
        </form>
      </div>` : ""}`;
    if ($("btnStartProv")) $("btnStartProv").onclick = () => openAuthModal(true);
    if ($("pwdForm")) {
      $("pwdForm").onsubmit = async (ev) => {
        ev.preventDefault();
        try {
          const r = await api("/api/security/password", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ current_password: $("curPwd").value, new_password: $("newPwd").value }),
          });
          if (r.token) { state.token = r.token; sessionStorage.setItem("eufi_token", r.token); }
          showBanner("Password updated successfully.", "ok");
        } catch (e) { showBanner(e.message, "err"); }
      };
    }
  }

  async function renderOta(vc) {
    const st = await api("/api/ota/status");
    vc.innerHTML = `
      <div class="card">
        <h2>OTA Firmware Update</h2>
        <div class="kv"><span>OTA Supported</span><strong>${st.ota_supported ? "Yes" : "No (check partition table)"}</strong></div>
        <div class="kv"><span>Running Partition</span><strong>${escapeHtml(st.running_partition)}</strong></div>
        <div class="kv"><span>Next Target Partition</span><strong>${escapeHtml(st.next_partition)}</strong></div>
        <div class="kv"><span>Max Firmware Size</span><strong>${Math.round((st.free_sketch_space || 0) / 1024)} KB</strong></div>
      </div>
      <div class="card">
        <h3>Upload Firmware (.bin)</h3>
        <input type="file" id="otaFile" accept=".bin" />
        <div class="progress"><div id="otaBar"></div></div>
        <div class="muted" id="otaMsg">Select a compiled ESP32 firmware .bin image.</div>
        <div style="margin-top:10px"><button class="btn btn-primary" id="btnOtaUpload">Verify & Flash Firmware</button></div>
      </div>`;
    $("btnOtaUpload").onclick = async () => {
      const file = $("otaFile").files[0];
      if (!file) return showBanner("Select a .bin file first.", "warn");
      $("otaMsg").textContent = "Computing SHA-256 digest...";
      let shaHex = "";
      if (window.crypto?.subtle) {
        const buf = await file.arrayBuffer();
        const digest = await crypto.subtle.digest("SHA-256", buf);
        shaHex = Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
      }
      const fd = new FormData();
      fd.append("firmware", file, file.name);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/ota/upload");
      if (state.token) xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
      if (shaHex) xhr.setRequestHeader("X-Firmware-SHA256", shaHex);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          const pct = Math.round((e.loaded / e.total) * 100);
          $("otaBar").style.width = `${pct}%`;
          $("otaMsg").textContent = `Uploading ${pct}% (${Math.round(e.loaded / 1024)} KB)...`;
        }
      };
      xhr.onload = () => {
        const res = JSON.parse(xhr.responseText || "{}");
        if (xhr.status >= 200 && xhr.status < 300 && res.ok) {
          $("otaMsg").textContent = res.message || "Update succeeded! Rebooting...";
          showBanner("OTA update verified and flashed. Device rebooting...", "ok");
        } else {
          $("otaMsg").textContent = res.message || `Failed (HTTP ${xhr.status})`;
          showBanner(res.message || "OTA upload failed.", "err");
        }
      };
      xhr.onerror = () => showBanner("Network error during OTA upload.", "err");
      xhr.send(fd);
    };
  }

  async function renderSettings(vc) {
    const st = await api("/api/settings");
    const g = st.global || {};
    const fields = st.module_fields || [];
    vc.innerHTML = `
      <div class="card">
        <h2>Device Settings</h2>
        <form id="settingsForm">
          <label class="field"><span>Device Name</span><input id="setDevName" value="${escapeHtml(g.device_name)}" required /></label>
          <label class="field"><span>Hostname</span><input id="setHost" value="${escapeHtml(g.hostname)}" required /></label>
          <label class="field"><span>Timezone (POSIX TZ)</span><input id="setTz" value="${escapeHtml(g.timezone)}" /></label>
          ${fields.map((f) => `
            <label class="field">
              <span>${escapeHtml(f.label)} <small class="muted">(${escapeHtml(f.module)})</small></span>
              <input data-mod="${escapeHtml(f.module)}" data-key="${escapeHtml(f.key)}" value="${escapeHtml(f.value)}" />
            </label>`).join("")}
          <button class="btn btn-primary" type="submit">Save Settings</button>
        </form>
      </div>`;
    $("settingsForm").onsubmit = async (ev) => {
      ev.preventDefault();
      const modules = {};
      vc.querySelectorAll("input[data-mod]").forEach((inp) => {
        modules[inp.dataset.mod] = modules[inp.dataset.mod] || {};
        modules[inp.dataset.mod][inp.dataset.key] = inp.value;
      });
      try {
        await api("/api/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            global: { device_name: $("setDevName").value, hostname: $("setHost").value, timezone: $("setTz").value },
            modules,
          }),
        });
        showBanner("Device settings persisted to NVS.", "ok");
      } catch (e) { showBanner(e.message, "err"); }
    };
  }

  function renderCustomSection(vc, sec) {
    vc.innerHTML = `
      <div class="card">
        <h2>${escapeHtml(sec?.title || state.activeTab)}</h2>
        <p class="muted">Dynamic module section registered by firmware module.</p>
        <pre id="customPayload" class="muted">No endpoint configured.</pre>
      </div>`;
    if (sec?.endpoint) {
      api(sec.endpoint).then((d) => {
        $("customPayload").textContent = JSON.stringify(d, null, 2);
      }).catch((e) => { $("customPayload").textContent = e.message; });
    }
  }

  async function boot() {
    await refreshSecurity();
    await loadSections();
    await renderActiveTab();
  }

  boot();
})();
