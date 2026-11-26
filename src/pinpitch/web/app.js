/* PinPitch Frontend Controller (Minimalist Single-Screen Workspace + SSE Live Stream) */

const STATE = {
  config: {},
  offerProfile: {},
  presets: [],
  activePresetId: "",
  leads: [],
  stats: { total: 0, with_email: 0, enriched: 0, drafted: 0 },
  source: "places_api",
  statusFilter: "all",
  activeLeadId: null,
  map: null,
  pinMarker: null,
  radiusCircle: null,
  leadMarkers: null,
  sse: null,
};

window.addEventListener("DOMContentLoaded", async () => {
  const savedTheme = localStorage.getItem("pinpitch_theme") || "dark";
  document.documentElement.setAttribute("data-theme", savedTheme);

  document.addEventListener("click", (e) => {
    const menu = document.getElementById("export-menu");
    if (menu && !menu.classList.contains("hidden") && !e.target.closest(".dropdown")) {
      menu.classList.add("hidden");
    }
  });

  await loadBootstrap();
  connectSSE();
});

async function loadBootstrap() {
  const res = await fetch("/api/bootstrap");
  const data = await res.json();

  STATE.config = data.config || {};
  STATE.offerProfile = data.offer_profile || {};
  STATE.presets = data.presets || [];
  STATE.activePresetId = data.active_preset || "";
  STATE.leads = data.leads || [];
  STATE.stats = data.stats || {};

  setMapSource(STATE.config.default_map_source || "places_api");
  applyActivePresetUI();
  updateMetrics(STATE.stats);
  updateRunState(data.run_state || {});
  renderLeads();
}

function connectSSE() {
  if (STATE.sse) STATE.sse.close();
  const es = new EventSource("/api/events");
  STATE.sse = es;

  es.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.event === "init") {
        updateRunState(msg.data.run_state || {});
        updateMetrics(msg.data.stats || {});
      } else if (msg.event === "status") {
        updateRunState(msg.data || {});
      } else if (msg.event === "stats") {
        updateMetrics(msg.data || {});
      } else if (msg.event === "lead_created") {
        upsertLocalLead(msg.data);
      } else if (msg.event === "lead_updated") {
        upsertLocalLead(msg.data);
      } else if (msg.event === "error") {
        showToast(msg.data?.message || "Pipeline error");
      }
    } catch (_) {}
  };
}

function upsertLocalLead(lead) {
  if (!lead || !lead.id) return;
  const idx = STATE.leads.findIndex((l) => l.id === lead.id);
  if (idx >= 0) {
    STATE.leads[idx] = lead;
  } else {
    STATE.leads.unshift(lead);
  }
  renderLeads();
  renderMapPins();
  if (STATE.activeLeadId === lead.id) {
    populateInspector(lead);
  }
}

function updateMetrics(stats) {
  STATE.stats = stats;
  document.getElementById("stat-total").textContent = stats.total || 0;
  document.getElementById("stat-email").textContent = stats.with_email || 0;
  document.getElementById("stat-drafted").textContent = stats.drafted || 0;
}

function updateRunState(rs) {
  const dot = document.getElementById("status-indicator");
  const txt = document.getElementById("status-text");
  const fill = document.getElementById("progress-fill");
  const btnRun = document.getElementById("btn-run");
  const btnStop = document.getElementById("btn-stop");

  txt.textContent = rs.last_error || rs.status || "Ready";
  fill.style.width = `${Math.min(100, Math.max(0, rs.progress || 0))}%`;

  dot.className = "status-dot";
  if (rs.is_running) {
    dot.classList.add("running");
  } else if (rs.last_error) {
    dot.classList.add("error");
  }

  btnRun.classList.toggle("hidden", !!rs.is_running);
  btnStop.classList.toggle("hidden", !rs.is_running);
}

/* SOURCE & FILTERS */
function setMapSource(src) {
  STATE.source = src;
  document.getElementById("src-places_api").classList.toggle("active", src === "places_api");
  document.getElementById("src-playwright").classList.toggle("active", src === "playwright");
}

function setStatusFilter(filter) {
  STATE.statusFilter = filter;
  document.querySelectorAll("[data-filter]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-filter") === filter);
  });
  renderLeads();
}

/* PRESET UI */
function applyActivePresetUI() {
  const badge = document.getElementById("preset-badge");
  const datalist = document.getElementById("keyword-suggestions");
  const zoneContainer = document.getElementById("zone-pills");

  const pack = STATE.presets.find((p) => p.id === STATE.activePresetId);
  if (!pack) {
    badge.classList.add("hidden");
    datalist.innerHTML = "";
    zoneContainer.innerHTML = "";
    return;
  }

  badge.textContent = pack.name;
  badge.classList.remove("hidden");

  datalist.innerHTML = (pack.keywords || [])
    .map((kw) => `<option value="${escapeAttr(kw)}"></option>`)
    .join("");

  const locInput = document.getElementById("inp-location");
  if (!locInput.value && pack.default_location?.label) {
    locInput.value = pack.default_location.label;
    document.getElementById("inp-lat").value = pack.default_location.lat || "";
    document.getElementById("inp-lng").value = pack.default_location.lng || "";
    document.getElementById("inp-radius").value = pack.default_location.radius_km || 10;
    updatePinBadge();
  }

  zoneContainer.innerHTML = (pack.zones || [])
    .map(
      (z, i) =>
        `<button type="button" class="zone-pill" onclick="selectPresetZone(${i})">${escapeHtml(
          z.name
        )}</button>`
    )
    .join("");
}

function selectPresetZone(idx) {
  const pack = STATE.presets.find((p) => p.id === STATE.activePresetId);
  const z = pack?.zones?.[idx];
  if (!z) return;
  document.getElementById("inp-location").value = z.name;
  document.getElementById("inp-lat").value = z.lat;
  document.getElementById("inp-lng").value = z.lng;
  if (z.radius_km) document.getElementById("inp-radius").value = z.radius_km;
  syncMapFromCoords();
}

/* MAP DRAWER */
function toggleMapDrawer() {
  const drawer = document.getElementById("map-drawer");
  const btn = document.getElementById("btn-toggle-map");
  const isHidden = drawer.classList.toggle("hidden");
  btn.classList.toggle("active", !isHidden);

  if (!isHidden) {
    if (!STATE.map) {
      initMap();
    } else {
      setTimeout(() => STATE.map.invalidateSize(), 120);
    }
    syncMapFromCoords();
    renderMapPins();
  }
}

function initMap() {
  const lat = parseFloat(document.getElementById("inp-lat").value) || 37.7749;
  const lng = parseFloat(document.getElementById("inp-lng").value) || -122.4194;
  const rad = (parseFloat(document.getElementById("inp-radius").value) || 10) * 1000;

  STATE.map = L.map("leaflet-map").setView([lat, lng], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "© OpenStreetMap",
  }).addTo(STATE.map);

  STATE.pinMarker = L.marker([lat, lng], { draggable: true }).addTo(STATE.map);
  STATE.radiusCircle = L.circle([lat, lng], {
    radius: rad,
    color: "#2563eb",
    fillColor: "#2563eb",
    fillOpacity: 0.1,
    weight: 1.5,
  }).addTo(STATE.map);
  STATE.leadMarkers = L.layerGroup().addTo(STATE.map);

  STATE.map.on("click", (e) => {
    document.getElementById("inp-lat").value = e.latlng.lat.toFixed(4);
    document.getElementById("inp-lng").value = e.latlng.lng.toFixed(4);
    syncMapFromCoords();
  });

  STATE.pinMarker.on("dragend", (e) => {
    const pos = e.target.getLatLng();
    document.getElementById("inp-lat").value = pos.lat.toFixed(4);
    document.getElementById("inp-lng").value = pos.lng.toFixed(4);
    syncMapFromCoords();
  });
}

function syncMapFromCoords() {
  updatePinBadge();
  if (!STATE.map) return;
  const lat = parseFloat(document.getElementById("inp-lat").value);
  const lng = parseFloat(document.getElementById("inp-lng").value);
  const radKm = parseFloat(document.getElementById("inp-radius").value) || 10;
  if (isNaN(lat) || isNaN(lng)) return;

  STATE.pinMarker.setLatLng([lat, lng]);
  STATE.radiusCircle.setLatLng([lat, lng]);
  STATE.radiusCircle.setRadius(radKm * 1000);
  STATE.map.panTo([lat, lng]);
}

function clearMapPin() {
  document.getElementById("inp-lat").value = "";
  document.getElementById("inp-lng").value = "";
  updatePinBadge();
}

function updatePinBadge() {
  const lat = document.getElementById("inp-lat").value;
  const lng = document.getElementById("inp-lng").value;
  const lbl = document.getElementById("map-pin-label");
  if (lat && lng) {
    lbl.textContent = `${Number(lat).toFixed(2)}, ${Number(lng).toFixed(2)}`;
  } else {
    lbl.textContent = "Map";
  }
}

async function locateAddress() {
  const q = document.getElementById("inp-location").value.trim();
  if (!q) return;
  try {
    const res = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
    if (!res.ok) {
      showToast(`Could not locate '${q}'`);
      return;
    }
    const geo = await res.json();
    document.getElementById("inp-lat").value = Number(geo.lat).toFixed(4);
    document.getElementById("inp-lng").value = Number(geo.lng).toFixed(4);
    syncMapFromCoords();
    showToast(`Pinned ${q}`);
  } catch (_) {}
}

function renderMapPins() {
  if (!STATE.leadMarkers) return;
  STATE.leadMarkers.clearLayers();
  STATE.leads.slice(0, 120).forEach((l) => {
    if (!l.latitude || !l.longitude) return;
    const marker = L.circleMarker([l.latitude, l.longitude], {
      radius: 5,
      fillColor: l.email ? "#10b981" : "#2563eb",
      color: "#09090b",
      weight: 1,
      fillOpacity: 0.9,
    });
    marker.on("click", () => selectLead(l.id));
    marker.bindTooltip(escapeHtml(l.name));
    STATE.leadMarkers.addLayer(marker);
  });
}

/* SCOUT PIPELINE */
async function handleScoutSubmit(e) {
  e.preventDefault();
  const query = document.getElementById("inp-query").value.trim();
  if (!query) return;

  const latVal = parseFloat(document.getElementById("inp-lat").value);
  const lngVal = parseFloat(document.getElementById("inp-lng").value);

  const payload = {
    query,
    location: document.getElementById("inp-location").value.trim(),
    lat: isNaN(latVal) ? null : latVal,
    lng: isNaN(lngVal) ? null : lngVal,
    radius_km: parseFloat(document.getElementById("inp-radius").value) || 10.0,
    limit: parseInt(document.getElementById("inp-limit").value, 10) || 20,
    source: STATE.source,
    headless: true,
    crawl_websites: true,
    draft_emails: true,
    preset_id: STATE.activePresetId,
  };

  const res = await fetch("/api/scout/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showToast(err.detail || "Could not start scout job");
  }
}

async function stopPipeline() {
  await fetch("/api/scout/stop", { method: "POST" });
}

async function processPendingLeads() {
  const res = await fetch("/api/leads/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ crawl_websites: true, draft_emails: true }),
  });
  const data = await res.json();
  if (data.message) showToast(data.message);
}

async function clearAllLeads() {
  if (!STATE.leads.length) return;
  if (!confirm("Delete all leads from local storage?")) return;
  await fetch("/api/leads", { method: "DELETE" });
  STATE.leads = [];
  STATE.activeLeadId = null;
  closeInspector();
  renderLeads();
  renderMapPins();
}

/* LEADS TABLE */
function renderLeads() {
  const search = (document.getElementById("inp-search").value || "").toLowerCase().trim();
  const onlyEmail = document.getElementById("chk-has-email").checked;

  const filtered = STATE.leads.filter((l) => {
    if (STATE.statusFilter !== "all" && l.status !== STATE.statusFilter) return false;
    if (onlyEmail && !l.email) return false;
    if (search) {
      const hay = `${l.name} ${l.email} ${l.category} ${l.address} ${l.offerings} ${l.signals}`.toLowerCase();
      if (!hay.includes(search)) return false;
    }
    return true;
  });

  const tbody = document.getElementById("leads-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-state">No leads found. Enter a query above and click <strong>Scout &amp; Pitch</strong>.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((l) => {
      const selected = l.id === STATE.activeLeadId ? "selected" : "";
      const primaryEmail = l.email ? l.email.split(",")[0].trim() : "";
      const subMeta = [l.category, l.address || l.location_label].filter(Boolean).join(" · ");
      const tags = [l.offerings, l.signals].filter(Boolean).join(" · ");

      return `
        <tr class="${selected}" onclick="selectLead(${l.id})">
          <td>
            <div class="cell-title">${escapeHtml(l.name)}</div>
            <div class="cell-sub">${escapeHtml(subMeta)}</div>
          </td>
          <td>
            ${
              primaryEmail
                ? `<div class="cell-mono">${escapeHtml(primaryEmail)}</div>`
                : `<div class="cell-sub">No email</div>`
            }
            ${
              l.website
                ? `<div class="cell-sub">${escapeHtml(
                    l.website.replace(/^https?:\/\/(www\.)?/, "").split("/")[0]
                  )}</div>`
                : ""
            }
          </td>
          <td>
            <div class="cell-sub">${escapeHtml(tags || "—")}</div>
          </td>
          <td>
            ${
              l.ai_fit_score
                ? `<span class="badge ${l.ai_fit_score >= 75 ? "badge-fit-high" : ""}">${
                    l.ai_fit_score
                  }%</span>`
                : `<span class="cell-sub">—</span>`
            }
          </td>
          <td>
            <span class="badge ${
              l.status === "drafted" ? "badge-status-drafted" : ""
            }">${escapeHtml(l.status)}</span>
          </td>
        </tr>
      `;
    })
    .join("");
}

/* INSPECTOR */
function selectLead(id) {
  STATE.activeLeadId = id;
  renderLeads();
  const lead = STATE.leads.find((l) => l.id === id);
  if (lead) {
    populateInspector(lead);
    document.getElementById("inspector-pane").classList.remove("hidden");
  }
}

function closeInspector() {
  STATE.activeLeadId = null;
  document.getElementById("inspector-pane").classList.add("hidden");
  renderLeads();
}

function populateInspector(lead) {
  document.getElementById("ins-name").textContent = lead.name;
  document.getElementById("ins-source").textContent =
    lead.source === "places_api" ? "Places API" : "Playwright";

  const metaParts = [
    lead.category,
    lead.rating ? `★ ${lead.rating} (${lead.reviews_count || 0})` : "",
    lead.phone,
    lead.address,
  ].filter(Boolean);
  document.getElementById("ins-meta").textContent = metaParts.join(" · ");

  const webEl = document.getElementById("ins-website");
  if (lead.website) {
    const href = lead.website.startsWith("http") ? lead.website : `https://${lead.website}`;
    webEl.href = href;
    webEl.textContent = lead.website.replace(/^https?:\/\/(www\.)?/, "");
  } else {
    webEl.removeAttribute("href");
    webEl.textContent = "No website";
  }

  const tags = [
    ...(lead.offerings ? lead.offerings.split(",") : []),
    ...(lead.signals ? lead.signals.split(",") : []),
  ]
    .map((t) => t.trim())
    .filter(Boolean);
  document.getElementById("ins-signals").innerHTML = tags.length
    ? tags.map((t) => `<span class="badge">${escapeHtml(t)}</span>`).join("")
    : `<span class="cell-sub">No specific offerings or trust badges extracted</span>`;

  document.getElementById("ins-summary").textContent =
    lead.site_summary || "No website digest crawled yet.";

  document.getElementById("ins-fit").textContent = lead.ai_fit_score
    ? `${lead.ai_fit_score}% Fit`
    : "Pending";
  document.getElementById("ins-ai-summary").textContent =
    lead.ai_summary || "Click Redraft to analyze this business and generate a tailored email.";
  document.getElementById("ins-ai-angle").textContent =
    lead.ai_angle || "Buying angle will appear here once drafted.";
  document.getElementById("ins-ai-provider").textContent = lead.ai_provider || "";

  document.getElementById("ins-email").value = lead.email ? lead.email.split(",")[0].trim() : "";
  document.getElementById("ins-subject").value = lead.email_subject || "";
  document.getElementById("ins-body").value = lead.email_body || "";
}

async function reprocessActiveLead() {
  if (!STATE.activeLeadId) return;
  showToast("Crawling website & redrafting email...");
  const res = await fetch(`/api/leads/${STATE.activeLeadId}/process`, { method: "POST" });
  if (res.ok) {
    const data = await res.json();
    if (data.lead) upsertLocalLead(data.lead);
    showToast("Draft updated");
  }
}

async function saveLeadEdits() {
  if (!STATE.activeLeadId) return;
  const payload = {
    email: document.getElementById("ins-email").value.trim(),
    email_subject: document.getElementById("ins-subject").value.trim(),
    email_body: document.getElementById("ins-body").value.trim(),
  };
  const res = await fetch(`/api/leads/${STATE.activeLeadId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    const data = await res.json();
    if (data.lead) upsertLocalLead(data.lead);
    showToast("Saved draft");
  }
}

async function copyEmailDraft() {
  const subj = document.getElementById("ins-subject").value.trim();
  const body = document.getElementById("ins-body").value.trim();
  const full = subj ? `Subject: ${subj}\n\n${body}` : body;
  if (!full) return;
  await navigator.clipboard.writeText(full);
  showToast("Copied email to clipboard");
}

function openMailClient() {
  const to = document.getElementById("ins-email").value.trim();
  const subj = encodeURIComponent(document.getElementById("ins-subject").value.trim());
  const body = encodeURIComponent(document.getElementById("ins-body").value.trim());
  window.open(`mailto:${to}?subject=${subj}&body=${body}`, "_blank");
}

/* SETTINGS MODAL */
function openSettingsModal() {
  const presetSelect = document.getElementById("set-preset");
  presetSelect.innerHTML =
    `<option value="">Global (No Preset)</option>` +
    STATE.presets
      .map(
        (p) =>
          `<option value="${escapeAttr(p.id)}" ${
            p.id === STATE.activePresetId ? "selected" : ""
          }>${escapeHtml(p.name)}</option>`
      )
      .join("");

  populateOfferFields(STATE.offerProfile);

  document.getElementById("gmaps-key-hint").textContent = STATE.config.has_google_maps_key
    ? `(Configured: ${STATE.config.google_maps_key_hint})`
    : "(Not set)";
  document.getElementById("set-gmaps-key").value = "";

  document.getElementById("set-llm-provider").value = STATE.config.llm_provider || "groq";
  document.getElementById("set-llm-model").value = STATE.config.llm_model || "";
  document.getElementById("set-llm-url").value = STATE.config.llm_base_url || "";
  document.getElementById("llm-key-hint").textContent = STATE.config.has_llm_key
    ? `(Configured: ${STATE.config.llm_key_hint})`
    : "(Not set)";
  document.getElementById("set-llm-key").value = "";
  document.getElementById("ai-test-msg").textContent = "";

  populateModelSuggestions();
  document.getElementById("settings-modal").classList.remove("hidden");
}

function closeSettingsModal() {
  document.getElementById("settings-modal").classList.add("hidden");
}

function populateOfferFields(o) {
  document.getElementById("set-company").value = o.company_name || "";
  document.getElementById("set-sender").value = o.sender_name || "";
  document.getElementById("set-role").value = o.sender_role || "";
  document.getElementById("set-tone").value = o.tone || "";
  document.getElementById("set-product").value = o.product_name || "";
  document.getElementById("set-value").value = o.value_proposition || "";
  document.getElementById("set-cta").value = o.call_to_action || "";
}

function handlePresetChange() {
  const pid = document.getElementById("set-preset").value;
  const pack = STATE.presets.find((p) => p.id === pid);
  if (pack && pack.offer_template) {
    populateOfferFields(pack.offer_template);
  }
}

function handleProviderChange() {
  const prov = document.getElementById("set-llm-provider").value;
  const preset = STATE.config.provider_presets?.[prov];
  if (preset) {
    document.getElementById("set-llm-model").value = preset.default_model || "";
    document.getElementById("set-llm-url").value = preset.base_url || "";
  }
  populateModelSuggestions();
}

function populateModelSuggestions() {
  const prov = document.getElementById("set-llm-provider").value;
  const models = STATE.config.provider_presets?.[prov]?.models || [];
  document.getElementById("llm-model-suggestions").innerHTML = models
    .map((m) => `<option value="${escapeAttr(m)}"></option>`)
    .join("");
}

async function testAIConnection() {
  const msgEl = document.getElementById("ai-test-msg");
  msgEl.textContent = "Testing...";
  const payload = {
    llm_provider: document.getElementById("set-llm-provider").value,
    llm_model: document.getElementById("set-llm-model").value.trim(),
    llm_base_url: document.getElementById("set-llm-url").value.trim(),
  };
  const keyVal = document.getElementById("set-llm-key").value.trim();
  if (keyVal) payload.llm_api_key = keyVal;

  const res = await fetch("/api/ai/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  msgEl.textContent = data.message || "";
}

async function saveSettings() {
  const payload = {
    active_preset: document.getElementById("set-preset").value,
    llm_provider: document.getElementById("set-llm-provider").value,
    llm_model: document.getElementById("set-llm-model").value.trim(),
    llm_base_url: document.getElementById("set-llm-url").value.trim(),
    offer_profile: {
      company_name: document.getElementById("set-company").value.trim(),
      sender_name: document.getElementById("set-sender").value.trim(),
      sender_role: document.getElementById("set-role").value.trim(),
      tone: document.getElementById("set-tone").value.trim(),
      product_name: document.getElementById("set-product").value.trim(),
      value_proposition: document.getElementById("set-value").value.trim(),
      call_to_action: document.getElementById("set-cta").value.trim(),
    },
  };

  const gmapsKey = document.getElementById("set-gmaps-key").value.trim();
  if (gmapsKey) payload.google_maps_api_key = gmapsKey;

  const llmKey = document.getElementById("set-llm-key").value.trim();
  if (llmKey) payload.llm_api_key = llmKey;

  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    const data = await res.json();
    STATE.config = data.config;
    STATE.offerProfile = data.offer_profile;
    STATE.activePresetId = data.active_preset || "";
    if (gmapsKey) setMapSource("places_api");
    applyActivePresetUI();
    closeSettingsModal();
    showToast("Settings saved");
  }
}

/* UTILITIES */
function toggleExportMenu(e) {
  e.stopPropagation();
  document.getElementById("export-menu").classList.toggle("hidden");
}

function toggleTheme() {
  const root = document.documentElement;
  const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
  root.setAttribute("data-theme", next);
  localStorage.setItem("pinpitch_theme", next);
}

let toastTimer = null;
function showToast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function escapeAttr(s) {
  return String(s || "").replace(/'/g, "\\'").replace(/"/g, "&quot;");
}
