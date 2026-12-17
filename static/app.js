const state = {
  sources: [],
  exports: [],
  music: [],
  activeVideo: null,
  secondaryFilename: "",
  camX: 0.015,
  camY: 0.66,
  camW: 0.26,
  camH: 0.32,
  camPos: "bottom",
  clipStart: 0,
  clipEnd: 15,
  framing: "blur_center",
  panX: 0.5,
  brightness: 0,
  contrast: 1,
  saturation: 1,
  speed: 1,
  origVolume: 1,
  musicFilename: "",
  musicVolume: 0.35,
  hookText: "",
  hookColor: "#FFFFFF",
  hookBg: true,
  hookSize: 56,
  watermark: "@ViceClipsrs",
  watermarkSize: 32,
  subColor: "#FFE600",
  subStyle: "outline",
  subSize: 96,
  subtitles: [],
  queue: [],
  previewMode: "vertical",
  activeJobId: null,
  _pollTimer: null,
  isEditingClip: false,
  editingInfo: null,
  hasCookies: false,
  cookiesHasAuth: false,
  cookiesWarning: "",
  quota: { used_bytes: 0, limit_bytes: 1024 * 1024 * 1024, used_mb: 0, limit_mb: 1024, used_pct: 0, exceeded: false },
  serverHealth: { saturated: false, overloaded: false, busy_jobs: 0, message: "" },
  pendingMagicTitleHint: "",
  pendingMagicStreamer: "",
  editingStreamerName: "",
  siteVolume: (() => {
    const rawV = localStorage.getItem("viceclips_vol");
    if (rawV === null || rawV === "") return 0.30;
    const v = Number(rawV);
    return Number.isFinite(v) && v >= 0 && v <= 1 ? v : 0.30;
  })(),
  siteMuted: localStorage.getItem("viceclips_muted") === "1",
  exportsFilter: "ALL",
  exportsQuery: "",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeUrl(val) {
  const s = String(val ?? "").trim();
  if (s.startsWith("/") || s.startsWith("https://") || s.startsWith("http://")) return esc(s);
  return "#";
}

async function copyText(text) {
  const val = String(text ?? "");
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(val);
      return true;
    }
  } catch (_) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = val;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    return true;
  } catch (_) {
    return false;
  }
}

function applySiteVolume() {
  const vol = Math.max(0, Math.min(1, Number(state.siteVolume) || 0));
  const muted = Boolean(state.siteMuted) || vol === 0;
  $$("video").forEach((v) => {
    if (v.id === "bg-blur-video" || v.id === "secondary-video") return;
    v.volume = vol;
    v.muted = muted;
  });
  const slider = $("#site-volume-slider");
  const pct = $("#site-volume-pct");
  const btn = $("#btn-site-mute");
  if (slider) slider.value = String(Math.round(vol * 100));
  if (pct) pct.textContent = muted ? "0%" : `${Math.round(vol * 100)}%`;
  if (btn) btn.textContent = muted ? "🔇" : vol <= 0.35 ? "🔈" : vol <= 0.7 ? "🔉" : "🔊";
}

function toast(msg, isError = false) {
  const el = document.createElement("div");
  el.className = `toast ${isError ? "error" : ""}`;
  el.textContent = msg;
  $("#toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function fmtTime(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1).padStart(4, "0");
  return `${String(m).padStart(2, "0")}:${s}`;
}

function fmtBytes(bytes) {
  if (!bytes) return "0 MB";
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${(bytes / 1024).toFixed(0)} KB`;
}

function fmtDurationWords(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `${m}m ${rem}s` : `${m}m`;
}

function setEditorStatus(cls, html) {
  const box = $("#editor-action-status");
  if (!box) return;
  if (!html) {
    box.className = "magic-job-status hidden";
    box.innerHTML = "";
    return;
  }
  box.className = `magic-job-status ${cls}`.trim();
  box.innerHTML = html;
}

async function withButtonLoading(btn, busyLabel, estSec, asyncFn, statusSelector = null) {
  const origHtml = btn ? btn.innerHTML : "";
  const origDisabled = btn ? btn.disabled : false;
  const startedAt = Date.now();
  const statusBox = statusSelector ? $(statusSelector) : null;

  const tick = () => {
    const elapsed = Math.max(1, Math.round((Date.now() - startedAt) / 1000));
    const est = Number(estSec) || 0;
    const remTxt = est > 0 ? (elapsed < est ? ` • ~${est - elapsed}s` : " • casi listo...") : "";
    const shortTimer = `${elapsed}s${est > 0 ? `/~${est}s` : ""}`;
    if (btn) btn.textContent = `⏳ ${busyLabel} (${shortTimer})`;
    if (statusBox) {
      const pct = est > 0 ? Math.min(94, Math.max(8, Math.round((elapsed / est) * 90))) : 55;
      statusBox.className = "magic-job-status";
      statusBox.innerHTML = `
        <div style="display:flex;justify-content:space-between;gap:8px;font-size:13px;">
          <span>⏳ <strong>${esc(busyLabel)}</strong></span>
          <span style="color:var(--cyan);font-weight:700;">${elapsed}s${esc(remTxt)}</span>
        </div>
        <div class="magic-progress-track"><div class="magic-progress-fill" style="width:${pct}%"></div></div>`;
    }
  };

  if (btn) btn.disabled = true;
  tick();
  const timer = setInterval(tick, 500);
  try {
    const out = await asyncFn();
    const totalSec = Math.max(1, Math.round((Date.now() - startedAt) / 1000));
    if (statusBox) {
      statusBox.className = "magic-job-status is-done";
      statusBox.innerHTML = `✅ <strong>${esc(busyLabel)} completado</strong> en ${totalSec}s`;
    }
    return out;
  } catch (err) {
    if (statusBox) {
      statusBox.className = "magic-job-status is-error";
      statusBox.innerHTML = `❌ <strong>Error:</strong> ${esc(err.message || "Falló la operación")}`;
    }
    throw err;
  } finally {
    clearInterval(timer);
    if (btn) {
      btn.disabled = origDisabled;
      btn.innerHTML = origHtml;
    }
  }
}

let _maintenancePollTimer = null;

function showFullscreenError(title, message) {
  const modal = $("#fullscreen-error-modal");
  const titleEl = $("#fs-error-title");
  const msgEl = $("#fs-error-message");
  if (!modal) {
    return toast(`${title}: ${message}`, true);
  }
  if (titleEl) titleEl.textContent = title || "No se pudo completar la acción";
  if (msgEl) msgEl.textContent = message || "Ocurrió un error inesperado.";
  modal.classList.remove("hidden");
}

function closeFullscreenError() {
  $("#fullscreen-error-modal")?.classList.add("hidden");
}

function setMaintenanceBanner(active) {
  const banner = $("#maintenance-banner");
  if (banner) {
    banner.classList.toggle("hidden", !active);
  }
  if (active && !_maintenancePollTimer) {
    _maintenancePollTimer = setInterval(checkMaintenanceHeartbeat, 5000);
  } else if (!active && _maintenancePollTimer) {
    clearInterval(_maintenancePollTimer);
    _maintenancePollTimer = null;
  }
}

async function checkMaintenanceHeartbeat() {
  try {
    const res = await fetch("/api/health?_=" + Date.now(), { cache: "no-store" });
    if (res.status === 502 || res.status === 503) {
      setMaintenanceBanner(true);
      return;
    }
    const data = await res.json().catch(() => ({}));
    setMaintenanceBanner(Boolean(data && data.maintenance));
    if (data && data.public_sessions === false) {
      const qPill = $("#topbar-quota-pill");
      if (qPill) qPill.innerHTML = `💻 <span>PC Local (Sin límite)</span>`;
      $("#storage-info-box")?.classList.add("hidden");
    }
  } catch (_) {
    setMaintenanceBanner(true);
  }
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 502 || res.status === 503) {
    setMaintenanceBanner(true);
    throw new Error(data.detail || "🛠️ Trabajando en actualizaciones; intenta de nuevo en unos segundos.");
  }
  if (!res.ok) {
    throw new Error(data.detail || `Error ${res.status}`);
  }
  return data;
}

function switchTab(tabName) {
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "publish") {
    renderExportsGallery();
    renderPublishSources();
  }
}

function switchCreatorMode(mode = "upload") {
  const isDiscover = mode === "discover";
  if (document.activeElement && document.activeElement.classList?.contains("creator-mode-tab")) {
    document.activeElement.blur();
  }
  $$("#creator-mode-tabs .creator-mode-tab").forEach((btn) => {
    const active = btn.dataset.creatorMode === mode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  $("#creator-pane-upload")?.classList.toggle("hidden", isDiscover);
  $("#creator-pane-discover")?.classList.toggle("hidden", !isDiscover);
}

function fmtViews(n) {
  const num = Number(n) || 0;
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}K`;
  return String(num);
}

function renderQuotaAndServerHealth(quota, serverHealth) {
  if (quota) state.quota = quota;
  if (serverHealth) state.serverHealth = serverHealth;

  const q = state.quota || {};
  const sh = state.serverHealth || {};

  const banner = $("#server-saturation-banner");
  if (banner) {
    if (sh.saturated && sh.message) {
      banner.className = `server-banner${sh.overloaded ? " is-overloaded" : ""}`;
      banner.innerHTML = `<span>${esc(sh.message)}</span><button type="button" class="btn btn-xs btn-secondary" id="btn-refresh-server-health">🔄 Actualizar estado</button>`;
      $("#btn-refresh-server-health")?.addEventListener("click", () => refreshLibrary(true));
    } else {
      banner.className = "server-banner hidden";
      banner.innerHTML = "";
    }
  }

  const usedMb = Number(q.used_mb || 0).toFixed(1);
  const topQuotaEl = $("#topbar-quota-text");
  if (topQuotaEl) topQuotaEl.textContent = `${Math.round(Number(q.used_mb || 0))} / 1024 MB`;
  const pct = Math.min(100, Number(q.used_pct || 0));
  const full = Boolean(q.exceeded);
  const html = `
    <div class="quota-head">
      <span>💾 <strong>Tu espacio (límite 1 GB por persona):</strong> ${usedMb} MB / 1024 MB (${pct.toFixed(0)}%)</span>
      ${q.used_bytes > 0 ? `<button type="button" class="btn btn-xs btn-danger-soft" data-clear-all-lib="1" title="Borra todos tus videos y clips de esta sesión para liberar espacio">🗑 Borrar todo y liberar espacio</button>` : ""}
    </div>
    <div class="quota-track"><div class="quota-fill" style="width:${pct}%"></div></div>
    ${full ? `<div style="margin-top:7px; font-size:12.5px; color:#ffb4bc; font-weight:700;">⚠️ ¡Alcanzaste tu límite de 1 GB! Tienes que borrar videos o clips anteriores si no, no podrás seguir creando o subiendo clips.</div>` : ""}
  `;
  ["#user-quota-bar", "#publish-quota-bar"].forEach((sel) => {
    const el = $(sel);
    if (!el) return;
    el.className = `quota-bar-wrap${full ? " is-full" : ""}`;
    el.innerHTML = html;
    el.querySelector("[data-clear-all-lib]")?.addEventListener("click", async () => {
      if (!confirm("¿Borrar todos tus videos y clips guardados en esta sesión para liberar tu 1 GB?")) return;
      try {
        await api("/api/library/clear-all", { method: "DELETE" });
        if ($("#magic-source-select")) $("#magic-source-select").value = "";
        renderMagicUploadReady(null);
        toast("✔ Espacio liberado (0 MB / 1 GB)");
        await refreshLibrary();
      } catch (err) {
        toast(err.message, true);
      }
    });
  });
}

// ---------------- LIBRARY & EXPLORE ----------------
async function refreshLibrary(showToast = false) {
  try {
    const data = await api("/api/library");
    state.sources = data.sources || [];
    state.exports = data.exports || [];
    state.music = data.music || [];
    renderQuotaAndServerHealth(data.quota, data.server_health);
    renderSourceLibrary();
    renderPublishSources();
    renderSecondarySelectors();
    renderMusicSelect();
    renderExportsGallery();
    $("#exports-count").textContent = String(state.exports.length);

    if (!state.activeVideo && state.sources.length > 0) {
      loadVideoIntoEditor(state.sources[0], false);
    }
    if (showToast === true) toast("🔄 Estado y biblioteca actualizados");
  } catch (err) {
    toast(err.message, true);
  }
}

function renderSourceLibrary() {
  const box = $("#source-library");
  if (!state.sources.length) {
    box.innerHTML = `<div class="empty-state">Todavía no has importado videos.</div>`;
    return;
  }
  box.innerHTML = state.sources
    .map(
      (v) => `
      <div class="lib-item">
        <img src="${safeUrl(v.thumbnail)}" alt="" />
        <div class="lib-info">
          <div class="lib-name" title="${esc(v.filename)}">${esc(v.filename)}</div>
          <div class="lib-meta">${fmtTime(v.duration)} • ${Number(v.width) || 0}×${Number(v.height) || 0} • ${fmtBytes(v.size_bytes)}</div>
        </div>
        <button class="btn btn-xs btn-cyan" data-use-src="${esc(v.filename)}" title="Seleccionar en Modo Rápido para editar automáticamente">⚡ Usar</button>
        <a class="btn btn-xs btn-secondary" href="${safeUrl(v.url)}?download=1" download="${esc(v.filename)}" title="Guardar video en tu PC">⬇</a>
        <button class="btn btn-xs btn-danger-soft" data-del-src="${esc(v.filename)}" title="Eliminar">✕</button>
      </div>`
    )
    .join("");

  box.querySelectorAll("[data-use-src]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const fn = btn.dataset.useSrc;
      const vid = state.sources.find((s) => s.filename === fn);
      if (!vid) return;
      if ($("#magic-url")) $("#magic-url").value = "";
      if ($("#magic-source-select")) $("#magic-source-select").value = fn;
      renderMagicUploadReady(vid);
      renderMagicUploadedChips();
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(`✔ Seleccionado "${fn}". Pulsa '✨ Crear Shorts' arriba.`);
    });
  });

  box.querySelectorAll("[data-del-src]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/library/source/${encodeURIComponent(btn.dataset.delSrc)}`, { method: "DELETE" });
      toast("Video eliminado de la biblioteca");
      refreshLibrary();
    });
  });
}

function renderMusicSelect() {
  const sel = $("#music-select");
  const magicMusic = $("#magic-music-select");
  const prev = state.musicFilename;
  const opts = state.music
    .map((m) => `<option value="${esc(m.filename)}">${m.custom ? "🎵 " : ""}${esc(m.filename)}</option>`)
    .join("");
  if (sel) {
    sel.innerHTML = `<option value="">Sin música adicional</option>` + opts;
    if (state.music.some((m) => m.filename === prev)) {
      sel.value = prev;
    } else {
      state.musicFilename = "";
    }
  }
  if (magicMusic) {
    const prevMag = magicMusic.value;
    magicMusic.innerHTML = `<option value="">Beat Viral sin Copyright (Por defecto)</option>` + opts;
    if (state.music.some((m) => m.filename === prevMag)) {
      magicMusic.value = prevMag;
    }
  }
}

function flashCopyBtn(btn, ok) {
  if (!btn || !ok) return;
  const orig = btn.dataset.origHtml || btn.innerHTML;
  btn.dataset.origHtml = orig;
  btn.innerHTML = "✅ ¡Copiado!";
  clearTimeout(btn._copyFlashTimer);
  btn._copyFlashTimer = setTimeout(() => {
    btn.innerHTML = orig;
  }, 1500);
}

function renderExportsGallery() {
  const box = $("#exports-gallery");
  const chipsBox = $("#exports-filter-chips");
  const dlAllBtn = $("#btn-download-all-exports");
  if (dlAllBtn) dlAllBtn.classList.toggle("hidden", state.isEditingClip || state.exports.length < 2);

  if (chipsBox) {
    const counts = {};
    state.exports.forEach((v) => {
      const s = (v.streamer_name || "Otros").trim() || "Otros";
      counts[s] = (counts[s] || 0) + 1;
    });
    const streamers = Object.keys(counts);
    if (state.exportsFilter !== "ALL" && !counts[state.exportsFilter]) {
      state.exportsFilter = "ALL";
    }
    chipsBox.innerHTML = [
      `<button class="chip ${state.exportsFilter === "ALL" ? "active" : ""}" data-exp-filter="ALL">Todos (${state.exports.length})</button>`,
      ...streamers.map(
        (s) =>
          `<button class="chip ${state.exportsFilter === s ? "active" : ""}" data-exp-filter="${esc(s)}">${esc(s)} (${counts[s]})</button>`
      ),
    ].join("");
    chipsBox.querySelectorAll("[data-exp-filter]").forEach((ch) => {
      ch.addEventListener("click", () => {
        state.exportsFilter = ch.dataset.expFilter;
        renderExportsGallery();
      });
    });
  }

  if (state.isEditingClip) {
    const ed = state.editingInfo || {};
    const pct = Math.round(ed.progress || 5);
    const etaStr = ed.eta_sec ? `~${fmtDurationWords(ed.eta_sec)}` : "calculando...";
    const elapStr = ed.elapsed_sec ? fmtDurationWords(ed.elapsed_sec) : "0s";
    box.innerHTML = `
      <div class="exports-lock-card">
        <div style="font-size:28px; margin-bottom:6px;">🔒⏳</div>
        <h3 style="margin:0 0 6px; font-size:18px;">Editando tu video en 1080×1920...</h3>
        <p class="muted" style="margin:0 0 12px; font-size:13.5px;">
          Para que no veas el video sin editar ni con resolución errónea, <strong>se desbloquea automáticamente al terminar la edición</strong>.
        </p>
        <div style="max-width:480px; margin:0 auto; text-align:left;">
          <div style="display:flex; justify-content:space-between; font-size:13px; margin-bottom:6px;">
            <span>⚡ <strong>${esc(ed.message || "Procesando y renderizando...")}</strong></span>
            <span style="color:var(--cyan); font-weight:700;">${pct}%</span>
          </div>
          <div class="magic-progress-track"><div class="magic-progress-fill" style="width:${Math.max(4, Math.min(100, pct))}%"></div></div>
          <div class="small muted" style="margin-top:8px; display:flex; justify-content:space-between;">
            <span>⏱ Tiempo estimado restante: <strong style="color:var(--text);">${esc(etaStr)}</strong></span>
            <span>Transcurrido: ${esc(elapStr)}</span>
          </div>
        </div>
      </div>`;
    return;
  }

  if (!state.exports.length) {
    box.innerHTML = `<div class="empty-state">Aún no has editado clips. Ve a <strong>⚡ 1. Clipear Gratis</strong> para crear tus Shorts en 1080×1920.</div>`;
    return;
  }

  const q = (state.exportsQuery || "").trim().toLowerCase();
  const indexed = state.exports
    .map((v, idx) => ({ v, idx }))
    .filter(({ v }) => {
      const s = (v.streamer_name || "Otros").trim() || "Otros";
      if (state.exportsFilter !== "ALL" && s !== state.exportsFilter) return false;
      if (!q) return true;
      return `${v.title || ""} ${v.streamer_name || ""} ${v.filename || ""}`.toLowerCase().includes(q);
    });

  if (!indexed.length) {
    box.innerHTML = `<div class="empty-state">Ningún clip coincide con ese filtro o búsqueda.</div>`;
    return;
  }

  box.innerHTML = indexed
    .map(({ v, idx }) => {
      const safeTitle = esc(v.title || v.filename);
      const coverHtml = v.cover_url
        ? `<div style="position:relative; aspect-ratio:9/16; background:#000;">
             <img src="${safeUrl(v.cover_url)}?t=${Math.floor(v.mtime || 0)}" style="width:100%;height:100%;object-fit:cover;" alt="Miniatura" />
             <a class="btn btn-xs btn-secondary" href="${safeUrl(v.cover_url)}?download=1" download="${esc(v.cover_filename || "miniatura.jpg")}" style="position:absolute;right:6px;bottom:6px;">⬇ Miniatura</a>
           </div>`
        : "";
      return `
      <div class="export-card">
        <div style="display:grid; grid-template-columns:${v.cover_url ? "1fr 1fr" : "1fr"}; gap:2px; background:#000;">
          <video src="${safeUrl(v.url)}" ${v.thumbnail ? `poster="${safeUrl(v.thumbnail)}?t=${Math.floor(v.mtime || 0)}"` : ""} data-open-clip-modal="${idx}" controls preload="metadata" playsinline title="Clic en 'Ver 1080×1920' para pantalla vertical completa"></video>
          ${coverHtml}
        </div>
        <div class="export-card-body">
          <div style="display:flex; gap:6px; align-items:center;">
            <input type="text" class="small" data-exp-title="${idx}" value="${safeTitle}" style="flex:1; padding:6px 8px; font-weight:700;" title="Título del Short (editable)" />
            <button class="btn btn-xs btn-secondary" data-copy-title="${idx}" title="Copiar título">📋 Título</button>
          </div>
          <div class="lib-meta">${v.streamer_name ? `<strong>${esc(v.streamer_name)}</strong> • ` : ""}${fmtTime(v.duration)} • <strong>${Number(v.width) || 1080}×${Number(v.height) || 1920}</strong> • ${fmtBytes(v.size_bytes)}</div>
          <div style="display:flex; gap:6px; align-items:flex-start;">
            <textarea class="exp-desc-box" data-exp-desc="${idx}" rows="3" title="Descripción y hashtags (editable)">${esc(v.description || `${v.title || "Clip viral"}\n\n${v.hashtags || "#Shorts #Clips #Viral"}`)}</textarea>
            <button class="btn btn-xs btn-secondary" data-copy-desc="${idx}" title="Copiar descripción y hashtags" style="white-space:nowrap;">📋 Desc</button>
          </div>
          <div class="export-actions">
            <button class="btn btn-xs btn-cyan" style="flex:1;" data-open-clip-modal="${idx}" title="Abrir reproductor en formato real 1080×1920">📱 Ver 1080×1920</button>
            <button class="btn btn-xs btn-secondary" data-retouch-exp="${idx}" title="Editar recorte, encuadre, título, subtítulos o música si falta algo">✏ Editar Clip</button>
          </div>
          <div class="export-actions">
            <a class="btn btn-xs btn-primary" style="flex:1; text-align:center;" href="${safeUrl(v.url)}?download=1" download="${esc(v.filename)}">⬇ Descargar Video (.mp4)</a>
            <button class="btn btn-xs btn-pink" data-easy-up="${esc(v.filename)}" data-exp-idx="${idx}" title="Copia título + descripción al portapapeles">📋 Copiar Todo</button>
            <button class="btn btn-xs btn-danger-soft" data-del-exp="${esc(v.filename)}" title="Eliminar clip">✕</button>
          </div>
        </div>
      </div>`;
    })
    .join("");

  box.querySelectorAll("[data-open-clip-modal]").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (el.tagName === "VIDEO" && e.offsetY > el.clientHeight - 42) return;
      openClipPreviewModal(Number(el.dataset.openClipModal));
    });
  });

  box.querySelectorAll("[data-retouch-exp]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const v = state.exports[Number(btn.dataset.retouchExp)];
      if (!v) return;
      openExportInEditor(v);
    });
  });

  box.querySelectorAll("[data-exp-title]").forEach((inp) => {
    inp.addEventListener("change", async () => {
      const i = Number(inp.dataset.expTitle);
      const v = state.exports[i];
      if (!v) return;
      const val = inp.value.trim();
      v.title = val;
      try {
        await api(`/api/exports/${encodeURIComponent(v.filename)}/metadata`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: val }),
        });
        toast("💾 Título guardado");
      } catch (_) {}
    });
  });

  box.querySelectorAll("[data-exp-desc]").forEach((ta) => {
    ta.addEventListener("change", async () => {
      const i = Number(ta.dataset.expDesc);
      const v = state.exports[i];
      if (!v) return;
      const val = ta.value;
      v.description = val;
      try {
        await api(`/api/exports/${encodeURIComponent(v.filename)}/metadata`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ description: val }),
        });
        toast("💾 Descripción guardada");
      } catch (_) {}
    });
  });

  box.querySelectorAll("[data-copy-title]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const i = Number(btn.dataset.copyTitle);
      const inp = box.querySelector(`[data-exp-title="${i}"]`);
      const txt = inp ? inp.value : (state.exports[i]?.title || "");
      const ok = await copyText(txt);
      flashCopyBtn(btn, ok);
      toast(ok ? "✔ Título copiado al portapapeles" : "No se pudo copiar automático, usa Ctrl+C", !ok);
    });
  });

  box.querySelectorAll("[data-copy-desc]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const i = Number(btn.dataset.copyDesc);
      const ta = box.querySelector(`[data-exp-desc="${i}"]`);
      const v = state.exports[i];
      const desc = ta ? ta.value : (v?.description || `${v?.title || "Clip viral"}\n\n#Shorts #Clips #Viral`);
      const ok = await copyText(desc);
      flashCopyBtn(btn, ok);
      toast(ok ? "✔ Descripción y hashtags copiados" : "No se pudo copiar automático, usa Ctrl+C", !ok);
    });
  });

  box.querySelectorAll("[data-gen-pack]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fn = btn.dataset.genPack;
      toast("Generando miniatura viral y textos...");
      try {
        await api(`/api/exports/${encodeURIComponent(fn)}/generate-pack`, { method: "POST" });
        toast("✔ Miniatura y título listos");
        refreshLibrary();
      } catch (err) {
        toast(err.message, true);
      }
    });
  });

  box.querySelectorAll("[data-easy-up]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const i = Number(btn.dataset.expIdx);
      const v = state.exports[i] || {};
      const inp = box.querySelector(`[data-exp-title="${i}"]`);
      const ta = box.querySelector(`[data-exp-desc="${i}"]`);
      const title = (inp ? inp.value.trim() : "") || v.title || "Clip viral";
      const desc = (ta ? ta.value.trim() : "") || v.description || `${title}\n\n#GTA6 #GTAVI #Shorts #ViceCity`;
      const ok = await copyText(`${title}\n\n${desc}`);
      flashCopyBtn(btn, ok);
      toast(ok ? "✔ Título y descripción copiados. ¡Descarga el video y súbelo a YouTube/TikTok!" : "Copia manual con Ctrl+C", !ok);
    });
  });

  box.querySelectorAll("[data-yt-up]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fn = btn.dataset.ytUp;
      const i = Number(btn.dataset.expIdx);
      const v = state.exports[i] || {};
      const inp = box.querySelector(`[data-exp-title="${i}"]`);
      const title = (inp ? inp.value.trim() : "") || v.title || "Momento brutal de GTA 6 #Shorts";
      const description = v.description || `${title}\n\n#GTA6 #GTAVI #Shorts #ViceCity #RockstarGames`;
      toast("Subiendo clip + miniatura a YouTube Shorts...");
      try {
        const res = await api(`/api/exports/${encodeURIComponent(fn)}/upload-youtube`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title,
            description,
            privacy: $("#auto-yt-privacy")?.value || "private",
          }),
        });
        toast(`Publicado en YouTube: ${res.url || res.video_id}`);
      } catch (err) {
        toast(err.message, true);
        if (err.message.toLowerCase().includes("autorizado")) {
          switchTab("autopilot");
        }
      }
    });
  });

  box.querySelectorAll("[data-del-exp]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/library/export/${encodeURIComponent(btn.dataset.delExp)}`, { method: "DELETE" });
      toast("Clip eliminado");
      refreshLibrary();
    });
  });
}

function isVodReplayUrl(raw) {
  const low = String(raw || "").trim().toLowerCase();
  if (!low) return false;
  if (/twitch\.tv\/videos\//.test(low) || /kick\.com\/[^/]+\/videos\//.test(low)) return true;
  if (/^https?:\/\/(?:www\.)?kick\.com\/(?!(?:categories|browse|clips?|videos|about|terms|privacy|api|stream|following|search)(?:[/?#]|$))[a-z0-9_-]{2,40}\/?(?:\?.*)?$/.test(low)) {
    return true;
  }
  if (low.includes(".m3u8") && (low.includes("kick.com") || low.includes("cloudfront.net") || low.includes("ttvnw.net"))) return true;
  return false;
}

let _kickLiveDebounce = null;
let _kickLiveLastAiredSec = 0;

function checkKickLiveUrlBadge(rawUrl) {
  const badge = $("#magic-live-badge");
  const btn30 = $("#btn-live-last30");
  const btnAll = $("#btn-live-all");
  clearTimeout(_kickLiveDebounce);
  const val = String(rawUrl || "").trim();
  const isKickChannel = /^https?:\/\/(?:www\.)?kick\.com\/(?!(?:categories|browse|clips?|videos|about|terms|privacy|api|stream|following|search)(?:[/?#]|$))[a-zA-Z0-9_-]{2,40}\/?(?:\?.*)?$/.test(val);
  if (!isKickChannel) {
    _kickLiveLastAiredSec = 0;
    if (badge) { badge.className = "magic-length-notice hidden"; badge.textContent = ""; }
    if (btn30) btn30.classList.add("hidden");
    if (btnAll) btnAll.classList.add("hidden");
    return;
  }
  if (badge) {
    badge.className = "magic-length-notice is-vod";
    badge.textContent = "🔎 Comprobando si ese canal de Kick está en directo ahora...";
  }
  _kickLiveDebounce = setTimeout(async () => {
    if (($("#magic-url")?.value.trim() || "") !== val) return;
    try {
      const data = await api(`/api/kick/live-status?url=${encodeURIComponent(val)}`);
      if (($("#magic-url")?.value.trim() || "") !== val) return;
      if (data.is_live) {
        const aired = Number(data.aired_duration_sec || 0);
        _kickLiveLastAiredSec = aired;
        const airedTxt = aired > 10 ? ` • ${fmtTime(aired)} emitidos ya` : "";
        const viewersTxt = data.viewers ? ` • 👁 ${fmtViews(data.viewers)} viendo` : "";
        if (badge) {
          badge.className = "magic-length-notice is-vod";
          badge.innerHTML = `🔴 <strong>EN DIRECTO ahora</strong> (${esc(data.channel)}${viewersTxt}${airedTxt}) — Buscaremos los picos con más hype sin esperar a que termine el stream.`;
        }
        if (btn30) btn30.classList.toggle("hidden", aired < 2100);
        if (btnAll) btnAll.classList.toggle("hidden", aired < 600);
        updateMagicClipCapacity(aired || 3600, true);
      } else if (data.has_latest_vod) {
        _kickLiveLastAiredSec = Number(data.latest_vod_dur || 0);
        if (badge) {
          badge.className = "magic-length-notice";
          badge.textContent = `📺 ${data.channel} no está en vivo ahora — Se usará su última repetición (${fmtTime(_kickLiveLastAiredSec)}).`;
        }
        if (btn30) btn30.classList.add("hidden");
        if (btnAll) btnAll.classList.add("hidden");
      } else {
        _kickLiveLastAiredSec = 0;
        if (badge) {
          badge.className = "magic-length-notice";
          badge.textContent = `⚠️ ${data.channel} no está en directo ahora ni tiene repeticiones públicas.`;
        }
      }
    } catch (_) {}
  }, 350);
}

function updateMagicClipCapacity(durationSec = 0, isVod = false) {
  const numSel = $("#magic-num-clips");
  const durSel = $("#magic-clip-dur");
  const notice = $("#magic-length-notice");
  const vodRow = $("#magic-vod-range-row");
  if (!numSel) return;

  const clipLen = Number(durSel?.value || 24);
  const dur = Number(durationSec) || 0;
  const vodActive = Boolean(isVod || dur >= 600);
  if (vodRow) vodRow.classList.toggle("hidden", !vodActive);

  let maxAllowed = 10;
  if (!vodActive && dur > 0) {
    const minStep = Math.max(11.0, clipLen * 0.70);
    maxAllowed = dur < 18.0 ? 1 : Math.min(10, Math.max(1, Math.floor(dur / minStep)));
  }

  Array.from(numSel.options).forEach((opt) => {
    const v = Number(opt.value || 1);
    const over = !vodActive && dur > 0 && v > maxAllowed;
    opt.disabled = over;
    if (!opt.dataset.baseLabel) opt.dataset.baseLabel = opt.textContent;
    opt.textContent = over ? `${opt.dataset.baseLabel} (video corto)` : opt.dataset.baseLabel;
  });

  if (Number(numSel.value) > maxAllowed) {
    numSel.value = String(maxAllowed);
  }
  if (vodActive && Number(numSel.value) < 4) {
    numSel.value = "6";
  }

  if (notice) {
    if (vodActive) {
      const durTxt = dur > 0 ? ` (${fmtTime(dur)})` : "";
      notice.className = "magic-length-notice is-vod";
      notice.textContent = `📺 Repetición larga de stream${durTxt}: puedes sacar hasta 10 Shorts de momentos distintos sin descargar todo el directo.`;
    } else if (dur > 0 && maxAllowed < 10) {
      notice.className = "magic-length-notice";
      notice.textContent = maxAllowed === 1
        ? `ℹ️ Este video dura ${Math.round(dur)}s (muy corto para dividirlo): limitado automáticamente a 1 Short para no repetir escenas.`
        : `ℹ️ Este video dura ${Math.round(dur)}s: permite hasta ${maxAllowed} Short(s) sin repetir momentos.`;
    } else {
      notice.className = "magic-length-notice hidden";
      notice.textContent = "";
    }
  }
  if (window._syncStudioMock) window._syncStudioMock();
}

function renderClipCardsInto(box, items) {
  if (!box) return;
  if (!items || !items.length) {
    box.innerHTML = `<div class="empty-state">No se encontraron clips o repeticiones en este momento.</div>`;
    return;
  }
  box.innerHTML = items
    .map(
      (it, idx) => `
      <div class="kt-card">
        <div class="kt-thumb">
          ${it.thumbnail ? `<img src="${safeUrl(it.thumbnail)}" alt="" referrerpolicy="no-referrer" onerror="this.style.display='none'" />` : `<div style="display:grid;place-items:center;height:100%;color:var(--muted);">🎬</div>`}
          <span class="kt-plat ${it.is_live ? "is-live" : (it.platform === "twitch" ? "is-twitch" : "is-kick")}">${it.is_live ? "🔴 EN VIVO" : `${esc(it.platform)}${it.is_vod ? " VOD" : ""}`}</span>
          ${it.duration ? `<span class="yt-dur">${fmtTime(it.duration)}</span>` : ""}
        </div>
        <div class="yt-body">
          <div class="yt-title" title="${esc(it.title)}">${esc(it.title)}</div>
          <div class="muted small">${esc(it.channel)} • 👁 ${fmtViews(it.views)}${it.category ? ` • ${esc(it.category)}` : ""}</div>
          <div class="yt-actions">
            ${
              it.is_live
                ? `<button type="button" class="btn btn-xs btn-primary" data-kt-vod="${idx}" style="flex:1;" title="Analizar lo emitido hasta ahora en este directo y sacar los mejores Shorts">🔴 Clipear Directo (En Vivo)</button>`
                : it.is_vod
                ? `<button type="button" class="btn btn-xs btn-primary" data-kt-vod="${idx}" style="flex:1;" title="Cargar esta repetición larga arriba para sacar hasta 10 Shorts">📺 Sacar Hasta 10 Shorts</button>`
                : `<button type="button" class="btn btn-xs btn-primary" data-kt-clip="${idx}" style="flex:1;" title="Clipear directo en Modo Rápido 9:16">⚡ Clipear 9:16</button>
                   <button type="button" class="btn btn-xs btn-cyan" data-kt-edit="${idx}" title="Descargar clip y pasarlo al Editor Manual">✏ Editar</button>`
            }
          </div>
        </div>
      </div>`
    )
    .join("");

  box.querySelectorAll("[data-kt-vod]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const it = items[Number(btn.dataset.ktVod)];
      if (!it) return;
      if (state.quota?.exceeded) {
        return toast("⚠️ Llegaste al límite de 1 GB por persona. Borra videos o clips anteriores para seguir.", true);
      }
      switchTab("explore");
      switchCreatorMode("upload");
      if ($("#magic-source-select")) $("#magic-source-select").value = "";
      if ($("#magic-url")) $("#magic-url").value = it.url || it.webpage_url;
      state.pendingMagicTitleHint = `${it.channel || "stream"}_${it.title || "vod"}`;
      state.pendingMagicStreamer = it.channel || "";
      renderMagicUploadReady(null);
      renderMagicUploadedChips();
      updateMagicClipCapacity(Number(it.duration) || 3600, true);
      checkKickLiveUrlBadge(it.url || it.webpage_url);
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(it.is_live ? `🔴 Directo de ${it.channel} cargado. Pulsa Crear Shorts para sacar los mejores picos hasta este momento.` : `📺 Stream de ${it.channel} cargado. Elige cuántos Shorts quieres (hasta 10) y pulsa Crear Shorts.`);
    });
  });

  box.querySelectorAll("[data-kt-clip]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const it = items[Number(btn.dataset.ktClip)];
      if (!it) return;
      if (state.quota?.exceeded) {
        return toast("⚠️ Llegaste al límite de 1 GB por persona. Borra videos o clips anteriores para seguir.", true);
      }
      switchTab("explore");
      switchCreatorMode("upload");
      if ($("#magic-source-select")) $("#magic-source-select").value = "";
      if ($("#magic-url")) $("#magic-url").value = it.url;
      state.pendingMagicTitleHint = `${it.channel || "stream"}_${it.title || "clip"}`;
      state.pendingMagicStreamer = it.channel || "";
      renderMagicUploadReady(null);
      renderMagicUploadedChips();
      updateMagicClipCapacity(Number(it.duration) || 0, false);
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(`✔ Clip de ${it.channel} listo en Modo Rápido`);
      $("#btn-magic-clip")?.click();
    });
  });

  box.querySelectorAll("[data-kt-edit]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const it = items[Number(btn.dataset.ktEdit)];
      if (!it) return;
      const est = Math.max(8, Math.round((Number(it.duration) || 24) * 0.45));
      try {
        await withButtonLoading(btn, "Pasando", est, () =>
          startYoutubeDownload(it.url, `${it.channel || it.platform}_${it.title || "clip"}`, "720", true)
        );
      } catch (_) {}
    });
  });
}

async function loadHomeShowcaseExamples() {
  const box = $("#home-showcase-grid");
  if (!box) return;
  try {
    const data = await api("/api/showcase");
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<div class="empty-state">Pulsa <strong>⚡ Empezar a Clipear GRATIS</strong> para crear tus Shorts 1080×1920 ahora mismo.</div>`;
      return;
    }
    box.innerHTML = items
      .map(
        (it, sIdx) => `
        <div class="showcase-card">
          <video class="showcase-video" data-showcase-modal="${sIdx}" controls preload="none" playsinline ${it.cover_url ? `poster="${safeUrl(it.cover_url)}"` : ""} src="${safeUrl(it.url)}" title="Clic para abrir en vista vertical 9:16"></video>
          <div style="padding:10px; display:flex; flex-direction:column; gap:8px; flex:1;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
              <span class="badge-pink" style="font-size:11px;">${esc(it.streamer_name || "Streamer")} • 9:16</span>
              <span class="small muted">${fmtTime(it.duration)}</span>
            </div>
            <div class="small" style="font-weight:700; line-height:1.35;">${esc(it.title)}</div>
            <div style="display:flex; gap:6px; margin-top:auto;">
              <button type="button" class="btn btn-xs btn-secondary" data-showcase-modal="${sIdx}" style="white-space:nowrap;">📱 Ver 9:16</button>
              ${it.streamer_name ? `<button type="button" class="btn btn-xs btn-cyan" style="flex:1; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;" data-showcase-try="${esc(it.streamer_name)}">⚡ Clips ${esc(it.streamer_name)}</button>` : ""}
            </div>
          </div>
        </div>`
      )
      .join("");
    box.querySelectorAll("[data-showcase-modal]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (el.tagName === "VIDEO" && e.offsetY > el.clientHeight - 48) return;
        const it = items[Number(el.dataset.showcaseModal)];
        if (it) openShowcasePreviewModal(it);
      });
    });
    box.querySelectorAll("[data-showcase-try]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ch = (btn.dataset.showcaseTry || "").trim();
        switchTab("explore");
        switchCreatorMode("discover");
        const chClean = ch.toLowerCase();
        const plat = chClean === "westcol" ? "kick" : "twitch";
        if ($("#kt-platform")) $("#kt-platform").value = plat;
        if ($("#kt-channel")) $("#kt-channel").value = chClean;
        if ($("#kt-range")) $("#kt-range").value = "month";
        discoverKickTwitchClips(plat, chClean, "month");
        $("#kick-twitch-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="empty-state">Pulsa <strong>⚡ Empezar a Clipear GRATIS</strong> para crear tus Shorts 1080×1920.</div>`;
  }
}

async function loadFeaturedIntoKickTwitch() {
  const box = $("#kt-results");
  if (!box) return;
  try {
    const data = await api("/api/clips/featured");
    renderClipCardsInto(box, data.items || []);
  } catch (err) {
    box.innerHTML = `<div class="empty-state">Elige un streamer o pulsa <strong>🔍 Buscar Clips</strong> para ver clips de Kick y Twitch.</div>`;
  }
}

async function discoverKickTwitchClips(platform = "kick", channel = "", timeRange = "week", contentType = "clips") {
  const box = $("#kt-results");
  if (!box) return;
  const platLabel = platform === "twitch" ? "Twitch" : "Kick";
  const ctype = contentType || $("#kt-content-type")?.value || "clips";
  const whatTxt = ctype === "vods" ? "repeticiones de streams largos" : "clips";
  box.innerHTML = `<div class="empty-state">Buscando ${whatTxt} de ${platLabel}${channel ? ` (${esc(channel)})` : ""}...</div>`;
  try {
    const data = await api("/api/clips/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ platform, channel, time_range: timeRange, content_type: ctype, limit: 12 }),
    });
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<div class="empty-state">No se encontraron ${whatTxt} para ${platLabel}${channel ? ` "${esc(channel)}"` : ""}. Prueba otro streamer o cambia el filtro.</div>`;
      return;
    }
    renderClipCardsInto(box, items);
  } catch (err) {
    box.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    toast(err.message, true);
  }
}

async function runYoutubeSearch(query) {
  const box = $("#yt-results");
  box.innerHTML = `<div class="empty-state">Buscando "${esc(query)}" en YouTube...</div>`;
  try {
    const data = await api("/api/youtube/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, limit: 8 }),
    });
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<div class="empty-state">No se encontraron resultados. Prueba otra búsqueda.</div>`;
      return;
    }
    box.innerHTML = items
      .map(
        (it) => `
        <div class="yt-card">
          <div class="yt-thumb-wrap" data-yt-play-id="${esc(it.id)}" data-yt-play-url="${safeUrl(it.url)}" data-yt-play-title="${esc(it.title)}" style="cursor:pointer;" title="Clic para reproducir aquí">
            <img src="${safeUrl(it.thumbnail)}" alt="" />
            ${it.duration ? `<span class="yt-dur">${fmtTime(it.duration)}</span>` : ""}
          </div>
          <div class="yt-body">
            <div class="yt-title" title="${esc(it.title)}">${esc(it.title)}</div>
            <div class="muted small">${esc(it.channel)}</div>
            <div class="yt-actions">
              <button class="btn btn-xs btn-cyan" data-yt-play-id="${esc(it.id)}" data-yt-play-url="${safeUrl(it.url)}" data-yt-play-title="${esc(it.title)}" title="Ver video aquí mismo">▶ Ver aquí</button>
              <button class="btn btn-xs btn-primary" data-use-yt-url="${safeUrl(it.url)}" style="flex:1" title="Poner este link en Modo Rápido">⚡ Clipear</button>
              <button class="btn btn-xs btn-secondary" data-dl-url="${safeUrl(it.url)}" data-dl-title="${esc(it.title)}" title="Descargar a tu biblioteca">⬇</button>
            </div>
          </div>
        </div>`
      )
      .join("");

    box.querySelectorAll("[data-yt-play-id]").forEach((el) => {
      el.addEventListener("click", () => {
        const vidId = el.dataset.ytPlayId;
        const vidUrl = el.dataset.ytPlayUrl;
        const vidTitle = el.dataset.ytPlayTitle || "Video de YouTube";
        const wrap = $("#yt-inline-player");
        const iframe = $("#yt-embed-iframe");
        if (!wrap || !iframe || !vidId) return;
        $("#yt-inline-title").textContent = vidTitle;
        iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(vidId)}?autoplay=1&mute=1&rel=0`;
        const ytTab = $("#btn-yt-open-tab");
        if (ytTab) ytTab.href = vidUrl || `https://www.youtube.com/watch?v=${encodeURIComponent(vidId)}`;
        wrap.dataset.curUrl = vidUrl;
        wrap.classList.remove("hidden");
        wrap.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });

    $("#btn-yt-player-close")?.addEventListener("click", () => {
      const wrap = $("#yt-inline-player");
      const iframe = $("#yt-embed-iframe");
      if (iframe) iframe.src = "";
      if (wrap) wrap.classList.add("hidden");
    });

    $("#btn-yt-player-clip")?.addEventListener("click", () => {
      const url = $("#yt-inline-player")?.dataset.curUrl || "";
      if (!url) return;
      if ($("#magic-source-select")) $("#magic-source-select").value = "";
      if ($("#magic-url")) $("#magic-url").value = url;
      renderMagicUploadReady(null);
      renderMagicUploadedChips();
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast("✔ Link cargado en Modo Rápido. Pulsa '✨ Crear Shorts' arriba.");
    });

    box.querySelectorAll("[data-use-yt-url]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const url = btn.dataset.useYtUrl;
        if ($("#magic-source-select")) $("#magic-source-select").value = "";
        if ($("#magic-url")) $("#magic-url").value = url;
        renderMagicUploadReady(null);
        renderMagicUploadedChips();
        window.scrollTo({ top: 0, behavior: "smooth" });
        toast("✔ Link puesto en Modo Rápido. Pulsa '✨ Crear Shorts' arriba.");
      });
    });

    box.querySelectorAll("[data-dl-url]").forEach((btn) => {
      btn.addEventListener("click", () => startYoutubeDownload(btn.dataset.dlUrl, btn.dataset.dlTitle, "720", false));
    });
  } catch (err) {
    box.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    toast(err.message, true);
  }
}

async function startYoutubeDownload(url, title = "", quality = "1080", autoOpenEditor = true) {
  try {
    const res = await api("/api/youtube/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, title, quality }),
    });
    toast("⏳ Descargando clip (~8–15s)...");
    return await new Promise((resolve, reject) => {
      pollJob(
        res.job_id,
        (job) => {
          const r = job.result;
          toast(r?.is_audio ? "¡Audio MP3 listo para descargar!" : "¡Video descargado y listo!");
          if (r && r.download_url) {
            const box = $("#link-download-result");
            if (box) {
              box.classList.remove("hidden");
              box.innerHTML = `
                <div class="small">
                  <strong>✔ Listo:</strong> ${esc(r.filename)} (${fmtBytes(r.size_bytes)})
                </div>
                <div style="display:flex; gap:8px;">
                  <a class="btn btn-xs btn-primary" href="${safeUrl(r.download_url)}" download="${esc(r.filename)}">⬇ Guardar en mi PC</a>
                  ${r.is_audio ? "" : `<button class="btn btn-xs btn-cyan" id="btn-dl-open-editor">🎬 Abrir en Editor</button>`}
                </div>`;
              const openBtn = $("#btn-dl-open-editor");
              if (openBtn) {
                openBtn.addEventListener("click", () => loadVideoIntoEditor(r, true));
              }
            }
          }
          refreshLibrary().then(() => {
            if (autoOpenEditor && r && !r.is_audio && r.filename) {
              loadVideoIntoEditor(r, true);
            }
            resolve(job);
          });
        },
        (errMsg) => {
          if (isCookiesNeededError(errMsg)) {
            openCookiesHelpModal(errMsg);
          }
          reject(new Error(errMsg || "Error descargando"));
        }
      );
    });
  } catch (err) {
    toast(err.message, true);
    throw err;
  }
}

function renderPublishSources() {
  const box = $("#publish-sources-box");
  if (!box) return;
  if (!state.sources.length) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML = `
    <div style="border-top:1px solid var(--border); padding-top:12px;">
      <div class="small muted" style="font-weight:700; margin-bottom:8px;">📁 Videos subidos / importados en tu sesión (${state.sources.length}) — listos para clipear o editar:</div>
      <div style="display:flex; flex-direction:column; gap:8px;">
        ${state.sources
          .map(
            (s) => `
            <div style="display:flex; align-items:center; justify-content:space-between; gap:10px; padding:8px 10px; border-radius:10px; background:var(--bg-elev); border:1px solid var(--border); flex-wrap:wrap;">
              <div style="display:flex; align-items:center; gap:10px; min-width:0; flex:1;">
                ${s.thumbnail ? `<img src="${safeUrl(s.thumbnail)}" alt="" style="width:56px;height:36px;object-fit:cover;border-radius:6px;" />` : "🎬"}
                <div style="min-width:0;">
                  <div class="small" style="font-weight:700; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${esc(s.filename)}</div>
                  <div class="small muted">${fmtTime(s.duration)} • ${fmtBytes(s.size_bytes)}</div>
                </div>
              </div>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                <button type="button" class="btn btn-xs btn-primary" data-pub-src-clip="${esc(s.filename)}">⚡ Clipear 1 Clic</button>
                <button type="button" class="btn btn-xs btn-cyan" data-pub-src-edit="${esc(s.filename)}">✏ Editar</button>
                <button type="button" class="btn btn-xs btn-danger-soft" data-pub-src-del="${esc(s.filename)}" title="Borrar video">🗑</button>
              </div>
            </div>`
          )
          .join("")}
      </div>
    </div>`;

  box.querySelectorAll("[data-pub-src-clip]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const fn = btn.dataset.pubSrcClip;
      const found = state.sources.find((s) => s.filename === fn);
      if ($("#magic-url")) $("#magic-url").value = "";
      if ($("#magic-source-select")) $("#magic-source-select").value = fn;
      if (found) renderMagicUploadReady(found);
      renderMagicUploadedChips();
      switchTab("explore");
      window.scrollTo({ top: 0, behavior: "smooth" });
      $("#btn-magic-clip")?.click();
    });
  });

  box.querySelectorAll("[data-pub-src-edit]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const found = state.sources.find((s) => s.filename === btn.dataset.pubSrcEdit);
      if (found) loadVideoIntoEditor(found, true);
    });
  });

  box.querySelectorAll("[data-pub-src-del]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/library/source/${encodeURIComponent(btn.dataset.pubSrcDel)}`, { method: "DELETE" });
        toast("Video eliminado");
        refreshLibrary();
      } catch (err) {
        toast(err.message, true);
      }
    });
  });
}

function _syncUploadToBottomDock(pct, label, subtext = "") {
  if (state.activeJobId) return;
  const indicator = $("#job-indicator");
  if (!indicator) return;
  indicator.classList.remove("hidden");
  const rounded = Math.max(0, Math.min(100, Math.round(pct || 0)));
  if ($("#job-label")) $("#job-label").textContent = `⬆️ ${label}`;
  if ($("#job-pct")) $("#job-pct").textContent = `${rounded}%`;
  if ($("#job-bar-fill")) $("#job-bar-fill").style.width = `${Math.max(2, rounded)}%`;
  const etaLine = $("#job-eta-line");
  if (etaLine) {
    etaLine.innerHTML = `<span>${esc(subtext || "Subiendo archivo al servidor...")}</span><span>Puedes cambiar de pestaña sin perder la subida</span>`;
  }
}

function _hideUploadDockIfIdle(delayMs = 0) {
  if (state.activeJobId) return;
  const indicator = $("#job-indicator");
  if (!indicator) return;
  if (delayMs > 0) {
    setTimeout(() => {
      if (!state.activeJobId && !state.magicUploadRunning) indicator.classList.add("hidden");
    }, delayMs);
  } else {
    indicator.classList.add("hidden");
  }
}

function showMagicUploadProgress(pct, label, subtext = "") {
  const html = `
    <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; font-size:13px;">
      <span>⏳ <strong>${esc(label)}</strong></span>
      <span style="color:var(--cyan); font-weight:700;">${Math.round(pct)}%</span>
    </div>
    ${subtext ? `<div class="small muted" style="margin-top:3px;">${esc(subtext)}</div>` : ""}
    <div class="magic-progress-track">
      <div class="magic-progress-fill" style="width:${Math.max(2, Math.min(100, pct))}%"></div>
    </div>`;
  ["#magic-upload-status", "#publish-upload-banner"].forEach((sel) => {
    const box = $(sel);
    if (!box) return;
    box.className = "magic-upload-status";
    box.innerHTML = html;
  });
  _syncUploadToBottomDock(pct, label, subtext);
}

function showMagicUploadError(msg) {
  _hideUploadDockIfIdle(0);
  const html = `
    <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; font-size:13px;">
      <span>❌ <strong>No se pudo subir el video:</strong> ${esc(msg)}</span>
      <button type="button" class="btn btn-xs btn-ghost" data-clear-upload-status="1">Cerrar</button>
    </div>`;
  ["#magic-upload-status", "#publish-upload-banner"].forEach((sel) => {
    const box = $(sel);
    if (!box) return;
    box.className = "magic-upload-status is-error";
    box.innerHTML = html;
    box.querySelector("[data-clear-upload-status]")?.addEventListener("click", () => {
      box.className = "magic-upload-status hidden";
    });
  });
  showFullscreenError("No se pudo subir el video", msg);
}

function renderMagicUploadReady(item) {
  if (item && item.filename && !state.activeJobId) {
    _syncUploadToBottomDock(100, `✅ ${item.filename} listo`, "Video guardado correctamente");
    _hideUploadDockIfIdle(2200);
  } else {
    _hideUploadDockIfIdle(0);
  }
  const pubBanner = $("#publish-upload-banner");
  if (pubBanner) {
    if (!item || !item.filename) {
      pubBanner.className = "magic-upload-status hidden";
      pubBanner.innerHTML = "";
    } else {
      pubBanner.className = "magic-upload-status is-ready";
      pubBanner.innerHTML = `<div class="small">✅ <strong>${esc(item.filename)}</strong> terminó de subir y ya está disponible abajo en tu lista.</div>`;
    }
  }
  const box = $("#magic-upload-status");
  const phoneVid = $("#studio-phone-video");
  const phoneMid = $("#studio-phone-mock #studio-mock-mid");
  if (phoneVid) {
    if (item && item.url) {
      if (phoneVid.getAttribute("src") !== item.url) {
        phoneVid.src = item.url;
        phoneVid.load();
      }
      phoneVid.classList.remove("hidden");
      phoneVid.play().catch(() => {});
      if (phoneMid) phoneMid.style.opacity = "0";
      if (item.filename && window._detectStudioWebcam) {
        window._detectStudioWebcam(item.filename);
      }
    } else {
      phoneVid.pause();
      phoneVid.removeAttribute("src");
      phoneVid.classList.add("hidden");
      if (phoneMid) phoneMid.style.opacity = "1";
      if (window._detectStudioWebcam) {
        window._detectStudioWebcam(null);
      }
    }
  }
  if (!box) return;
  if (!item || !item.filename) {
    box.className = "magic-upload-status hidden";
    box.innerHTML = "";
    const curUrl = $("#magic-url")?.value.trim() || "";
    if (!curUrl) updateMagicClipCapacity(0, false);
    return;
  }
  updateMagicClipCapacity(Number(item.duration) || 0, Number(item.duration) >= 600);
  const dur = item.duration ? fmtTime(item.duration) : "--:--";
  const sz = item.size_bytes ? fmtBytes(item.size_bytes) : "";
  const thumbHtml = item.thumbnail
    ? `<img class="magic-ready-thumb" src="${safeUrl(item.thumbnail)}" alt="Miniatura" />`
    : `<div class="magic-ready-thumb" style="display:flex;align-items:center;justify-content:center;font-size:18px;">🎬</div>`;
  box.className = "magic-upload-status is-ready";
  box.innerHTML = `
    <div class="magic-ready-row">
      <div class="magic-ready-left">
        ${thumbHtml}
        <div style="min-width:0;">
          <div style="font-size:13px; color:#8effb5; font-weight:700;">✅ Video subido y listo para clipear</div>
          <div class="small" style="font-weight:600; word-break:break-all;">${esc(item.filename)} <span class="muted">(${esc(dur)}${sz ? " • " + esc(sz) : ""})</span></div>
          <div class="small muted">Ahora pulsa <strong>✨ Crear Shorts</strong> a la derecha para generar tus clips automáticos.</div>
        </div>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button type="button" class="btn btn-xs btn-secondary" id="btn-magic-preview-toggle">▶ Ver video</button>
        <button type="button" class="btn btn-xs btn-ghost" id="btn-magic-unselect">✖ Quitar</button>
      </div>
    </div>
    <video id="magic-inline-preview" class="magic-preview-player hidden" controls preload="metadata" src="${safeUrl(item.url)}"></video>`;
  $("#btn-magic-preview-toggle")?.addEventListener("click", () => {
    const vid = $("#magic-inline-preview");
    if (!vid) return;
    vid.classList.toggle("hidden");
    const btn = $("#btn-magic-preview-toggle");
    if (btn) btn.textContent = vid.classList.contains("hidden") ? "▶ Ver video" : "▲ Ocultar video";
  });
  $("#btn-magic-unselect")?.addEventListener("click", () => {
    if ($("#magic-source-select")) $("#magic-source-select").value = "";
    renderMagicUploadReady(null);
    renderMagicUploadedChips();
  });
}

function renderMagicUploadedChips() {
  const wrap = $("#magic-uploaded-chips");
  if (!wrap) return;
  if (!state.sources.length) {
    wrap.className = "magic-uploaded-chips hidden";
    wrap.innerHTML = "";
    return;
  }
  const active = $("#magic-source-select")?.value || "";
  wrap.className = "magic-uploaded-chips";
  wrap.innerHTML = `
    <span class="small muted" style="font-weight:600;">📁 Videos subidos (${state.sources.length}):</span>
    ${state.sources
      .slice(0, 8)
      .map((s) => {
        const isSel = s.filename === active;
        const dur = s.duration ? fmtTime(s.duration) : "";
        return `<button type="button" class="magic-chip ${isSel ? "active" : ""}" data-src="${esc(s.filename)}">${isSel ? "✅" : "🎬"} ${esc(s.filename)}${dur ? ` (${esc(dur)})` : ""}</button>`;
      })
      .join("")}`;
  wrap.querySelectorAll(".magic-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const fn = btn.dataset.src || "";
      const found = state.sources.find((s) => s.filename === fn);
      if ($("#magic-url")) $("#magic-url").value = "";
      if ($("#magic-source-select")) $("#magic-source-select").value = fn;
      if (found) {
        loadVideoIntoEditor(found, false);
        renderMagicUploadReady(found);
      }
      renderMagicUploadedChips();
    });
  });
}

async function uploadLocalVideo(file) {
  if (!file) return;
  const maxBytes = 1024 * 1024 * 1024;
  const usedBytes = Number(state.quota?.used_bytes || 0);
  if (state.quota?.exceeded || (usedBytes + file.size) > maxBytes) {
    const msg = `⚠️ Límite de 1 GB por persona alcanzado (${fmtBytes(usedBytes)} usados + ${fmtBytes(file.size)} del video). Tienes que borrar videos o clips anteriores si no, no podrás seguir subiendo ni creando clips.`;
    showMagicUploadError(msg);
    toast(msg, true);
    return;
  }

  const uploadLbl = $("#btn-magic-upload-label");
  const resetBtn = () => {
    if (uploadLbl) {
      uploadLbl.style.pointerEvents = "";
      uploadLbl.style.opacity = "";
      uploadLbl.textContent = "📁 Subir Video (.mp4)";
    }
  };
  if (uploadLbl) {
    uploadLbl.style.pointerEvents = "none";
    uploadLbl.style.opacity = "0.7";
    uploadLbl.textContent = "⏳ Subiendo...";
  }

  const chunkSize = 5 * 1024 * 1024;
  const totalChunks = Math.max(1, Math.ceil(file.size / chunkSize));
  const rndBytes = new Uint8Array(10);
  (window.crypto || window.msCrypto).getRandomValues(rndBytes);
  const uploadId = Array.from(rndBytes, (b) => b.toString(16).padStart(2, "0")).join("");

  const sendChunkWithProgress = (idx, blob) =>
    new Promise((resolve, reject) => {
      const fd = new FormData();
      fd.append("upload_id", uploadId);
      fd.append("chunk_index", String(idx));
      fd.append("total_chunks", String(totalChunks));
      fd.append("orig_filename", file.name);
      fd.append("chunk", blob, file.name);

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/upload/chunk", true);
      xhr.timeout = 90000;

      xhr.upload.onprogress = (ev) => {
        if (!ev.lengthComputable) return;
        const sentBefore = idx * chunkSize;
        const loadedTotal = Math.min(file.size, sentBefore + ev.loaded);
        const pct = Math.min(99, (loadedTotal / Math.max(1, file.size)) * 100);
        if (idx === totalChunks - 1 && ev.loaded >= ev.total) {
          showMagicUploadProgress(99, `Procesando ${file.name}...`, "Guardando video y generando miniatura en el servidor...");
        } else {
          showMagicUploadProgress(
            pct,
            `Subiendo ${file.name} (parte ${idx + 1}/${totalChunks})...`,
            `${fmtBytes(loadedTotal)} / ${fmtBytes(file.size)}`
          );
        }
      };

      xhr.onload = () => {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText || "{}");
        } catch (_) {}
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
        } else {
          const err = new Error(data.detail || `Error HTTP ${xhr.status} al subir el video`);
          err.status = xhr.status;
          reject(err);
        }
      };
      xhr.onerror = () => reject(new Error("Se cortó la conexión al subir el bloque"));
      xhr.ontimeout = () => reject(new Error("Tiempo de espera agotado enviando este bloque"));
      xhr.send(fd);
    });

  try {
    showMagicUploadProgress(2, `Subiendo ${file.name}...`, `0 MB / ${fmtBytes(file.size)}`);
    let finalItem = null;
    for (let idx = 0; idx < totalChunks; idx += 1) {
      const start = idx * chunkSize;
      const end = Math.min(file.size, start + chunkSize);
      const slice = file.slice(start, end);

      let lastErr = null;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          const res = await sendChunkWithProgress(idx, slice);
          if (idx === totalChunks - 1) finalItem = res;
          lastErr = null;
          break;
        } catch (err) {
          lastErr = err;
          if (err.status && err.status >= 400 && err.status < 500) break;
          await new Promise((r) => setTimeout(r, 1200 * (attempt + 1)));
        }
      }
      if (lastErr) throw lastErr;
    }

    resetBtn();
    if (!finalItem || !finalItem.filename) {
      throw new Error("No se recibió confirmación del servidor.");
    }
    if ($("#magic-url")) $("#magic-url").value = "";
    await refreshLibrary();
    loadVideoIntoEditor(finalItem, false);
    if ($("#magic-source-select") && finalItem.filename) {
      $("#magic-source-select").value = finalItem.filename;
    }
    renderMagicUploadReady(finalItem);
    renderMagicUploadedChips();
    toast("✔ Video subido y listo. Pulsa '✨ Crear Shorts' para empezar");
  } catch (err) {
    resetBtn();
    const msg = err.message || "Error al subir el video";
    showMagicUploadError(msg);
    toast(msg, true);
  }
}

// ---------------- VERTICAL 1080x1920 MODAL ----------------
function openShowcasePreviewModal(it) {
  const modal = $("#clip-preview-modal");
  if (!it || !modal) return;
  $("#clip-modal-title").textContent = "📱 Vista 1080×1920 (Ejemplo 9:16)";
  $("#clip-modal-meta").textContent = `${it.streamer_name ? it.streamer_name + " • " : ""}${fmtTime(it.duration)} • 1080×1920`;
  $("#clip-modal-edit-title").value = it.title || "";
  $("#clip-modal-edit-desc").value = it.description || "";
  const dlBtn = $("#clip-modal-download-btn");
  if (dlBtn) {
    dlBtn.href = `${it.url}?download=1`;
    dlBtn.download = `${it.streamer_name || "viceclips"}_9x16.mp4`;
  }
  const vid = $("#clip-modal-video");
  if (vid) {
    vid.src = it.url;
    vid.load();
    vid.play().catch(() => {});
  }
  const editBtn = $("#btn-modal-edit-clip");
  if (editBtn) editBtn.style.display = "none";
  delete modal.dataset.clipIdx;
  modal.classList.remove("hidden");
}

function openClipPreviewModal(idx) {
  const editBtn = $("#btn-modal-edit-clip");
  if (editBtn) editBtn.style.display = "";
  const v = state.exports[idx];
  const modal = $("#clip-preview-modal");
  if (!v || !modal) return;
  const titleVal = $(`[data-exp-title="${idx}"]`)?.value || v.title || v.filename;
  const descVal = $(`[data-exp-desc="${idx}"]`)?.value || v.description || "";
  $("#clip-modal-title").textContent = "📱 Vista 1080×1920 (Editado)";
  $("#clip-modal-meta").textContent = `${v.streamer_name ? v.streamer_name + " • " : ""}${fmtTime(v.duration)} • ${Number(v.width) || 1080}×${Number(v.height) || 1920} • ${fmtBytes(v.size_bytes)}`;
  $("#clip-modal-edit-title").value = titleVal;
  $("#clip-modal-edit-desc").value = descVal;
  const dlBtn = $("#clip-modal-download-btn");
  if (dlBtn) {
    dlBtn.href = `${v.url}?download=1`;
    dlBtn.download = v.filename;
  }
  const vid = $("#clip-modal-video");
  if (vid) {
    vid.src = v.url;
    vid.load();
    vid.play().catch(() => {});
  }
  modal.dataset.clipIdx = String(idx);
  modal.classList.remove("hidden");
}

function closeClipPreviewModal() {
  const modal = $("#clip-preview-modal");
  const vid = $("#clip-modal-video");
  if (vid) {
    vid.pause();
    vid.removeAttribute("src");
  }
  if (modal) modal.classList.add("hidden");
}

function isYoutubeUrl(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    const h = u.hostname.toLowerCase().replace(/^\.+|\.+$/g, "");
    return ["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com"].includes(h);
  } catch (_) {
    return false;
  }
}

function isCookiesNeededError(msg) {
  return /cookies|anti-bot|restricción de edad|\+18|sign in|not a bot|bloqueando la ip|rechazó tus cookies/i.test(String(msg || ""));
}

function jumpToCookiesTutorial() {
  $("#cookies-error-modal")?.classList.add("hidden");
  switchTab("explore");
  const card = $("#cookies-help-card");
  const det = $("#cookies-tutorial-details");
  if (det) det.open = true;
  if (card) {
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.add("cookies-highlight");
    setTimeout(() => card.classList.remove("cookies-highlight"), 3200);
  }
}

function openCookiesHelpModal(errMsg) {
  const modal = $("#cookies-error-modal");
  const title = $("#cookies-modal-title");
  const txt = $("#cookies-error-text");
  const upCookiesBtn = $("#btn-modal-upload-cookies");
  const goCookiesBtn = $("#btn-modal-go-cookies");
  const upMp4Btn = $("#btn-modal-upload-mp4");
  if (state.hasCookies) {
    if (title) title.textContent = "🔐 YouTube bloqueó el servidor (aun con cookies)";
    if (upMp4Btn) {
      upMp4Btn.style.order = "1";
      upMp4Btn.className = "btn btn-primary btn-block";
      upMp4Btn.textContent = "📁 Subir Video (.mp4) Ya Descargado (100% sin bloqueos)";
    }
    if (goCookiesBtn) {
      goCookiesBtn.style.order = "2";
      goCookiesBtn.textContent = "📖 Ver Tutorial (Incógnito) e ir a Cookies";
    }
    if (upCookiesBtn) {
      upCookiesBtn.style.order = "3";
      upCookiesBtn.className = "btn btn-secondary btn-block";
      upCookiesBtn.textContent = "🍪 Reemplazar mi archivo cookies.txt";
    }
  } else {
    if (title) title.textContent = "🔐 YouTube pidió verificación (+18 / Anti-Bot)";
    if (upCookiesBtn) {
      upCookiesBtn.style.order = "1";
      upCookiesBtn.className = "btn btn-primary btn-block";
      upCookiesBtn.textContent = "🍪 Subir mi archivo cookies.txt ahora";
    }
    if (goCookiesBtn) {
      goCookiesBtn.style.order = "2";
      goCookiesBtn.textContent = "📖 Ver Tutorial (3 pasos) e ir a Cookies";
    }
    if (upMp4Btn) {
      upMp4Btn.style.order = "3";
      upMp4Btn.className = "btn btn-secondary btn-block";
      upMp4Btn.textContent = "📁 ...o Subir el Video (.mp4) Ya Descargado";
    }
  }
  if (txt && errMsg) {
    txt.textContent = state.cookiesWarning && state.hasCookies && !state.cookiesHasAuth
      ? `${errMsg} (Nota detectada en tu archivo: ${state.cookiesWarning})`
      : errMsg;
  }
  if (modal) modal.classList.remove("hidden");
}

// ---------------- JOBS POLLING ----------------
function setEditingControlsLocked(locked) {
  const lockFlag = Boolean(locked);
  const selectors = [
    "#magic-clip-form input, #magic-clip-form select, #magic-clip-form button",
    "#magic-preset-chips button",
    "#magic-advanced-details input, #magic-advanced-details select, #magic-advanced-details button",
    "#magic-vod-range-row input",
    "#btn-studio-cam-toggle",
    ".timeline-card input, .timeline-card button",
    ".editor-inspector input, .editor-inspector select, .editor-inspector textarea, .editor-inspector button",
  ];
  selectors.forEach((sel) => {
    document.querySelectorAll(sel).forEach((el) => {
      el.disabled = lockFlag;
    });
  });
  ["#magic-clip-form", "#magic-preset-chips", "#magic-advanced-details", "#magic-vod-range-row", "#kick-twitch-card", ".timeline-card", ".editor-inspector"].forEach((sel) => {
    $(sel)?.classList.toggle("is-editing-locked", lockFlag);
  });
  const uploadLbl = $("#btn-magic-upload-label");
  if (uploadLbl) uploadLbl.classList.toggle("is-editing-locked", lockFlag);
  $("#magic-lock-banner")?.classList.toggle("hidden", !lockFlag);
  $("#btn-dock-cancel-job")?.classList.toggle("hidden", !lockFlag);
}

function openCancelEditModal() {
  if (!state.activeJobId && !state.isEditingClip) return;
  $("#cancel-edit-modal")?.classList.remove("hidden");
}

function closeCancelEditModal() {
  $("#cancel-edit-modal")?.classList.add("hidden");
}

async function confirmCancelActiveEdit() {
  const jid = state.activeJobId;
  closeCancelEditModal();
  if (state._pollTimer) {
    clearInterval(state._pollTimer);
    state._pollTimer = null;
  }
  state.activeJobId = null;
  state.isEditingClip = false;
  state.editingInfo = null;
  setEditingControlsLocked(false);
  $("#job-indicator")?.classList.add("hidden");

  if (jid) {
    try {
      await api(`/api/jobs/${encodeURIComponent(jid)}/cancel`, { method: "POST" });
    } catch (_) {}
  }

  const jobBox = $("#magic-job-status");
  if (jobBox) {
    jobBox.className = "magic-job-status is-warning";
    jobBox.innerHTML = "🛑 <strong>Edición cancelada.</strong> Se borró todo lo editado hasta ese momento; ya puedes volver a configurar e iniciar de nuevo.";
  }
  const edStatus = $("#editor-action-status");
  if (edStatus) {
    edStatus.className = "magic-job-status is-warning";
    edStatus.innerHTML = "🛑 <strong>Edición cancelada.</strong> Se borró todo lo parcial; ya puedes volver a configurar.";
  }
  renderExportsGallery();
  await refreshLibrary();
  toast("🛑 Edición cancelada y progreso parcial borrado", true);
}

function pollJob(jobId, onDone, onError, onProgress) {
  const indicator = $("#job-indicator");
  indicator.classList.remove("hidden");
  state.activeJobId = jobId;
  let transientFails = 0;

  if (state._pollTimer) clearInterval(state._pollTimer);
  const timer = setInterval(async () => {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      if (state.activeJobId !== jobId) {
        clearInterval(timer);
        return;
      }
      transientFails = 0;
      const pct = Math.round(job.progress || 0);
      const remTxt = job.eta_sec ? `⏱ Falta aprox.: ~${fmtDurationWords(job.eta_sec)}` : "⏱ Procesando tu video...";
      const elapTxt = job.elapsed_sec ? `Transcurrido: ${fmtDurationWords(job.elapsed_sec)}` : "";
      $("#job-label").textContent = `⏳ ${job.message || job.label}`;
      $("#job-pct").textContent = `${pct}%`;
      $("#job-bar-fill").style.width = `${Math.min(100, job.progress || 0)}%`;
      const etaLine = $("#job-eta-line");
      if (etaLine) {
        etaLine.innerHTML = `<span>${esc(remTxt)}</span><span>${esc(elapTxt)}</span>`;
      }
      if (state.isEditingClip) {
        state.editingInfo = job;
        renderExportsGallery();
      }
      if (onProgress) onProgress(job);

      if (job.status === "done") {
        clearInterval(timer);
        if (state._pollTimer === timer) state._pollTimer = null;
        if (state.activeJobId === jobId) state.activeJobId = null;
        setEditingControlsLocked(false);
        setTimeout(() => {
          if (!state.activeJobId && !state.magicUploadRunning) indicator.classList.add("hidden");
        }, 2500);
        if (onDone) onDone(job);
      } else if (job.status === "cancelled") {
        clearInterval(timer);
        if (state._pollTimer === timer) state._pollTimer = null;
        if (state.activeJobId === jobId) state.activeJobId = null;
        state.isEditingClip = false;
        state.editingInfo = null;
        setEditingControlsLocked(false);
        indicator.classList.add("hidden");
      } else if (job.status === "error") {
        clearInterval(timer);
        if (state._pollTimer === timer) state._pollTimer = null;
        if (state.activeJobId === jobId) state.activeJobId = null;
        setEditingControlsLocked(false);
        indicator.classList.add("hidden");
        const errMsg = job.error || job.message || "Error en la tarea";
        toast(errMsg, true);
        if (onError) onError(errMsg);
      }
    } catch (err) {
      transientFails += 1;
      if (err.message && err.message.includes("404")) {
        clearInterval(timer);
        if (state._pollTimer === timer) state._pollTimer = null;
        if (state.activeJobId === jobId) state.activeJobId = null;
        setEditingControlsLocked(false);
        indicator.classList.add("hidden");
        if (onError) onError("El servidor se reinició o expiró la tarea. Inténtalo de nuevo.");
      } else if (transientFails >= 5) {
        clearInterval(timer);
        if (state._pollTimer === timer) state._pollTimer = null;
        if (state.activeJobId === jobId) state.activeJobId = null;
        setEditingControlsLocked(false);
        indicator.classList.add("hidden");
        if (onError) onError(err.message || "Se perdió la conexión al verificar el progreso.");
      }
    }
  }, 900);
  state._pollTimer = timer;
}

// ---------------- EDITOR & PREVIEW ----------------
const mainVideo = $("#main-video");
const bgVideo = $("#bg-blur-video");
const secondaryVideo = $("#secondary-video");

function renderSecondarySelectors() {
  const edSel = $("#secondary-video-select");
  const autoSel = $("#auto-secondary-video");
  const magicSel = $("#magic-source-select");
  const opts = state.sources.map((s) => `<option value="${esc(s.filename)}">${esc(s.filename)}</option>`).join("");
  if (edSel) {
    const prev = state.secondaryFilename;
    edSel.innerHTML = `<option value="">Selecciona otro video de tu biblioteca...</option>${opts}`;
    if (state.sources.some((s) => s.filename === prev)) edSel.value = prev;
  }
  if (autoSel) {
    const prevA = autoSel.value;
    autoSel.innerHTML = `<option value="">Ninguno</option>${opts}`;
    if (state.sources.some((s) => s.filename === prevA)) autoSel.value = prevA;
  }
  if (magicSel) {
    const prevM = magicSel.value;
    const hasSrc = (state.sources || []).length > 0;
    magicSel.classList.toggle("hidden", !hasSrc);
    $("#magic-clip-form")?.classList.toggle("no-sources", !hasSrc);
    $("#magic-link-row")?.classList.toggle("no-sources", !hasSrc);
    magicSel.innerHTML = `<option value="">...o elige video ya subido</option>${opts}`;
    if (state.sources.some((s) => s.filename === prevM)) {
      magicSel.value = prevM;
      const found = state.sources.find((s) => s.filename === prevM);
      if (found) renderMagicUploadReady(found);
    } else if (!$("#magic-upload-status")?.querySelector(".magic-progress-track")) {
      renderMagicUploadReady(null);
    }
  }
  renderMagicUploadedChips();
}

function openExportInEditor(expObj) {
  if (!expObj) return;
  const es = expObj.edit_settings || {};
  const srcObj = expObj.source_filename
    ? (state.sources || []).find((s) => s.filename === expObj.source_filename)
    : null;
  const targetVideo = srcObj || expObj;
  const defaultFraming = srcObj ? (es.framing || "blur_center") : "crop_fill";

  state.framing = defaultFraming;
  $$(".mode-card").forEach((c) => c.classList.toggle("active", c.dataset.framing === state.framing));
  if (es.cam_pos) {
    state.camPos = es.cam_pos;
    if ($("#cam-pos")) $("#cam-pos").value = state.camPos;
  }
  if (Number.isFinite(Number(es.cam_x))) state.camX = Number(es.cam_x);
  if (Number.isFinite(Number(es.cam_y))) state.camY = Number(es.cam_y);
  if (Number.isFinite(Number(es.cam_w))) state.camW = Number(es.cam_w);
  if (Number.isFinite(Number(es.cam_h))) state.camH = Number(es.cam_h);
  if ($("#cam-x")) $("#cam-x").value = String(state.camX);
  if ($("#cam-y")) $("#cam-y").value = String(state.camY);
  if ($("#cam-w")) $("#cam-w").value = String(state.camW);
  if ($("#cam-h")) $("#cam-h").value = String(state.camH);
  if ($("#val-cam-x")) $("#val-cam-x").textContent = `${Math.round(state.camX * 100)}%`;
  if ($("#val-cam-y")) $("#val-cam-y").textContent = `${Math.round(state.camY * 100)}%`;
  if ($("#val-cam-w")) $("#val-cam-w").textContent = `${Math.round(state.camW * 100)}%`;
  if ($("#val-cam-h")) $("#val-cam-h").textContent = `${Math.round(state.camH * 100)}%`;

  state.brightness = Number.isFinite(Number(es.brightness)) ? Number(es.brightness) : 0;
  state.contrast = Number.isFinite(Number(es.contrast)) ? Number(es.contrast) : 1;
  state.saturation = Number.isFinite(Number(es.saturation)) ? Number(es.saturation) : 1;
  if ($("#brightness")) $("#brightness").value = String(state.brightness);
  if ($("#contrast")) $("#contrast").value = String(state.contrast);
  if ($("#saturation")) $("#saturation").value = String(state.saturation);
  if ($("#val-brightness")) $("#val-brightness").textContent = state.brightness.toFixed(2);
  if ($("#val-contrast")) $("#val-contrast").textContent = state.contrast.toFixed(2);
  if ($("#val-saturation")) $("#val-saturation").textContent = state.saturation.toFixed(2);

  state.hookText = typeof es.hook_text === "string" ? es.hook_text : "";
  state.hookColor = es.hook_color || "#FFFFFF";
  state.hookBg = es.hook_bg !== undefined ? Boolean(es.hook_bg) : true;
  state.hookSize = Number(es.hook_size) || 56;
  if ($("#hook-text")) $("#hook-text").value = state.hookText;
  if ($("#hook-color")) $("#hook-color").value = state.hookColor;
  if ($("#hook-bg")) $("#hook-bg").checked = state.hookBg;
  if ($("#hook-size")) $("#hook-size").value = String(state.hookSize);

  state.watermark = typeof es.watermark === "string" ? es.watermark : state.watermark;
  state.watermarkSize = Number(es.watermark_size) || 32;
  if ($("#watermark-text")) $("#watermark-text").value = state.watermark;
  if ($("#watermark-size")) $("#watermark-size").value = String(state.watermarkSize);

  state.subColor = es.sub_color || "#FFE600";
  state.subStyle = es.sub_style || "outline";
  state.subSize = Number(es.sub_size) || 96;
  if ($("#sub-color")) $("#sub-color").value = state.subColor;
  if ($("#sub-style")) $("#sub-style").value = state.subStyle;
  if ($("#sub-size")) $("#sub-size").value = String(state.subSize);

  state.subtitles = Array.isArray(es.subtitles)
    ? es.subtitles.map((s) => ({
        start: Number(s.start) || 0,
        end: Number(s.end) || 0,
        text: String(s.text || ""),
      }))
    : [];
  renderSubtitlesList();

  state.musicFilename = es.music_filename || "";
  state.musicVolume = Number.isFinite(Number(es.music_volume)) ? Number(es.music_volume) : 0.35;
  if ($("#music-select")) $("#music-select").value = state.musicFilename;
  if ($("#music-volume")) $("#music-volume").value = String(state.musicVolume);
  if ($("#val-music-vol")) $("#val-music-vol").textContent = `${Math.round(state.musicVolume * 100)}%`;

  loadVideoIntoEditor(targetVideo, true);
  state.editingFallbackExportUrl = srcObj ? (expObj.url || "") : "";
  state.editingStreamerName = (expObj.streamer_name || "").trim();

  if (srcObj) {
    const dur = Number(srcObj.duration) || 30;
    const st = Math.max(0, Math.min(dur - 0.5, Number(expObj.start ?? es.start ?? 0) || 0));
    const en = Math.max(st + 0.5, Math.min(dur, Number(expObj.end ?? es.end ?? Math.min(dur, st + 20)) || dur));
    state.clipStart = st;
    state.clipEnd = en;
    if ($("#clip-start")) $("#clip-start").value = st.toFixed(1);
    if ($("#clip-end")) $("#clip-end").value = en.toFixed(1);
    const seekToStart = () => {
      try {
        mainVideo.currentTime = st;
        bgVideo.currentTime = st;
      } catch (_) {}
    };
    if (mainVideo.readyState >= 1) seekToStart();
    else mainVideo.addEventListener("loadedmetadata", seekToStart, { once: true });
    updateRangeUI();
  } else {
    const dur = Number(expObj.duration) || 20;
    state.clipStart = 0;
    state.clipEnd = dur;
    if ($("#clip-start")) $("#clip-start").value = "0.0";
    if ($("#clip-end")) $("#clip-end").value = dur.toFixed(1);
    updateRangeUI();
  }

  const baseName = (expObj.filename || "clip").replace(/\.[^.]+$/, "").slice(0, 22);
  if ($("#export-clip-name")) $("#export-clip-name").value = `${baseName}_edit`;
  updatePreviewVisuals();

  // Open Textos pane directly so user sees title + subtitles immediately if something is missing
  $$(".insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.pane === "text"));
  $$(".insp-pane").forEach((p) => p.classList.toggle("active", p.id === "pane-text"));

  toast(
    srcObj
      ? "✏ Editor abierto con el clip original: corrige recorte, subtítulos, título o encuadre."
      : "✏ Editor abierto: añade los subtítulos, textos o música que falten y guarda."
  );
}

function loadVideoIntoEditor(videoObj, goToEditor = true) {
  state.editingFallbackExportUrl = "";
  state.hevcRepairTried = false;
  state.editingStreamerName = "";
  state.activeVideo = videoObj;
  $("#active-video-name").textContent = videoObj.filename;
  mainVideo.src = videoObj.url;
  bgVideo.src = videoObj.url;
  mainVideo.load();
  bgVideo.load();

  const dur = Number(videoObj.duration) || 30;
  state.clipStart = 0;
  state.clipEnd = Math.min(dur, 20);
  $("#clip-start").value = state.clipStart.toFixed(1);
  $("#clip-end").value = state.clipEnd.toFixed(1);
  $("#seek-slider").max = String(dur);
  $("#dur-time-txt").textContent = fmtTime(dur);
  $("#export-clip-name").value = `gta6_${videoObj.filename.replace(/\.[^.]+$/, "").slice(0, 24)}`;

  updateRangeUI();
  updatePreviewVisuals();
  if (goToEditor) switchTab("editor");
}

state.nleFocus = state.nleFocus || "cam";
state.nleSelectedSubIdx = Number.isInteger(state.nleSelectedSubIdx) ? state.nleSelectedSubIdx : -1;

function setNleFocus(mode, subIdx = -1) {
  state.nleFocus = mode || "video";
  if (subIdx >= 0) state.nleSelectedSubIdx = subIdx;
  else if (mode !== "sub") state.nleSelectedSubIdx = -1;
  $$("[data-nle-focus]").forEach((btn) => btn.classList.toggle("is-active", btn.dataset.nleFocus === state.nleFocus));
  renderNleTimeline();
  renderNleQuickBar();
}

function renderNleQuickBar() {
  const bar = $("#nle-quick-bar");
  if (!bar) return;
  const focus = state.nleFocus || "cam";

  if (focus === "title") {
    bar.innerHTML = `
      <span class="small" style="font-weight:800; color:#c4b5fd;">🏷 Título y Marca:</span>
      <input type="text" id="nle-qb-hook" value="${esc(state.hookText || "")}" placeholder="Texto arriba (vacío = sin título)" style="flex:1; min-width:170px;" />
      <input type="text" id="nle-qb-wm" value="${esc(state.watermark || "")}" placeholder="@Marca" style="width:125px;" />
      <button type="button" class="btn btn-xs btn-secondary" id="nle-qb-clear-hook">🚫 Quitar título</button>`;
    $("#nle-qb-hook")?.addEventListener("input", (e) => {
      state.hookText = e.target.value;
      if ($("#hook-text")) $("#hook-text").value = e.target.value;
      updatePreviewVisuals();
      renderNleTimeline();
    });
    $("#nle-qb-wm")?.addEventListener("input", (e) => {
      state.watermark = e.target.value;
      if ($("#watermark-text")) $("#watermark-text").value = e.target.value;
      updatePreviewVisuals();
      renderNleTimeline();
    });
    $("#nle-qb-clear-hook")?.addEventListener("click", () => {
      state.hookText = "";
      if ($("#hook-text")) $("#hook-text").value = "";
      updatePreviewVisuals();
      renderNleTimeline();
      renderNleQuickBar();
    });
    return;
  }

  if (focus === "cam") {
    const isCamOn = state.framing === "streamer_cam";
    const camPos = state.camPos || "bottom";
    bar.innerHTML = `
      <span class="small" style="font-weight:800; color:#7dd3fc;">📷 Cámara del streamer:</span>
      <button type="button" class="btn btn-xs ${isCamOn && camPos === "bottom" ? "btn-primary" : "btn-secondary"}" data-nle-cam="bottom">📷 Cámara Abajo</button>
      <button type="button" class="btn btn-xs ${isCamOn && camPos === "top" ? "btn-primary" : "btn-secondary"}" data-nle-cam="top">📷 Cámara Arriba</button>
      <button type="button" class="btn btn-xs ${state.framing === "blur_center" ? "btn-primary" : "btn-secondary"}" data-nle-cam="off">🎮 Blur Centro</button>
      <button type="button" class="btn btn-xs ${state.framing === "blur_fit" ? "btn-primary" : "btn-secondary"}" data-nle-cam="fit">🖥 Entero Sin Recorte</button>
      <button type="button" class="btn btn-xs ${state.framing === "crop_fill" ? "btn-primary" : "btn-secondary"}" data-nle-cam="fill">📱 Lleno Zoom</button>
      <button type="button" class="btn btn-xs btn-cyan" id="nle-qb-detect-cam">✨ Auto-Detectar</button>
      <button type="button" class="btn btn-xs btn-ghost" id="nle-qb-open-cam-box">⚙ Ajustar recuadro</button>`;
    bar.querySelectorAll("[data-nle-cam]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.nleCam;
        if (mode === "bottom" || mode === "top") {
          state.framing = "streamer_cam";
          state.camPos = mode;
          if ($("#cam-pos")) $("#cam-pos").value = mode;
        } else if (mode === "fill") {
          state.framing = "crop_fill";
        } else if (mode === "fit") {
          state.framing = "blur_fit";
        } else {
          state.framing = "blur_center";
        }
        $$(".mode-card").forEach((c) => c.classList.toggle("active", c.dataset.framing === state.framing));
        updatePreviewVisuals();
        renderNleTimeline();
        renderNleQuickBar();
      });
    });
    $("#nle-qb-detect-cam")?.addEventListener("click", () => $("#btn-detect-cam")?.click());
    $("#nle-qb-open-cam-box")?.addEventListener("click", () => {
      $$(".insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.pane === "framing"));
      $$(".insp-pane").forEach((p) => p.classList.toggle("active", p.id === "pane-framing"));
      const adv = $("#pane-framing .magic-advanced");
      if (adv) adv.open = true;
    });
    return;
  }

  if (focus === "sub") {
    const idx = state.nleSelectedSubIdx;
    const sub = idx >= 0 && state.subtitles[idx] ? state.subtitles[idx] : null;
    if (sub) {
      bar.innerHTML = `
        <span class="small" style="font-weight:800; color:#fde047;">💬 Frase #${idx + 1}:</span>
        <input type="text" id="nle-qb-sub-txt" value="${esc(sub.text)}" style="flex:1; min-width:150px;" />
        <input type="number" step="0.1" min="0" id="nle-qb-sub-st" value="${Number(sub.start || 0).toFixed(1)}" style="width:66px;" title="Inicio (s rel.)" />
        <span>→</span>
        <input type="number" step="0.1" min="0.2" id="nle-qb-sub-en" value="${Number(sub.end || 1).toFixed(1)}" style="width:66px;" title="Fin (s rel.)" />
        <button type="button" class="btn btn-xs btn-danger-soft" id="nle-qb-del-sub">🗑 Borrar</button>
        <button type="button" class="btn btn-xs btn-cyan" id="nle-qb-add-sub">+ Añadir frase aquí</button>`;
      $("#nle-qb-sub-txt")?.addEventListener("input", (e) => {
        state.subtitles[idx].text = e.target.value;
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
      });
      $("#nle-qb-sub-st")?.addEventListener("input", (e) => {
        state.subtitles[idx].start = Math.max(0, Number(e.target.value) || 0);
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
      });
      $("#nle-qb-sub-en")?.addEventListener("input", (e) => {
        state.subtitles[idx].end = Math.max(state.subtitles[idx].start + 0.2, Number(e.target.value) || 0.5);
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
      });
      $("#nle-qb-del-sub")?.addEventListener("click", () => {
        state.subtitles.splice(idx, 1);
        state.nleSelectedSubIdx = -1;
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
        renderNleQuickBar();
      });
    } else {
      bar.innerHTML = `
        <span class="small" style="font-weight:800; color:#fde047;">💬 Subtítulos (${state.subtitles.length}):</span>
        <span class="muted">Haz clic en cualquier bloque amarillo arriba para editarlo o moverlo.</span>
        <button type="button" class="btn btn-xs btn-cyan" id="nle-qb-add-sub">+ Añadir frase en tiempo actual</button>
        <button type="button" class="btn btn-xs btn-primary" id="nle-qb-gen-subs">✨ Generar con IA</button>`;
      $("#nle-qb-gen-subs")?.addEventListener("click", () => $("#btn-auto-subs")?.click());
    }
    $("#nle-qb-add-sub")?.addEventListener("click", () => {
      const rel = Math.max(0, (mainVideo.currentTime || state.clipStart) - state.clipStart);
      state.subtitles.push({ start: Number(rel.toFixed(2)), end: Number((rel + 2.2).toFixed(2)), text: "Nuevo subtítulo" });
      state.nleSelectedSubIdx = state.subtitles.length - 1;
      renderSubtitlesList();
      updateActiveSubtitleOverlay();
      renderNleQuickBar();
    });
    return;
  }

  if (focus === "music") {
    const mVolPct = Math.round((Number(state.musicVolume) || 0) * 100);
    bar.innerHTML = `
      <span class="small" style="font-weight:800; color:#6ee7b7;">🎵 Música:</span>
      <span class="muted">Volumen: <strong>${mVolPct}%</strong></span>
      <input type="range" id="nle-qb-mvol" min="0" max="1" step="0.02" value="${Number(state.musicVolume) || 0}" style="width:120px;" />
      <button type="button" class="btn btn-xs btn-secondary" id="nle-qb-mute-mus">🔇 Quitar música</button>
      <button type="button" class="btn btn-xs btn-cyan" id="nle-qb-open-mus">🎼 Elegir canción</button>`;
    $("#nle-qb-mvol")?.addEventListener("input", (e) => {
      state.musicVolume = Number(e.target.value) || 0;
      if ($("#music-volume")) $("#music-volume").value = String(state.musicVolume);
      if ($("#val-music-vol")) $("#val-music-vol").textContent = `${Math.round(state.musicVolume * 100)}%`;
      updateRangeUI();
      renderNleQuickBar();
    });
    $("#nle-qb-mute-mus")?.addEventListener("click", () => {
      state.musicVolume = 0;
      if ($("#music-volume")) $("#music-volume").value = "0";
      if ($("#val-music-vol")) $("#val-music-vol").textContent = "0%";
      updateRangeUI();
      renderNleQuickBar();
    });
    $("#nle-qb-open-mus")?.addEventListener("click", () => {
      $$(".insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.pane === "audio"));
      $$(".insp-pane").forEach((p) => p.classList.toggle("active", p.id === "pane-audio"));
    });
    return;
  }

  bar.innerHTML = `
    <span class="small" style="font-weight:800; color:#ffb88c;">🎬 Arrastra los tiradores naranjas para recortar o haz clic en cualquier pista (Título, Cámara, Subs, Música) para editarla aquí.</span>`;
}

function updateRangeUI() {
  const dur = mainVideo.duration || (state.activeVideo ? state.activeVideo.duration : 100) || 100;
  const s = Math.max(0, Math.min(dur, Number($("#clip-start").value) || 0));
  const e = Math.max(s + 0.5, Math.min(dur, Number($("#clip-end").value) || dur));
  state.clipStart = s;
  state.clipEnd = e;

  const leftPct = (s / dur) * 100;
  const widthPct = ((e - s) / dur) * 100;
  const selEl = $("#scrubber-selection");
  if (selEl) {
    selEl.style.left = `${leftPct}%`;
    selEl.style.width = `${Math.max(1.2, widthPct)}%`;
  }
  const tagEl = $("#nle-clip-tag");
  if (tagEl) tagEl.textContent = `Short (${(e - s).toFixed(1)}s)`;

  const titleBar = $("#nle-title-bar");
  if (titleBar) {
    titleBar.style.left = `${leftPct}%`;
    titleBar.style.width = `${Math.max(1.2, widthPct)}%`;
    const hTxt = (state.hookText || "").trim();
    const wTxt = (state.watermark || "").trim();
    titleBar.textContent = hTxt ? `🏷 ${hTxt}${wTxt ? " • " + wTxt : ""}` : `🏷 Sin título arriba${wTxt ? " • " + wTxt : ""} (clic para poner)`;
  }

  const camBar = $("#nle-cam-bar");
  if (camBar) {
    camBar.style.left = `${leftPct}%`;
    camBar.style.width = `${Math.max(1.2, widthPct)}%`;
    const camLabels = {
      streamer_cam: state.camPos === "top" ? "📷 Webcam Arriba (clic para cambiar)" : "📷 Webcam Abajo (clic para quitar/mover)",
      blur_center: "🎮 Blur Centro — Sin webcam (clic para cambiar)",
      blur_fit: "🖥 Entero Sin Recorte — Subtítulos intactos (clic para cambiar)",
      crop_fill: "📱 Pantalla Llena Zoom (clic para cambiar)",
      split_cinema: "🎬 Modo Cine (clic para cambiar)",
      dual_split: "🔀 2 Videos (clic para cambiar)",
    };
    camBar.textContent = camLabels[state.framing] || "📷 Encuadre";
  }

  const musBar = $("#nle-music-bar");
  if (musBar) {
    const mName = ($("#music-select")?.value || "").trim();
    musBar.style.left = `${leftPct}%`;
    musBar.style.width = `${Math.max(1.2, widthPct)}%`;
    musBar.textContent = state.musicVolume <= 0 ? "🔇 Sin música extra (clic para activar)" : `🎵 ${mName || "Beat Viral / Audio"} (${Math.round(state.musicVolume * 100)}%)`;
  }
  $("#clip-len-val").textContent = `${(e - s).toFixed(1)}s`;
  renderNleTimeline();
  renderNleQuickBar();
}

function renderNleTimeline() {
  const dur = mainVideo.duration || (state.activeVideo ? state.activeVideo.duration : 100) || 100;
  const ruler = $("#nle-ruler");
  if (ruler && dur > 0) {
    const step = dur <= 15 ? 2 : dur <= 45 ? 5 : dur <= 120 ? 10 : 30;
    const ticks = [];
    for (let t = 0; t <= dur; t += step) {
      const pct = (t / dur) * 100;
      ticks.push(`<span class="nle-ruler-tick" style="left:${pct}%;">${fmtTime(t).replace(".0", "")}</span>`);
    }
    ruler.innerHTML = ticks.join("");
  }
  const subsLane = $("#nle-subs-lane");
  if (subsLane) {
    const subs = Array.isArray(state.subtitles) ? state.subtitles : [];
    const baseSt = Number(state.clipStart) || 0;
    subsLane.innerHTML = subs
      .map((sub, i) => {
        const absS = Math.max(0, Math.min(dur, baseSt + (Number(sub.start) || 0)));
        const absE = Math.max(absS + 0.25, Math.min(dur, baseSt + (Number(sub.end) || 0)));
        const leftPct = (absS / dur) * 100;
        const wPct = Math.max(1.5, ((absE - absS) / dur) * 100);
        const selCls = i === state.nleSelectedSubIdx ? " is-selected" : "";
        return `<div class="nle-sub-pill${selCls}" data-nle-sub="${i}" data-seek="${absS}" style="left:${leftPct}%;width:${wPct}%;" title="${esc(sub.text)}">${esc(sub.text)}<span class="nle-sub-resize" data-nle-sub-resize="${i}" title="Arrastra para ajustar duración"></span></div>`;
      })
      .join("");
    subsLane.querySelectorAll("[data-nle-sub]").forEach((pill) => {
      pill.addEventListener("pointerdown", (ev) => {
        ev.stopPropagation();
        const idx = Number(pill.dataset.nleSub);
        const isResize = Boolean(ev.target.closest("[data-nle-sub-resize]"));
        window._nleStartSubDrag?.(idx, isResize ? "sub-resize" : "sub-move", ev.clientX);
        const t = Number(pill.dataset.seek) || 0;
        mainVideo.currentTime = t;
        bgVideo.currentTime = t;
        syncNlePlayhead(t);
        setNleFocus("sub", idx);
      });
    });
  }
}

function updatePreviewVisuals() {
  const box = $("#preview-916-box");
  const camClass = state.framing === "streamer_cam" && state.camPos === "bottom" ? "cam-bottom" : "";
  box.className = `preview-916 mode-${state.framing} ${camClass} ${state.previewMode === "original" ? "original-mode" : ""}`;

  const secGrp = $("#secondary-video-group");
  if (secGrp) secGrp.classList.toggle("hidden", state.framing !== "dual_split");
  const camGrp = $("#streamer-cam-group");
  if (camGrp) camGrp.classList.toggle("hidden", state.framing !== "streamer_cam");

  // Color filters & volume & playback speed
  const cssBright = 1 + state.brightness;
  const filterStr = `brightness(${cssBright}) contrast(${state.contrast}) saturate(${state.saturation})`;
  mainVideo.style.filter = filterStr;
  mainVideo.style.objectPosition = `${state.panX * 100}% center`;
  mainVideo.playbackRate = state.speed;
  bgVideo.playbackRate = state.speed;
  if (secondaryVideo) secondaryVideo.playbackRate = state.speed;
  mainVideo.volume = Math.min(1, state.origVolume);

  // Hook overlay
  const hookEl = $("#overlay-hook");
  if (state.hookText.trim() && state.hookSize > 0 && state.previewMode === "vertical") {
    hookEl.textContent = state.hookText;
    hookEl.style.color = state.hookColor;
    hookEl.style.fontSize = `${Math.round(state.hookSize * 0.27)}px`;
    hookEl.classList.toggle("with-bg", state.hookBg);
    hookEl.classList.remove("hidden");
  } else {
    hookEl.classList.add("hidden");
  }

  // Watermark overlay
  const wmEl = $("#overlay-watermark");
  if (state.watermark.trim() && state.watermarkSize > 0 && state.previewMode === "vertical") {
    wmEl.textContent = state.watermark;
    wmEl.style.fontSize = `${Math.round(state.watermarkSize * 0.27)}px`;
    wmEl.classList.remove("hidden");
  } else {
    wmEl.classList.add("hidden");
  }

  updateActiveSubtitleOverlay();
  drawCamPreviewFrame();
  if ($("#nle-title-bar") || $("#nle-cam-bar")) updateRangeUI();
}

function drawCamPreviewFrame() {
  if (state.framing !== "streamer_cam" || state.previewMode === "original") return;
  const canvas = $("#cam-preview-canvas");
  if (!canvas || !mainVideo.videoWidth || !mainVideo.videoHeight) return;
  const ctx = canvas.getContext("2d");
  const vw = mainVideo.videoWidth;
  const vh = mainVideo.videoHeight;
  const sx = Math.max(0, state.camX * vw);
  const sy = Math.max(0, state.camY * vh);
  const sw = Math.max(10, Math.min(vw - sx, state.camW * vw));
  const sh = Math.max(10, Math.min(vh - sy, state.camH * vh));
  ctx.drawImage(mainVideo, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
}

function updateActiveSubtitleOverlay() {
  const subEl = $("#overlay-sub");
  if (state.previewMode !== "vertical") {
    subEl.classList.add("hidden");
    return;
  }
  const relTime = Math.max(0, (mainVideo.currentTime || 0) - state.clipStart);
  const active = state.subtitles.find((s) => relTime >= s.start && relTime <= s.end);
  if (!active || !active.text.trim()) {
    subEl.classList.add("hidden");
    return;
  }
  subEl.textContent = active.text;
  subEl.style.color = state.subColor;
  subEl.style.fontSize = `${Math.round(state.subSize * 0.27)}px`;
  subEl.classList.toggle("box-style", state.subStyle === "box");
  subEl.classList.remove("hidden");
}

function togglePlay() {
  if (!mainVideo.src) return;
  if (mainVideo.paused) {
    if ($("#chk-loop-clip").checked && (mainVideo.currentTime < state.clipStart || mainVideo.currentTime >= state.clipEnd)) {
      mainVideo.currentTime = state.clipStart;
    }
    mainVideo.play();
    bgVideo.currentTime = mainVideo.currentTime;
    bgVideo.play().catch(() => {});
    if (state.framing === "dual_split" && secondaryVideo.src) {
      secondaryVideo.play().catch(() => {});
    }
  } else {
    mainVideo.pause();
    bgVideo.pause();
    secondaryVideo.pause();
  }
}

mainVideo.addEventListener("play", () => {
  $("#btn-play").textContent = "⏸ Pausa";
});
mainVideo.addEventListener("pause", () => {
  $("#btn-play").textContent = "▶ Play";
  bgVideo.pause();
  secondaryVideo.pause();
});
mainVideo.addEventListener("loadedmetadata", () => {
  const dur = mainVideo.duration || 0;
  $("#seek-slider").max = String(dur);
  $("#dur-time-txt").textContent = fmtTime(dur);
  updateRangeUI();
  updateActiveSubtitleOverlay();
  drawCamPreviewFrame();
  if ($("#nle-title-bar") || $("#nle-cam-bar")) updateRangeUI();
});
const _onMainFrameReady = async () => {
  drawCamPreviewFrame();
  updateActiveSubtitleOverlay();
  if (mainVideo.readyState >= 2 && mainVideo.videoWidth === 0 && !state.hevcRepairTried) {
    state.hevcRepairTried = true;
    const srcName = state.activeVideo?.filename;
    if (srcName && state.editingFallbackExportUrl) {
      try {
        toast("🎬 Convirtiendo video para verlo en el editor...", false);
        const conv = await api(`/api/videos/${encodeURIComponent(srcName)}/ensure-playable`, { method: "POST" });
        if (conv && conv.url) {
          const playUrl = `${conv.url}?t=${Date.now()}`;
          mainVideo.src = playUrl;
          bgVideo.src = playUrl;
          mainVideo.load();
          bgVideo.load();
          return;
        }
      } catch (_) {}
      mainVideo.src = state.editingFallbackExportUrl;
      bgVideo.src = state.editingFallbackExportUrl;
      state.framing = "crop_fill";
      state.clipStart = 0;
      state.clipEnd = mainVideo.duration || 20;
      mainVideo.load();
      bgVideo.load();
      updatePreviewVisuals();
    }
  }
};
function syncNlePlayhead(curSec = null) {
  const cur = curSec !== null ? Number(curSec) : (mainVideo.currentTime || 0);
  const dur = mainVideo.duration || (state.activeVideo ? state.activeVideo.duration : 1) || 1;
  if ($("#cur-time-txt")) $("#cur-time-txt").textContent = fmtTime(cur);
  if ($("#seek-slider")) $("#seek-slider").value = String(cur);
  const ph = $("#scrubber-playhead");
  const vLane = $("#nle-video-lane");
  if (ph) {
    if (vLane && vLane.clientWidth > 0) {
      const offsetL = vLane.offsetLeft || 74;
      ph.style.left = `${offsetL + Math.max(0, Math.min(1, cur / dur)) * vLane.clientWidth}px`;
    } else {
      ph.style.left = `${Math.max(0, Math.min(100, (cur / dur) * 100))}%`;
    }
  }
}

mainVideo.addEventListener("loadeddata", _onMainFrameReady);
mainVideo.addEventListener("canplay", _onMainFrameReady);
mainVideo.addEventListener("seeked", () => {
  syncNlePlayhead();
  drawCamPreviewFrame();
  updateActiveSubtitleOverlay();
});
mainVideo.addEventListener("timeupdate", () => {
  const cur = mainVideo.currentTime || 0;
  syncNlePlayhead(cur);

  if (Math.abs(bgVideo.currentTime - cur) > 0.25) {
    bgVideo.currentTime = cur;
  }

  if ($("#chk-loop-clip").checked && !mainVideo.paused && cur >= state.clipEnd) {
    mainVideo.currentTime = state.clipStart;
    bgVideo.currentTime = state.clipStart;
  }
  updateActiveSubtitleOverlay();
  drawCamPreviewFrame();
  if ($("#nle-title-bar") || $("#nle-cam-bar")) updateRangeUI();
});

function drawCamPreviewFrame() {
  if (state.framing !== "streamer_cam" || state.previewMode === "original") return;
  const canvas = $("#cam-preview-canvas");
  if (!canvas || !mainVideo.videoWidth || !mainVideo.videoHeight) return;
  const ctx = canvas.getContext("2d");
  const vw = mainVideo.videoWidth;
  const vh = mainVideo.videoHeight;
  const sx = Math.max(0, state.camX * vw);
  const sy = Math.max(0, state.camY * vh);
  const sw = Math.max(10, Math.min(vw - sx, state.camW * vw));
  const sh = Math.max(10, Math.min(vh - sy, state.camH * vh));
  ctx.drawImage(mainVideo, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
}

(function camRenderLoop() {
  if (!mainVideo.paused && state.framing === "streamer_cam") {
    drawCamPreviewFrame();
  }
  requestAnimationFrame(camRenderLoop);
})();

// ---------------- SUBTITLES EDITOR ----------------
function renderSubtitlesList() {
  const box = $("#subtitles-list");
  if (!state.subtitles.length) {
    box.innerHTML = `<div class="muted small">Sin subtítulos aún. Usa "+ En tiempo actual" o pega un texto arriba.</div>`;
    renderNleTimeline();
    return;
  }
  box.innerHTML = state.subtitles
    .map(
      (s, i) => `
      <div class="sub-row" data-sub-idx="${i}">
        <input type="number" step="0.1" min="0" value="${Number(s.start) || 0}" data-f="start" title="Inicio (s)" />
        <input type="number" step="0.1" min="0" value="${Number(s.end) || 0}" data-f="end" title="Fin (s)" />
        <input type="text" value="${esc(s.text)}" data-f="text" placeholder="Texto..." />
        <button class="btn btn-xs btn-danger-soft" data-del-sub="${i}" title="Eliminar línea">✕</button>
      </div>`
    )
    .join("");

  box.querySelectorAll(".sub-row").forEach((row) => {
    const idx = Number(row.dataset.subIdx);
    row.querySelectorAll("input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const f = inp.dataset.f;
        state.subtitles[idx][f] = f === "text" ? inp.value : Number(inp.value) || 0;
        updateActiveSubtitleOverlay();
        renderNleTimeline();
      });
    });
  });

  box.querySelectorAll("[data-del-sub]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.subtitles.splice(Number(btn.dataset.delSub), 1);
      renderSubtitlesList();
      updateActiveSubtitleOverlay();
    });
  });
  renderNleTimeline();
}

// ---------------- QUEUE & EXPORT ----------------
function buildCurrentClipPayload(overrideName = null, overrideStart = null, overrideEnd = null) {
  return {
    source_filename: state.activeVideo.filename,
    secondary_filename: state.framing === "dual_split" ? (state.secondaryFilename || null) : null,
    clip_name: overrideName || $("#export-clip-name").value || "gta6_clip",
    start: overrideStart !== null ? overrideStart : state.clipStart,
    end: overrideEnd !== null ? overrideEnd : state.clipEnd,
    framing: state.framing,
    cam_x: state.camX,
    cam_y: state.camY,
    cam_w: state.camW,
    cam_h: state.camH,
    cam_pos: state.camPos,
    pan_x: state.panX,
    brightness: state.brightness,
    contrast: state.contrast,
    saturation: state.saturation,
    speed: state.speed,
    fps: Number($("#export-fps").value) || 30,
    orig_volume: state.origVolume,
    music_filename: state.musicFilename || null,
    music_volume: state.musicVolume,
    hook_text: state.hookText,
    hook_color: state.hookColor,
    hook_bg: state.hookBg,
    hook_size: state.hookSize,
    watermark: state.watermark,
    watermark_size: state.watermarkSize,
    sub_color: state.subColor,
    sub_size: state.subSize,
    sub_style: state.subStyle,
    streamer_name: state.editingStreamerName || "",
    subtitles: state.subtitles.map((s) => ({ ...s })),
  };
}

function renderQueue() {
  const box = $("#clip-queue");
  $("#queue-count-btn").textContent = String(state.queue.length);
  if (!state.queue.length) {
    box.innerHTML = `<span class="muted small">Cola de clips vacía. Marca un rango y pulsa "+ Añadir a Cola" o usa Auto-Detectar.</span>`;
    return;
  }
  box.innerHTML = state.queue
    .map(
      (q, i) => `
      <div class="queue-pill" data-load-q="${i}">
        <span>${esc(q.label)} (${fmtTime(q.start)} - ${fmtTime(q.end)})</span>
        <button data-del-q="${i}" title="Quitar">✕</button>
      </div>`
    )
    .join("");

  box.querySelectorAll("[data-load-q]").forEach((pill) => {
    pill.addEventListener("click", (e) => {
      if (e.target.dataset.delQ !== undefined) return;
      const item = state.queue[Number(pill.dataset.loadQ)];
      if (!item) return;
      $("#clip-start").value = item.start;
      $("#clip-end").value = item.end;
      if (item.hook_text) {
        state.hookText = item.hook_text;
        $("#hook-text").value = item.hook_text;
      }
      if (Array.isArray(item.subtitles) && item.subtitles.length) {
        state.subtitles = item.subtitles.map((s) => ({ ...s }));
        renderSubtitlesList();
      }
      updateRangeUI();
      updatePreviewVisuals();
      mainVideo.currentTime = item.start;
      bgVideo.currentTime = item.start;
    });
  });

  box.querySelectorAll("[data-del-q]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.queue.splice(Number(btn.dataset.delQ), 1);
      renderQueue();
    });
  });
}

async function startRenderBatch(clipsPayload) {
  const b1 = $("#btn-export-current");
  const b2 = $("#btn-export-queue");
  const setDisabled = (v) => {
    if (b1) b1.disabled = v;
    if (b2) b2.disabled = v;
  };
  try {
    setDisabled(true);
    setEditingControlsLocked(true);
    state.isEditingClip = true;
    const estInit = clipsPayload.length * 20;
    state.editingInfo = { progress: 4, message: "Iniciando retoque del clip...", eta_sec: estInit, elapsed_sec: 0 };
    renderExportsGallery();
    setEditorStatus("", `⏳ <strong>Exportando en 1080×1920...</strong> (~${estInit}s)`);
    const res = await api("/api/render", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clips: clipsPayload }),
    });
    toast(`⏳ Exportando clip en 1080×1920 (~${estInit}s)...`);
    pollJob(
      res.job_id,
      async () => {
        setDisabled(false);
        state.isEditingClip = false;
        state.editingInfo = null;
        setEditorStatus("is-done", "✅ <strong>¡Clip 1080×1920 exportado!</strong>");
        toast("¡Clip editado y listo!");
        await refreshLibrary();
        switchTab("publish");
      },
      (errMsg) => {
        setDisabled(false);
        state.isEditingClip = false;
        state.editingInfo = null;
        setEditorStatus("is-error", `❌ <strong>Error al exportar:</strong> ${esc(errMsg || "Falló la exportación")}`);
        renderExportsGallery();
        showFullscreenError("No se pudo exportar el clip", errMsg || "Falló la exportación");
      },
      (job) => {
        const pct = Math.round(job.progress || 0);
        const etaTxt = job.eta_sec ? `Falta aprox. ~${fmtDurationWords(job.eta_sec)}` : "Calculando...";
        const elapTxt = job.elapsed_sec ? `Transcurrido: ${fmtDurationWords(job.elapsed_sec)}` : "";
        setEditorStatus(
          "",
          `<div style="display:flex;justify-content:space-between;gap:8px;font-size:12.5px;">
             <span>⏳ <strong>${esc(job.message || "Exportando...")}</strong></span>
             <span style="color:var(--cyan);font-weight:700;">${pct}%</span>
           </div>
           <div class="magic-progress-track"><div class="magic-progress-fill" style="width:${Math.max(4, Math.min(100, pct))}%"></div></div>
           <div class="small muted" style="margin-top:4px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
             <span>${esc(etaTxt)} • ${esc(elapTxt)}</span>
             <button type="button" class="btn btn-xs btn-danger-soft" id="btn-inline-cancel-editor">✕ Cancelar Edición</button>
           </div>`
        );
        $("#btn-inline-cancel-editor")?.addEventListener("click", openCancelEditModal);
      }
    );
  } catch (err) {
    setDisabled(false);
    setEditingControlsLocked(false);
    state.isEditingClip = false;
    state.editingInfo = null;
    setEditorStatus("is-error", `❌ <strong>Error:</strong> ${esc(err.message)}`);
    renderExportsGallery();
    showFullscreenError("No se pudo exportar el clip", err.message);
  }
}

// ---------------- EVENT BINDINGS ----------------
function bindEvents() {
  // Main nav & Home / Donate modal
  $$(".nav-btn").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  if ($("#brand-home-btn")) $("#brand-home-btn").addEventListener("click", () => switchTab("home"));
  if ($("#btn-start-free")) $("#btn-start-free").addEventListener("click", () => switchTab("explore"));
  const jumpDiscoverPreset = (preset) => {
    switchTab("explore");
    switchCreatorMode("discover");
    const chips = $$("#kt-quick-chips .chip");
    let target = chips[0];
    if (preset === "live") {
      target = chips.find((c) => c.dataset.ctype === "live") || target;
    } else if (preset === "vods") {
      target = chips.find((c) => c.dataset.ctype === "vods") || target;
    }
    target?.click();
  };
  $("#btn-hero-live-kick")?.addEventListener("click", () => jumpDiscoverPreset("live"));
  $$("#magic-quick-discover-bar [data-go-discover]").forEach((btn) => {
    btn.addEventListener("click", () => jumpDiscoverPreset(btn.dataset.goDiscover || "featured"));
  });
  $("#btn-paste-url")?.addEventListener("click", async () => {
    const inp = $("#magic-url");
    if (!inp) return;
    try {
      const txt = (await navigator.clipboard.readText()).trim();
      if (!txt) return toast("Tu portapapeles está vacío; copia primero un link.", true);
      inp.value = txt;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      toast("📋 Enlace pegado");
    } catch (_) {
      inp.focus();
      toast("Pega el enlace aquí con Ctrl+V");
    }
  });
  $$("#creator-mode-tabs .creator-mode-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchCreatorMode(btn.dataset.creatorMode || "upload"));
  });
  $("#topbar-quota-pill")?.addEventListener("click", () => {
    switchTab("explore");
    switchCreatorMode("upload");
    $("#user-quota-bar")?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
  const openDonate = () => $("#donate-modal")?.classList.remove("hidden");
  const closeDonate = () => $("#donate-modal")?.classList.add("hidden");
  if ($("#btn-open-donate")) $("#btn-open-donate").addEventListener("click", openDonate);
  if ($("#btn-hero-donate")) $("#btn-hero-donate").addEventListener("click", openDonate);
  if ($("#btn-close-donate")) $("#btn-close-donate").addEventListener("click", closeDonate);
  if ($("#donate-modal")) {
    $("#donate-modal").addEventListener("click", (e) => {
      if (e.target === $("#donate-modal")) closeDonate();
    });
  }
  $("#btn-close-fs-error")?.addEventListener("click", closeFullscreenError);
  $("#fullscreen-error-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#fullscreen-error-modal")) closeFullscreenError();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("#fullscreen-error-modal") && !$("#fullscreen-error-modal").classList.contains("hidden")) {
      closeFullscreenError();
    }
    if ($("#clip-preview-modal") && !$("#clip-preview-modal").classList.contains("hidden")) {
      closeClipPreviewModal();
    }
    if ($("#cancel-edit-modal") && !$("#cancel-edit-modal").classList.contains("hidden")) {
      closeCancelEditModal();
    }
  });

  // Inspector tabs
  $$(".insp-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".insp-tab").forEach((b) => b.classList.toggle("active", b === btn));
      $$(".insp-pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${btn.dataset.pane}`));
    });
  });

  // One-click Magic Shorts
  if ($("#magic-music-mode")) {
    const syncManualMusicRow = () => {
      const row = $("#magic-manual-music-row");
      if (!row) return;
      row.classList.toggle("hidden", $("#magic-music-mode").value !== "manual");
    };
    $("#magic-music-mode").addEventListener("change", syncManualMusicRow);
    syncManualMusicRow();
  }
  if ($("#magic-music-upload-input")) {
    $("#magic-music-upload-input").addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      const st = $("#magic-music-upload-status");
      if (st) st.textContent = `⏳ Subiendo ${f.name}...`;
      const fd = new FormData();
      fd.append("file", f);
      try {
        const res = await api("/api/music/upload", { method: "POST", body: fd });
        await refreshLibrary();
        if ($("#magic-music-select") && res.filename) {
          $("#magic-music-select").value = res.filename;
        }
        if (st) st.textContent = `✅ Lista: ${res.filename}`;
        toast("✔ Canción subida y seleccionada");
      } catch (err) {
        if (st) st.textContent = `❌ ${err.message}`;
        toast(err.message, true);
      }
    });
  }
  if ($("#magic-source-select")) {
    $("#magic-source-select").addEventListener("change", () => {
      const fn = $("#magic-source-select").value;
      const found = state.sources.find((s) => s.filename === fn);
      if (fn && $("#magic-url")) {
        $("#magic-url").value = "";
        checkKickLiveUrlBadge("");
      }
      renderMagicUploadReady(found || null);
      renderMagicUploadedChips();
    });
  }
  if ($("#magic-url")) {
    $("#magic-url").addEventListener("input", () => {
      const val = $("#magic-url").value.trim();
      if (val && $("#magic-source-select")?.value) {
        $("#magic-source-select").value = "";
        renderMagicUploadReady(null);
        renderMagicUploadedChips();
      }
      updateMagicClipCapacity(0, isVodReplayUrl(val));
      checkKickLiveUrlBadge(val);
    });
  }
  $("#btn-live-last30")?.addEventListener("click", () => {
    const startMin = _kickLiveLastAiredSec > 1800 ? Math.floor((_kickLiveLastAiredSec - 1800) / 60) : 0;
    if ($("#magic-vod-start-min")) $("#magic-vod-start-min").value = String(startMin);
    if ($("#magic-vod-end-min")) $("#magic-vod-end-min").value = "";
    toast(`🕒 Ajustado para buscar mejores momentos desde el minuto ${startMin} hasta ahora`);
  });
  $("#btn-live-all")?.addEventListener("click", () => {
    if ($("#magic-vod-start-min")) $("#magic-vod-start-min").value = "";
    if ($("#magic-vod-end-min")) $("#magic-vod-end-min").value = "";
    toast("📺 Ajustado para analizar todo lo emitido en el directo hasta ahora");
  });
  $("#magic-clip-dur")?.addEventListener("change", () => {
    const fn = $("#magic-source-select")?.value;
    const found = fn ? state.sources.find((s) => s.filename === fn) : null;
    const urlVal = $("#magic-url")?.value.trim() || "";
    updateMagicClipCapacity(Number(found?.duration) || 0, isVodReplayUrl(urlVal));
  });
  if ($("#magic-clip-form")) {
    $("#magic-clip-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const url = $("#magic-url")?.value.trim() || "";
      const source_filename = $("#magic-source-select")?.value || "";
      const num_clips = Number($("#magic-num-clips")?.value) || 2;
      const watermark = $("#magic-watermark")?.value.trim() || "@ViceClipsrs";
      const title_style = $("#magic-title-style")?.value || "viral";
      const music_mode = $("#magic-music-mode")?.value || "auto_smart";
      const music_filename = $("#magic-music-select")?.value || "";
      const rawMusicVol = $("#magic-music-volume")?.value;
      const music_volume = rawMusicVol !== undefined && rawMusicVol !== "" && Number.isFinite(Number(rawMusicVol))
        ? Number(rawMusicVol)
        : 0.14;
      const clip_duration_sec = Number($("#magic-clip-dur")?.value) || 24;
      const cam_mode = $("#magic-cam-mode")?.value || "auto_bottom";
      const rawSubMode = $("#magic-subs-enabled")?.value || "auto";
      const subtitles_enabled = rawSubMode !== "0";
      const subtitles_mode = rawSubMode === "always" ? "always" : (rawSubMode === "0" ? "none" : "auto");
      const rawSubSize = $("#magic-sub-size")?.value;
      const sub_size = rawSubSize !== undefined && rawSubSize !== "" && Number.isFinite(Number(rawSubSize))
        ? Number(rawSubSize)
        : 96;
      const hook_size = $("#magic-hook-size") ? Number($("#magic-hook-size").value) : 58;
      const rawWmSize = $("#magic-watermark-size")?.value;
      const watermark_size = rawWmSize !== undefined && rawWmSize !== "" && Number.isFinite(Number(rawWmSize))
        ? Number(rawWmSize)
        : 32;
      const is_gta6 = ($("#magic-is-gta6")?.value || "0") === "1";

      if (!url && !source_filename) {
        return showFullscreenError("Falta elegir un video", "Pega un link de Kick, Twitch o TikTok, o sube primero tu video .mp4.");
      }
      if (url && isYoutubeUrl(url)) {
        const ytDisabledMsg = "Los enlaces directos de YouTube están desactivados porque YouTube bloquea servidores cloud. Sube el archivo .mp4 directo aquí (hasta 1 GB) o pega un link de Twitch, Kick o TikTok.";
        const jobBox = $("#magic-job-status");
        if (jobBox) {
          jobBox.className = "magic-job-status is-error";
          jobBox.innerHTML = `⚠️ <strong>Enlace de YouTube no soportado:</strong> ${esc(ytDisabledMsg)} <label for="local-video-input" class="btn btn-xs btn-cyan" style="margin-left:8px; cursor:pointer;">📁 Subir .mp4</label>`;
        }
        return showFullscreenError("Enlace de YouTube no soportado", ytDisabledMsg);
      }
      const jobBox = $("#magic-job-status");
      const setJobBox = (cls, html) => {
        if (!jobBox) return;
        jobBox.className = `magic-job-status ${cls}`.trim();
        jobBox.innerHTML = html;
      };
      try {
        setJobBox("", "⏳ <strong>Iniciando creación automática de Shorts...</strong>");
        toast("⚡ Creando y editando tus Shorts...");
        const estDefault = num_clips * (22 + (subtitles_enabled ? 12 : 4)) + (url ? 12 : 0);
        state.isEditingClip = true;
        setEditingControlsLocked(true);
        state.editingInfo = { progress: 3, message: "Iniciando edición...", eta_sec: estDefault, elapsed_sec: 0 };
        renderExportsGallery();

        const rawVodStart = $("#magic-vod-start-min")?.value;
        const rawVodEnd = $("#magic-vod-end-min")?.value;
        const vod_start_min = rawVodStart !== undefined && rawVodStart !== "" ? Number(rawVodStart) : null;
        const vod_end_min = rawVodEnd !== undefined && rawVodEnd !== "" ? Number(rawVodEnd) : null;

        const res = await api("/api/magic-clip", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: url || null,
            source_filename: source_filename || null,
            title_hint: state.pendingMagicTitleHint || null,
            streamer_name: state.pendingMagicStreamer || "",
            num_clips,
            vod_start_min,
            vod_end_min,
            watermark,
            title_style,
            music_mode,
            music_filename,
            music_volume,
            clip_duration_sec,
            cam_mode,
            subtitles_enabled,
            subtitles_mode,
            sub_size,
            hook_size,
            watermark_size,
            is_gta6,
          }),
        });
        state.pendingMagicTitleHint = "";
        state.pendingMagicStreamer = "";
        pollJob(
          res.job_id,
          async (job) => {
            state.isEditingClip = false;
            state.editingInfo = null;
            const warn = job.result?.warning || "";
            setJobBox(
              warn ? "is-done is-warning" : "is-done",
              `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
                 <span>${warn ? "⚠️" : "✅"} <strong>${esc(job.message || "¡Shorts y miniaturas listos!")}</strong></span>
                 <button type="button" class="btn btn-xs btn-primary" id="btn-go-publish-after-magic">📱 Ver Editados en 1080×1920</button>
               </div>`
            );
            $("#btn-go-publish-after-magic")?.addEventListener("click", () => switchTab("publish"));
            toast(warn ? `⚠️ ${warn}` : (job.message || "⚡ ¡Shorts y miniaturas listos!"));
            await refreshLibrary();
            switchTab("publish");
          },
          (errMsg) => {
            state.isEditingClip = false;
            state.editingInfo = null;
            renderExportsGallery();
            if (isCookiesNeededError(errMsg)) {
              const titleLine = state.hasCookies
                ? "🔐 YouTube bloqueó el servidor (aun con cookies)"
                : "🔐 YouTube pidió verificación (+18 o Anti-Bot)";
              const btnsHtml = state.hasCookies
                ? `<label for="local-video-input" class="btn btn-sm btn-primary" style="cursor:pointer;">📁 Subir Video (.mp4) Directo (Recomendado)</label>
                   <button type="button" class="btn btn-sm btn-cyan" id="btn-err-go-cookies">🍪 Reemplazar Cookies (Tutorial Incógnito)</button>`
                : `<button type="button" class="btn btn-sm btn-cyan" id="btn-err-go-cookies">🍪 Subir Cookies + Ver Tutorial (3 pasos)</button>
                   <label for="local-video-input" class="btn btn-sm btn-primary" style="cursor:pointer;">📁 Subir Video (.mp4) Directo</label>`;
              setJobBox(
                "is-error is-error-big",
                `<div style="font-size:17px; font-weight:800; margin-bottom:6px;">${titleLine}</div>
                 <div style="margin-bottom:12px;">${esc(errMsg)}</div>
                 <div style="display:flex; gap:10px; flex-wrap:wrap;">${btnsHtml}</div>`
              );
              $("#btn-err-go-cookies")?.addEventListener("click", jumpToCookiesTutorial);
              openCookiesHelpModal(errMsg);
            } else {
              setJobBox("is-error", `❌ <strong>No se pudo crear el Short:</strong> ${esc(errMsg)}`);
              showFullscreenError("No se pudo crear el Short", errMsg);
            }
          },
          (job) => {
            const pct = Math.round(job.progress || 0);
            const etaTxt = job.eta_sec ? `⏱ Falta aprox.: ~${fmtDurationWords(job.eta_sec)}` : "Calculando tiempo...";
            const elapTxt = job.elapsed_sec ? `Transcurrido: ${fmtDurationWords(job.elapsed_sec)}` : "";
            setJobBox(
              "",
              `<div style="display:flex;justify-content:space-between;gap:10px;">
                 <span>🔒 <strong>${esc(job.message || "Editando en 1080×1920...")}</strong></span>
                 <span style="color:var(--cyan);font-weight:700;">${pct}%</span>
               </div>
               <div class="magic-progress-track"><div class="magic-progress-fill" style="width:${Math.max(3, Math.min(100, pct))}%"></div></div>
               <div class="small muted" style="margin-top:6px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
                 <span>${esc(etaTxt)} • ${esc(elapTxt)}</span>
                 <button type="button" class="btn btn-xs btn-danger-soft" id="btn-inline-cancel-magic">✕ Cancelar y Volver a Configurar</button>
               </div>`
            );
            $("#btn-inline-cancel-magic")?.addEventListener("click", openCancelEditModal);
          }
        );
      } catch (err) {
        state.isEditingClip = false;
        state.editingInfo = null;
        setEditingControlsLocked(false);
        renderExportsGallery();
        setJobBox("is-error", `❌ <strong>Error:</strong> ${esc(err.message)}`);
        showFullscreenError("No se pudo crear el Short", err.message);
      }
    });
  }

  // Kick & Twitch clips discovery + URL import
  $("#kt-content-type")?.addEventListener("change", () => {
    if ($("#kt-content-type").value === "live" && $("#kt-platform")) {
      $("#kt-platform").value = "kick";
    }
  });
  $("#kt-discover-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const plat = $("#kt-platform")?.value || "kick";
    const ch = $("#kt-channel")?.value.trim() || "";
    const tr = $("#kt-range")?.value || "week";
    const ctype = $("#kt-content-type")?.value || "clips";
    const btn = $("#btn-kt-search");
    try {
      await withButtonLoading(btn, "Buscando", plat === "twitch" ? 7 : 3, () => discoverKickTwitchClips(plat, ch, tr, ctype));
    } catch (_) {}
  });
  $$("#kt-quick-chips .chip").forEach((c) => {
    c.addEventListener("click", async () => {
      $$("#kt-quick-chips .chip").forEach((x) => x.classList.toggle("active", x === c));
      const plat = c.dataset.plat || "kick";
      const ch = c.dataset.ch || "";
      const ctype = c.dataset.ctype || "clips";
      if ($("#kt-content-type")) $("#kt-content-type").value = ctype;
      if (plat === "featured") {
        const btn = $("#btn-kt-search");
        try {
          await withButtonLoading(btn, "Cargando virales", 4, () => loadFeaturedIntoKickTwitch());
        } catch (_) {}
        return;
      }
      if ($("#kt-platform")) $("#kt-platform").value = plat;
      if ($("#kt-channel")) $("#kt-channel").value = ch;
      const btn = $("#btn-kt-search");
      try {
        await withButtonLoading(btn, "Buscando", plat === "twitch" ? 7 : 3, () =>
          discoverKickTwitchClips(plat, ch, $("#kt-range")?.value || "week", ctype)
        );
      } catch (_) {}
    });
  });

  // Search & URL import (YouTube search/embed removed)
  $("#yt-search-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("#yt-query")?.value.trim();
    if (q) runYoutubeSearch(q);
  });
  $$("#quick-queries .chip").forEach((c) => {
    c.addEventListener("click", () => {
      if ($("#yt-query")) $("#yt-query").value = c.dataset.q;
      runYoutubeSearch(c.dataset.q);
    });
  });
  $("#url-import-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const u = $("#direct-url-input")?.value.trim();
    if (!u) {
      return toast("Pega un enlace de Twitch, Kick o TikTok primero.", true);
    }
    if (isYoutubeUrl(u)) {
      return toast("Los enlaces de YouTube están desactivados. Sube tu .mp4 (hasta 2 GB) o pega un link de Twitch, Kick o TikTok.", true);
    }
    const q = $("#direct-url-quality")?.value || "1080";
    startYoutubeDownload(u, "Enlace directo", q, false);
  });

  $("#btn-capture-streams")?.addEventListener("click", async () => {
    const urls = ($("#multi-stream-urls")?.value || "")
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!urls.length) return toast("Pega al menos un link de Twitch o Kick", true);
    if (urls.some((u) => isYoutubeUrl(u))) {
      return toast("Los enlaces de YouTube están desactivados; usa links de Twitch o Kick.", true);
    }
    const duration_sec = Number($("#multi-stream-sec").value) || 45;
    try {
      const res = await api("/api/streams/capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls, duration_sec }),
      });
      toast(`Capturando ${urls.length} stream(s) en paralelo...`);
      pollJob(res.job_id, (job) => {
        const cap = job.result?.captured || [];
        toast(`✔ ${cap.length} stream(s) capturados en tu biblioteca`);
        refreshLibrary();
      });
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Dropzone & Local upload (plus drag-and-drop anywhere on main magic card)
  const dz = $("#dropzone");
  const magicCard = $(".magic-hero-card");
  $("#local-video-input").addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) uploadLocalVideo(f);
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files[0]) uploadLocalVideo(e.dataTransfer.files[0]);
  });
  if (magicCard) {
    magicCard.addEventListener("dragover", (e) => {
      e.preventDefault();
      magicCard.classList.add("is-dragover");
    });
    magicCard.addEventListener("dragleave", (e) => {
      if (!magicCard.contains(e.relatedTarget)) magicCard.classList.remove("is-dragover");
    });
    magicCard.addEventListener("drop", (e) => {
      e.preventDefault();
      magicCard.classList.remove("is-dragover");
      const f = e.dataTransfer?.files?.[0];
      if (f) uploadLocalVideo(f);
    });
  }

  // 1-Click Magic Style Presets
  $$("#magic-preset-chips [data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#magic-preset-chips [data-preset]").forEach((b) => b.classList.toggle("active", b === btn));
      const p = btn.dataset.preset;
      const setVal = (sel, val) => {
        const el = $(sel);
        if (el) el.value = String(val);
      };
      if (p === "viral") {
        setVal("#magic-cam-mode", "auto_bottom");
        setVal("#magic-subs-enabled", "auto");
        setVal("#magic-sub-size", "96");
        setVal("#magic-hook-size", "56");
        setVal("#magic-music-mode", "auto_smart");
      } else if (p === "gamer") {
        setVal("#magic-cam-mode", "auto_bottom");
        setVal("#magic-subs-enabled", "auto");
        setVal("#magic-sub-size", "114");
        setVal("#magic-hook-size", "56");
        setVal("#magic-music-mode", "auto_smart");
      } else if (p === "irl") {
        setVal("#magic-cam-mode", "gameplay_only");
        setVal("#magic-subs-enabled", "auto");
        setVal("#magic-sub-size", "96");
        setVal("#magic-hook-size", "0");
        setVal("#magic-music-mode", "none");
      } else if (p === "clean") {
        setVal("#magic-cam-mode", "auto_bottom");
        setVal("#magic-subs-enabled", "0");
        setVal("#magic-hook-size", "0");
        setVal("#magic-music-mode", "none");
      }
      if (window._syncStudioMock) window._syncStudioMock();
      toast(`Estilo aplicado: ${btn.textContent.trim()}`);
    });
  });
  $("#btn-refresh-lib").addEventListener("click", () => refreshLibrary(true));

  // Preview switch
  $$(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      state.previewMode = btn.dataset.preview;
      updatePreviewVisuals();
    });
  });

  // Transport & Scrubber
  $("#btn-play").addEventListener("click", togglePlay);
  $("#btn-back5").addEventListener("click", () => { mainVideo.currentTime = Math.max(0, mainVideo.currentTime - 5); });
  $("#btn-fwd5").addEventListener("click", () => { mainVideo.currentTime = Math.min(mainVideo.duration || 9999, mainVideo.currentTime + 5); });
  $("#seek-slider").addEventListener("input", (e) => {
    const t = Number(e.target.value);
    mainVideo.currentTime = t;
    bgVideo.currentTime = t;
  });

  // Visual NLE timeline scrubbing, trim handles, subtitle drag/resize, & track selection
  const nleLaneTimeFromClientX = (clientX) => {
    const lane = $("#nle-video-lane") || $("#nle-ruler");
    const dur = mainVideo.duration || (state.activeVideo ? state.activeVideo.duration : 100) || 100;
    if (!lane) return 0;
    const rect = lane.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
    return Number((frac * dur).toFixed(2));
  };
  let _nleDragMode = null; // "scrub" | "start" | "end" | "sub-move" | "sub-resize"
  let _nleSubDragIdx = -1;
  let _nleSubOrigStart = 0;
  let _nleSubOrigEnd = 0;
  let _nleSubDownT = 0;
  window._nleStartSubDrag = (idx, mode, clientX) => {
    const sub = state.subtitles[idx];
    if (!sub) return;
    _nleDragMode = mode;
    _nleSubDragIdx = idx;
    _nleSubOrigStart = Number(sub.start) || 0;
    _nleSubOrigEnd = Number(sub.end) || (_nleSubOrigStart + 1.5);
    _nleSubDownT = nleLaneTimeFromClientX(clientX);
  };
  $("#nle-handle-start")?.addEventListener("pointerdown", (e) => {
    e.stopPropagation();
    _nleDragMode = "start";
    setNleFocus("video");
  });
  $("#nle-handle-end")?.addEventListener("pointerdown", (e) => {
    e.stopPropagation();
    _nleDragMode = "end";
    setNleFocus("video");
  });
  $$("[data-nle-focus]").forEach((btn) => {
    btn.addEventListener("click", () => setNleFocus(btn.dataset.nleFocus));
  });
  $("#nle-title-bar")?.addEventListener("click", (e) => { e.stopPropagation(); setNleFocus("title"); });
  $("#nle-cam-bar")?.addEventListener("click", (e) => { e.stopPropagation(); setNleFocus("cam"); });
  $("#nle-music-bar")?.addEventListener("click", (e) => { e.stopPropagation(); setNleFocus("music"); });
  [$("#nle-ruler"), $("#nle-title-lane"), $("#nle-cam-lane"), $("#nle-video-lane"), $("#nle-subs-lane"), $("#nle-music-lane")].forEach((el) => {
    el?.addEventListener("pointerdown", (e) => {
      if (e.target.closest("[data-nle-sub]") || e.target.closest(".nle-handle") || e.target.closest("#nle-title-bar") || e.target.closest("#nle-cam-bar") || e.target.closest("#nle-music-bar")) return;
      _nleDragMode = "scrub";
      const t = nleLaneTimeFromClientX(e.clientX);
      mainVideo.currentTime = t;
      bgVideo.currentTime = t;
      syncNlePlayhead(t);
    });
  });
  window.addEventListener("pointermove", (e) => {
    if (!_nleDragMode) return;
    const t = nleLaneTimeFromClientX(e.clientX);
    if (_nleDragMode === "scrub") {
      mainVideo.currentTime = t;
      bgVideo.currentTime = t;
      syncNlePlayhead(t);
    } else if (_nleDragMode === "start") {
      const clamped = Math.max(0, Math.min((Number($("#clip-end").value) || 5) - 0.5, t));
      $("#clip-start").value = clamped.toFixed(1);
      mainVideo.currentTime = clamped;
      bgVideo.currentTime = clamped;
      syncNlePlayhead(clamped);
      updateRangeUI();
    } else if (_nleDragMode === "end") {
      const clamped = Math.max((Number($("#clip-start").value) || 0) + 0.5, t);
      $("#clip-end").value = clamped.toFixed(1);
      mainVideo.currentTime = clamped;
      bgVideo.currentTime = clamped;
      syncNlePlayhead(clamped);
      updateRangeUI();
    } else if (_nleDragMode === "sub-move" && _nleSubDragIdx >= 0 && state.subtitles[_nleSubDragIdx]) {
      const delta = t - _nleSubDownT;
      if (Math.abs(delta) > 0.08) {
        const span = Math.max(0.25, _nleSubOrigEnd - _nleSubOrigStart);
        const newS = Math.max(0, Number((_nleSubOrigStart + delta).toFixed(2)));
        state.subtitles[_nleSubDragIdx].start = newS;
        state.subtitles[_nleSubDragIdx].end = Number((newS + span).toFixed(2));
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
      }
    } else if (_nleDragMode === "sub-resize" && _nleSubDragIdx >= 0 && state.subtitles[_nleSubDragIdx]) {
      const delta = t - _nleSubDownT;
      if (Math.abs(delta) > 0.05) {
        state.subtitles[_nleSubDragIdx].end = Math.max(_nleSubOrigStart + 0.25, Number((_nleSubOrigEnd + delta).toFixed(2)));
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
      }
    }
  });
  window.addEventListener("pointerup", () => {
    if ((_nleDragMode === "sub-move" || _nleDragMode === "sub-resize") && _nleSubDragIdx >= 0) {
      renderNleQuickBar();
    }
    _nleDragMode = null;
    _nleSubDragIdx = -1;
  });

  $("#btn-set-in").addEventListener("click", () => {
    $("#clip-start").value = (mainVideo.currentTime || 0).toFixed(1);
    updateRangeUI();
  });
  $("#btn-set-out").addEventListener("click", () => {
    $("#clip-end").value = (mainVideo.currentTime || 5).toFixed(1);
    updateRangeUI();
  });
  $("#clip-start").addEventListener("input", updateRangeUI);
  $("#clip-end").addEventListener("input", updateRangeUI);

  $("#btn-smart-detect").addEventListener("click", async () => {
    if (!state.activeVideo) return toast("Primero selecciona un video", true);
    const btn = $("#btn-smart-detect");
    try {
      await withButtonLoading(btn, "Analizando IA", 18, async () => {
        const data = await api(`/api/videos/${encodeURIComponent(state.activeVideo.filename)}/analyze-smart`, { method: "POST" });
        const clips = data.clips || [];
        if (!clips.length) return toast("No se detectaron fragmentos", true);
        state.queue = clips.map((c, idx) => ({
          label: `[${(c.category || "clip").toUpperCase()}] ${c.title || `Clip #${idx + 1}`}`.slice(0, 34),
          start: c.start,
          end: c.end,
          hook_text: c.hook_text || "",
          subtitles: c.subtitles || [],
        }));
        renderQueue();
        const first = state.queue[0];
        $("#clip-start").value = first.start;
        $("#clip-end").value = first.end;
        if (first.hook_text) {
          state.hookText = first.hook_text;
          $("#hook-text").value = first.hook_text;
        }
        if (first.subtitles.length) {
          state.subtitles = first.subtitles.map((s) => ({ ...s }));
          renderSubtitlesList();
        }
        updateRangeUI();
        updatePreviewVisuals();
        toast(`${clips.length} clips cargados en cola`);
      }, "#editor-action-status");
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#btn-auto-detect").addEventListener("click", async () => {
    if (!state.activeVideo) return toast("Primero selecciona un video", true);
    const btn = $("#btn-auto-detect");
    try {
      await withButtonLoading(btn, "Escenas", 12, async () => {
        const data = await api(`/api/videos/${encodeURIComponent(state.activeVideo.filename)}/detect-clips`, { method: "POST" });
        const clips = data.clips || [];
        if (!clips.length) return toast("No se detectaron escenas", true);
        state.queue = clips.map((c, idx) => ({
          label: c.label || `Clip #${idx + 1}`,
          start: c.start,
          end: c.end,
        }));
        renderQueue();
        $("#clip-start").value = clips[0].start;
        $("#clip-end").value = clips[0].end;
        updateRangeUI();
        toast(`${clips.length} momentos clave detectados y añadidos a la cola`);
      }, "#editor-action-status");
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#btn-add-queue").addEventListener("click", () => {
    if (!state.activeVideo) return toast("Primero selecciona un video", true);
    state.queue.push({
      label: `Clip #${state.queue.length + 1}`,
      start: Number(state.clipStart.toFixed(1)),
      end: Number(state.clipEnd.toFixed(1)),
    });
    renderQueue();
    toast("Rango añadido a la cola");
  });

  // Search filter in Tab 3 (Publish)
  if ($("#exports-search")) {
    $("#exports-search").addEventListener("input", (e) => {
      state.exportsQuery = e.target.value;
      renderExportsGallery();
    });
  }

  // Framing & Color
  $$(".mode-card").forEach((card) => {
    card.addEventListener("click", () => {
      $$(".mode-card").forEach((c) => c.classList.toggle("active", c === card));
      state.framing = card.dataset.framing;
      updatePreviewVisuals();
    });
  });
  $("#secondary-video-select").addEventListener("change", (e) => {
    state.secondaryFilename = e.target.value;
    const vid = state.sources.find((s) => s.filename === state.secondaryFilename);
    if (vid) {
      secondaryVideo.src = vid.url;
      secondaryVideo.load();
      if (!mainVideo.paused && state.framing === "dual_split") {
        secondaryVideo.play().catch(() => {});
      }
    } else {
      secondaryVideo.removeAttribute("src");
    }
  });

  function syncCamSlidersUI() {
    $("#cam-x").value = state.camX;
    $("#cam-y").value = state.camY;
    $("#cam-w").value = state.camW;
    $("#cam-h").value = state.camH;
    $("#val-cam-x").textContent = `${Math.round(state.camX * 100)}%`;
    $("#val-cam-y").textContent = `${Math.round(state.camY * 100)}%`;
    $("#val-cam-w").textContent = `${Math.round(state.camW * 100)}%`;
    $("#val-cam-h").textContent = `${Math.round(state.camH * 100)}%`;
    $("#cam-pos").value = state.camPos;
    updatePreviewVisuals();
  }

  if ($("#btn-auto-style")) {
    $("#btn-auto-style").addEventListener("click", async () => {
      if (!state.activeVideo) return toast("Selecciona un video primero", true);
      toast("⚡ Auto-configurando cámara, color viral y mejores momentos...");
      try {
        const cam = await api(`/api/videos/${encodeURIComponent(state.activeVideo.filename)}/detect-cam`, { method: "POST" });
        if (cam.found) {
          state.camX = cam.cam_x;
          state.camY = cam.cam_y;
          state.camW = cam.cam_w;
          state.camH = cam.cam_h;
          state.camPos = "bottom";
          state.framing = "streamer_cam";
        } else {
          state.framing = "blur_center";
        }
        $$(".mode-card").forEach((c) => c.classList.toggle("active", c.dataset.framing === state.framing));
        state.brightness = 0.02;
        state.contrast = 1.15;
        state.saturation = 1.32;
        $("#brightness").value = state.brightness;
        $("#contrast").value = state.contrast;
        $("#saturation").value = state.saturation;
        $("#val-brightness").textContent = "0.02";
        $("#val-contrast").textContent = "1.15";
        $("#val-saturation").textContent = "1.32";
        syncCamSlidersUI();
        $("#btn-smart-detect")?.click();
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  $("#btn-detect-cam").addEventListener("click", async () => {
    if (!state.activeVideo) return toast("Selecciona un video primero", true);
    const btn = $("#btn-detect-cam");
    try {
      await withButtonLoading(btn, "Detectando cámara", 8, async () => {
        const res = await api(`/api/videos/${encodeURIComponent(state.activeVideo.filename)}/detect-cam`, { method: "POST" });
        state.camX = res.cam_x;
        state.camY = res.cam_y;
        state.camW = res.cam_w;
        state.camH = res.cam_h;
        syncCamSlidersUI();
        toast(res.found ? `📷 Cámara detectada (${res.corner})` : "No se detectó rostro fijo; ajusta la esquina manualmente");
      }, "#editor-action-status");
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#cam-pos").addEventListener("change", (e) => {
    state.camPos = e.target.value;
    updatePreviewVisuals();
  });
  $$("#cam-corner-presets .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.camX = Number(chip.dataset.cx);
      state.camY = Number(chip.dataset.cy);
      state.camW = Number(chip.dataset.cw);
      state.camH = Number(chip.dataset.ch);
      syncCamSlidersUI();
    });
  });
  [["#cam-x", "camX"], ["#cam-y", "camY"], ["#cam-w", "camW"], ["#cam-h", "camH"]].forEach(([sel, key]) => {
    $(sel).addEventListener("input", (e) => {
      state[key] = Number(e.target.value);
      syncCamSlidersUI();
    });
  });
  $("#pan-x").addEventListener("input", (e) => {
    state.panX = Number(e.target.value);
    $("#pan-x-val").textContent = `${Math.round(state.panX * 100)}%`;
    updatePreviewVisuals();
  });
  $$("#color-presets .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $$("#color-presets .chip").forEach((c) => c.classList.toggle("active", c === chip));
      state.brightness = Number(chip.dataset.b);
      state.contrast = Number(chip.dataset.c);
      state.saturation = Number(chip.dataset.s);
      $("#brightness").value = state.brightness;
      $("#contrast").value = state.contrast;
      $("#saturation").value = state.saturation;
      $("#val-brightness").textContent = state.brightness.toFixed(2);
      $("#val-contrast").textContent = state.contrast.toFixed(2);
      $("#val-saturation").textContent = state.saturation.toFixed(2);
      updatePreviewVisuals();
    });
  });
  $("#brightness").addEventListener("input", (e) => {
    state.brightness = Number(e.target.value);
    $("#val-brightness").textContent = state.brightness.toFixed(2);
    updatePreviewVisuals();
  });
  $("#contrast").addEventListener("input", (e) => {
    state.contrast = Number(e.target.value);
    $("#val-contrast").textContent = state.contrast.toFixed(2);
    updatePreviewVisuals();
  });
  $("#saturation").addEventListener("input", (e) => {
    state.saturation = Number(e.target.value);
    $("#val-saturation").textContent = state.saturation.toFixed(2);
    updatePreviewVisuals();
  });

  // Text & Subtitles
  $("#hook-text").addEventListener("input", (e) => {
    state.hookText = e.target.value;
    updatePreviewVisuals();
  });
  $("#hook-color").addEventListener("input", (e) => {
    state.hookColor = e.target.value;
    updatePreviewVisuals();
  });
  $("#hook-size")?.addEventListener("input", (e) => {
    state.hookSize = Math.max(0, Number(e.target.value) || 56);
    updatePreviewVisuals();
  });
  $("#hook-bg").addEventListener("change", (e) => {
    state.hookBg = e.target.checked;
    updatePreviewVisuals();
  });
  $("#watermark-text").addEventListener("input", (e) => {
    state.watermark = e.target.value;
    updatePreviewVisuals();
  });
  $("#watermark-size")?.addEventListener("input", (e) => {
    state.watermarkSize = Math.max(0, Number(e.target.value) || 32);
    updatePreviewVisuals();
  });

  $("#sub-color").addEventListener("input", (e) => { state.subColor = e.target.value; updatePreviewVisuals(); });
  $("#sub-style").addEventListener("change", (e) => { state.subStyle = e.target.value; updatePreviewVisuals(); });
  $("#sub-size").addEventListener("input", (e) => { state.subSize = Number(e.target.value) || 64; updatePreviewVisuals(); });

  $("#btn-ai-whisper-subs")?.addEventListener("click", async () => {
    if (!state.activeVideo) return toast("Selecciona un video primero", true);
    const btn = $("#btn-ai-whisper-subs");
    const lenSec = Math.max(5, (state.clipEnd || 15) - (state.clipStart || 0));
    const est = Math.max(8, Math.round(lenSec * 0.65));
    try {
      await withButtonLoading(btn, "Generando subtítulos IA", est, async () => {
        const res = await api(`/api/videos/${encodeURIComponent(state.activeVideo.filename)}/transcribe-range`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ start: state.clipStart || 0, end: state.clipEnd || 24 }),
        });
        const subs = res.subtitles || [];
        if (!subs.length) {
          toast(
            res.music_detected
              ? "🎵 Música o canción detectada en este tramo: subtítulos omitidos para no poner letras erróneas"
              : "No se detectó voz clara en este tramo",
            true
          );
          return;
        }
        state.subtitles = subs;
        renderSubtitlesList();
        updateActiveSubtitleOverlay();
        toast(`✔ ${subs.length} líneas de subtítulos IA generadas`);
      }, "#editor-action-status");
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#btn-add-sub").addEventListener("click", () => {
    const rel = Math.max(0, Number(((mainVideo.currentTime || 0) - state.clipStart).toFixed(1)));
    const end = Number((rel + 2.5).toFixed(1));
    state.subtitles.push({ start: rel, end, text: "Nuevo subtítulo GTA 6" });
    renderSubtitlesList();
    updateActiveSubtitleOverlay();
  });

  $("#btn-split-script").addEventListener("click", () => {
    const raw = $("#quick-script-input").value.trim();
    if (!raw) return;
    const words = raw.split(/\s+/);
    const chunkSize = 5;
    const chunks = [];
    for (let i = 0; i < words.length; i += chunkSize) {
      chunks.push(words.slice(i, i + chunkSize).join(" "));
    }
    const totalLen = Math.max(3, state.clipEnd - state.clipStart);
    const perChunk = totalLen / chunks.length;
    state.subtitles = chunks.map((text, idx) => ({
      start: Number((idx * perChunk).toFixed(1)),
      end: Number(((idx + 1) * perChunk).toFixed(1)),
      text,
    }));
    renderSubtitlesList();
    updateActiveSubtitleOverlay();
    toast(`${chunks.length} líneas de subtítulos creadas`);
  });

  // Audio & Speed
  $$("#speed-chips .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $$("#speed-chips .chip").forEach((c) => c.classList.toggle("active", c === chip));
      state.speed = Number(chip.dataset.speed);
      updatePreviewVisuals();
    });
  });
  $("#orig-volume").addEventListener("input", (e) => {
    state.origVolume = Number(e.target.value);
    $("#val-orig-vol").textContent = `${Math.round(state.origVolume * 100)}%`;
    updatePreviewVisuals();
  });
  $("#music-select").addEventListener("change", (e) => {
    state.musicFilename = e.target.value;
  });
  $("#music-volume").addEventListener("input", (e) => {
    state.musicVolume = Number(e.target.value);
    $("#val-music-vol").textContent = `${Math.round(state.musicVolume * 100)}%`;
  });
  $("#music-upload-input").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const res = await api("/api/music/upload", { method: "POST", body: fd });
      state.musicFilename = res.filename;
      await refreshLibrary();
      toast(`Música subida: ${res.filename}`);
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Export
  $("#btn-export-current").addEventListener("click", () => {
    if (!state.activeVideo) return toast("Selecciona un video primero", true);
    startRenderBatch([buildCurrentClipPayload()]);
  });

  $("#btn-export-queue").addEventListener("click", () => {
    if (!state.activeVideo) return toast("Selecciona un video primero", true);
    if (!state.queue.length) return toast("La cola está vacía", true);
    const baseName = $("#export-clip-name").value || "gta6_clip";
    const batch = state.queue.map((q, idx) =>
      buildCurrentClipPayload(`${baseName}_${idx + 1}`, q.start, q.end)
    );
    startRenderBatch(batch);
  });

  // Publish Tab
  $("#btn-download-all-exports")?.addEventListener("click", () => {
    const items = state.exports || [];
    if (!items.length) return;
    toast(`⬇ Descargando ${items.length} clips...`);
    items.forEach((v, idx) => {
      setTimeout(() => {
        const a = document.createElement("a");
        a.href = `${v.url}?download=1`;
        a.download = v.filename || `short_${idx + 1}.mp4`;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }, idx * 450);
    });
  });

  $("#btn-open-folder").addEventListener("click", async () => {
    const res = await api("/api/open-exports-folder", { method: "POST" });
    if (!res.path) {
      toast("💾 En la web pública usa '⬇ Descargar Video (.mp4)' en cada clip para guardarlo en tu equipo.");
    }
  });

  $("#btn-gen-captions").addEventListener("click", async () => {
    try {
      const data = await api("/api/captions/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          platform: $("#cap-platform").value,
          category: $("#cap-category").value,
          topic: $("#cap-topic").value || "GTA 6",
          hook_text: state.hookText,
        }),
      });
      const out = $("#captions-output");
      out.classList.remove("hidden");
      const blocks = [
        { title: "Título Sugerido", text: data.titles[0] },
        { title: "Título Alternativo", text: data.titles[1] },
        { title: "Descripción Lista + Hashtags", text: data.descriptions[0] },
        { title: "Solo Hashtags", text: data.hashtags },
      ];
      out.innerHTML = blocks
        .map(
          (b, i) => `
          <div class="caption-box">
            <div class="caption-box-head">
              <span>${b.title}</span>
              <button class="btn btn-xs btn-secondary" data-copy-idx="${i}">Copiar</button>
            </div>
            <div>${b.text}</div>
          </div>`
        )
        .join("");

      out.querySelectorAll("[data-copy-idx]").forEach((btn) => {
        btn.addEventListener("click", () => {
          navigator.clipboard.writeText(blocks[Number(btn.dataset.copyIdx)].text);
          toast("Copiado al portapapeles");
        });
      });
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Clip Preview Modal & Editor Back
  $("#btn-editor-back")?.addEventListener("click", () => switchTab("publish"));
  $("#btn-editor-save-top")?.addEventListener("click", () => $("#btn-export-current")?.click());
  $("#btn-close-clip-modal")?.addEventListener("click", closeClipPreviewModal);
  $("#clip-preview-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#clip-preview-modal")) closeClipPreviewModal();
  });
  $("#btn-modal-copy-title")?.addEventListener("click", async () => {
    const ok = await copyText($("#clip-modal-edit-title")?.value || "");
    toast(ok ? "✔ Título copiado" : "Usa Ctrl+C", !ok);
  });
  $("#btn-modal-copy-desc")?.addEventListener("click", async () => {
    const ok = await copyText($("#clip-modal-edit-desc")?.value || "");
    toast(ok ? "✔ Descripción copiada" : "Usa Ctrl+C", !ok);
  });
  $("#btn-modal-edit-clip")?.addEventListener("click", () => {
    const idx = Number($("#clip-preview-modal")?.dataset.clipIdx);
    const v = state.exports[idx];
    closeClipPreviewModal();
    if (!v) return;
    openExportInEditor(v);
  });

  // Global site volume & mute
  applySiteVolume();
  document.addEventListener(
    "play",
    (e) => {
      const t = e.target;
      if (t && t.tagName === "VIDEO" && t.id !== "bg-blur-video" && t.id !== "secondary-video") {
        t.volume = state.siteVolume;
        t.muted = Boolean(state.siteMuted) || state.siteVolume === 0;
      }
    },
    true
  );
  $("#site-volume-slider")?.addEventListener("input", (e) => {
    const val = Number(e.target.value) / 100;
    state.siteVolume = val;
    state.siteMuted = val === 0;
    localStorage.setItem("viceclips_vol", String(val));
    localStorage.setItem("viceclips_muted", state.siteMuted ? "1" : "0");
    applySiteVolume();
  });
  $("#btn-site-mute")?.addEventListener("click", () => {
    state.siteMuted = !state.siteMuted;
    if (!state.siteMuted && state.siteVolume === 0) {
      state.siteVolume = 0.30;
      localStorage.setItem("viceclips_vol", "0.3");
    }
    localStorage.setItem("viceclips_muted", state.siteMuted ? "1" : "0");
    applySiteVolume();
  });

  // Cookies +18 & Optional Autopilot Tab
  $("#btn-auto-save")?.addEventListener("click", saveAutopilotConfig);
  $("#btn-auto-run-now")?.addEventListener("click", async () => {
    await saveAutopilotConfig(true);
    const res = await api("/api/autopilot/run", { method: "POST" });
    toast(res.message);
    loadAutopilotStatus();
  });
  $("#yt-secrets-input")?.addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      await api("/api/autopilot/youtube/client-secrets", { method: "POST", body: fd });
      toast("client_secrets.json guardado. Ahora pulsa Conectar YouTube.");
      loadAutopilotStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#btn-yt-authorize")?.addEventListener("click", async () => {
    toast("Abriendo ventana de Google para autorizar YouTube...");
    try {
      await api("/api/autopilot/youtube/authorize", { method: "POST" });
      toast("¡Cuenta de YouTube conectada!");
      loadAutopilotStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#btn-yt-save-manual")?.addEventListener("click", async () => {
    const client_id = $("#yt-client-id")?.value.trim() || "";
    const client_secret = $("#yt-client-secret")?.value.trim() || "";
    if (!client_id || !client_secret) return toast("Ingresa Client ID y Client Secret", true);
    try {
      await api("/api/autopilot/youtube/manual-client", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_id, client_secret }),
      });
      toast("Credenciales guardadas. Ahora pulsa Conectar YouTube.");
      loadAutopilotStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#yt-cookies-input")?.addEventListener("change", async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const res = await api("/api/autopilot/youtube/cookies", { method: "POST", body: fd });
      $("#cookies-error-modal")?.classList.add("hidden");
      const jobBox = $("#magic-job-status");
      if (res && res.warning) {
        if (jobBox) {
          jobBox.className = "magic-job-status is-error";
          jobBox.innerHTML = `⚠️ <strong>Cookies guardadas con aviso:</strong> ${esc(res.warning)}`;
        }
        toast(`⚠️ ${res.warning}`, true);
      } else {
        if (jobBox && jobBox.classList.contains("is-error")) {
          jobBox.className = "magic-job-status is-done";
          jobBox.innerHTML = "✅ <strong>¡Cookies cargadas!</strong> Ya puedes pulsar <strong>✨ Crear Shorts</strong> arriba otra vez.";
        }
        toast("✔ cookies.txt completo guardado solo en tu sesión privada");
      }
      loadAutopilotStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });
  $("#btn-close-cookies-modal")?.addEventListener("click", () => {
    $("#cookies-error-modal")?.classList.add("hidden");
  });
  $("#cookies-error-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#cookies-error-modal")) $("#cookies-error-modal")?.classList.add("hidden");
  });
  $("#btn-modal-go-cookies")?.addEventListener("click", jumpToCookiesTutorial);
  $("#magic-cookies-pill")?.addEventListener("click", jumpToCookiesTutorial);
  $("#btn-modal-upload-mp4")?.addEventListener("click", () => {
    $("#cookies-error-modal")?.classList.add("hidden");
  });
  $("#btn-delete-cookies")?.addEventListener("click", async () => {
    try {
      await api("/api/autopilot/youtube/cookies", { method: "DELETE" });
      if ($("#yt-cookies-input")) $("#yt-cookies-input").value = "";
      toast("✔ Tu cookies.txt ha sido eliminado de tu sesión");
      loadAutopilotStatus();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#btn-save-face-from-video")?.addEventListener("click", async () => {
    if (!state.activeVideo) return toast("Selecciona un video primero", true);
    const name = prompt("Nombre del streamer en cámara (ej. Vegetta777):");
    if (!name || !name.trim()) return;
    try {
      await api("/api/faces/capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: state.activeVideo.filename,
          streamer_name: name.trim(),
          timestamp_sec: mainVideo.currentTime || 15,
        }),
      });
      toast(`Cara de ${name.trim()} guardada para reconocimiento`);
      refreshFacesBank();
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#face-upload-input")?.addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const name = ($("#face-streamer-name")?.value.trim()) || f.name.replace(/\.[^.]+$/, "");
    const fd = new FormData();
    fd.append("name", name);
    fd.append("file", f);
    try {
      await api("/api/faces/upload", { method: "POST", body: fd });
      if ($("#face-streamer-name")) $("#face-streamer-name").value = "";
      toast(`Rostro de ${name} guardado`);
      refreshFacesBank();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Keyboard shortcuts in editor
  document.addEventListener("keydown", (e) => {
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (!$("#tab-editor").classList.contains("active")) return;

    if (e.code === "Space") {
      e.preventDefault();
      togglePlay();
    } else if (e.key.toLowerCase() === "i") {
      $("#btn-set-in").click();
    } else if (e.key.toLowerCase() === "o") {
      $("#btn-set-out").click();
    } else if (e.code === "ArrowLeft") {
      mainVideo.currentTime = Math.max(0, mainVideo.currentTime - 1);
    } else if (e.code === "ArrowRight") {
      mainVideo.currentTime = Math.min(mainVideo.duration || 9999, mainVideo.currentTime + 1);
    }
  });
}

let autopilotTimer = null;
async function loadAutopilotStatus(populateInputs = true) {
  try {
    const st = await api("/api/autopilot/status");
    renderQuotaAndServerHealth(st.quota, st.server_health);
    const yt = st.youtube || {};
    const hasCookies = Boolean(yt.has_cookies);
    const hasAuth = Boolean(yt.cookies_has_auth);
    state.hasCookies = hasCookies;
    state.cookiesHasAuth = hasAuth;
    state.cookiesWarning = String(yt.cookies_warning || "");
    if ($("#yt-cookies-status")) {
      $("#yt-cookies-status").textContent = !hasCookies
        ? "Sin cookies (+18)"
        : hasAuth
          ? "✅ Cookies (+18) subidas y activas"
          : "⚠️ Cookies incompletas (falta LOGIN_INFO)";
      $("#yt-cookies-status").classList.toggle("is-ok", hasCookies && hasAuth);
    }
    if ($("#magic-cookies-pill")) {
      $("#magic-cookies-pill").textContent = !hasCookies
        ? "🍪 Sin cookies (+18)"
        : hasAuth
          ? "✅🍪 Cookies listas"
          : "⚠️🍪 Cookies incompletas";
      $("#magic-cookies-pill").classList.toggle("is-ok", hasCookies && hasAuth);
    }
    const badge = $("#auto-state-badge");
    if (!badge) return;
    const activeCount = (st.active_tasks || []).length;
    badge.textContent = st.running
      ? `En paralelo (${activeCount} activos): ${st.current_step}`
      : "Listo / Inactivo";
    $("#auto-processed-count").textContent = `${st.processed_count || 0} videos • ${st.total_clips_generated || 0} clips`;
    const activeBanner = activeCount
      ? `--- TAREAS ACTIVAS (${activeCount}) ---\n${st.active_tasks.join("\n")}\n\n`
      : "";
    $("#auto-logs").textContent = activeBanner + ((st.logs && st.logs.length) ? st.logs.join("\n") : "Sin actividad reciente.");

    if (yt.is_authorized) {
      $("#yt-auth-status").innerHTML = `<span style="color:var(--cyan)">✔ YouTube conectado y listo para subir Shorts</span>`;
    } else if (yt.has_client_secrets) {
      $("#yt-auth-status").innerHTML = `<span style="color:var(--gold)">⚠ Falta pulsar "Conectar YouTube" para autorizar</span>`;
    } else {
      $("#yt-auth-status").textContent = "Sube tu client_secrets.json o pega Client ID / Secret abajo.";
    }

    if (populateInputs && st.config) {
      const c = st.config;
      $("#auto-streams").value = (c.streams || []).join("\n");
      $("#auto-queries").value = (c.queries || []).join("\n");
      $("#auto-max-videos").value = c.max_videos_per_run ?? 4;
      $("#auto-clips-per-vid").value = c.clips_per_video ?? 4;
      $("#auto-parallel-workers").value = c.parallel_workers ?? 3;
      $("#auto-stream-sec").value = c.stream_capture_sec ?? 60;
      $("#auto-clip-len").value = c.clip_duration_sec ?? 24;
      $("#auto-framing").value = c.framing || "blur_center";
      $("#auto-detect-cam").checked = c.auto_detect_cam !== false;
      $("#auto-cam-pos").value = c.cam_pos || "top";
      $("#auto-skip-age-18").checked = c.skip_age_restricted !== false;
      $("#auto-watermark").value = c.watermark || "";
      if ($("#auto-custom-hook")) $("#auto-custom-hook").value = c.custom_hook || "";
      $("#auto-secondary-video").value = c.secondary_filename || "";
      $("#auto-gemini-key").value = c.gemini_api_key || "";
      $("#auto-upload-yt").checked = Boolean(c.auto_upload_youtube);
      $("#auto-yt-privacy").value = c.youtube_privacy || "private";
      $("#auto-webhook-url").value = c.webhook_url || "";
      $("#auto-schedule-enabled").checked = Boolean(c.schedule_enabled);
      $("#auto-interval-minutes").value = String(c.schedule_interval_minutes || 60);
    }

    if (st.running && !autopilotTimer) {
      autopilotTimer = setInterval(async () => {
        await loadAutopilotStatus(false);
        const cur = await api("/api/autopilot/status");
        if (!cur.running) {
          clearInterval(autopilotTimer);
          autopilotTimer = null;
          refreshLibrary();
        }
      }, 2500);
    }
  } catch (err) {
    // ignore transient poll errors
  }
}

async function saveAutopilotConfig(silent = false) {
  const queries = $("#auto-queries").value
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);
  const streams = $("#auto-streams").value
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);
  const payload = {
    queries,
    streams,
    max_videos_per_run: Number($("#auto-max-videos").value) || 4,
    clips_per_video: Number($("#auto-clips-per-vid").value) || 4,
    parallel_workers: Number($("#auto-parallel-workers").value) || 3,
    stream_capture_sec: Number($("#auto-stream-sec").value) || 60,
    clip_duration_sec: Number($("#auto-clip-len").value) || 24,
    framing: $("#auto-framing").value,
    auto_detect_cam: $("#auto-detect-cam").checked,
    cam_pos: $("#auto-cam-pos").value,
    skip_age_restricted: $("#auto-skip-age-18").checked,
    secondary_filename: $("#auto-secondary-video").value || "",
    watermark: $("#auto-watermark").value.trim(),
    custom_hook: $("#auto-custom-hook") ? $("#auto-custom-hook").value.trim() : "",
    gemini_api_key: $("#auto-gemini-key").value.trim(),
    auto_upload_youtube: $("#auto-upload-yt").checked,
    youtube_privacy: $("#auto-yt-privacy").value,
    webhook_url: $("#auto-webhook-url").value.trim(),
    schedule_enabled: $("#auto-schedule-enabled").checked,
    schedule_interval_minutes: Number($("#auto-interval-minutes").value) || 60,
  };
  await api("/api/autopilot/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!silent) toast("Configuración Multi-Stream / Multi-Video guardada");
}

async function refreshFacesBank() {
  const box = $("#faces-bank-list");
  if (!box) return;
  try {
    const data = await api("/api/faces");
    const faces = data.faces || [];
    if (!faces.length) {
      box.innerHTML = `<span class="muted small">Sin caras guardadas todavía.</span>`;
      return;
    }
    box.innerHTML = faces
      .map(
        (f) => `
        <div class="queue-pill" style="padding:3px 8px;">
          <img src="${safeUrl(f.url)}" style="width:22px;height:22px;border-radius:50%;object-fit:cover;" />
          <span>${esc(f.name)}</span>
          <button data-del-face="${esc(f.filename)}" title="Eliminar">✕</button>
        </div>`
      )
      .join("");
    box.querySelectorAll("[data-del-face]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/faces/${encodeURIComponent(btn.dataset.delFace)}`, { method: "DELETE" });
        refreshFacesBank();
      });
    });
  } catch (err) {
    // ignore
  }
}

function initNleStudioBindings() {
  const wireSafeZones = (barSel, overlaySel) => {
    const bar = $(barSel);
    const ov = $(overlaySel);
    if (!bar || !ov) return;
    bar.querySelectorAll("[data-sz]").forEach((btn) => {
      btn.addEventListener("click", () => {
        bar.querySelectorAll("[data-sz]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const mode = btn.dataset.sz || "off";
        if (mode === "off") {
          ov.classList.add("hidden");
        } else {
          ov.dataset.szLabel = `ZONA SEGURA • ${mode.toUpperCase()}`;
          ov.classList.remove("hidden");
        }
      });
    });
  };
  wireSafeZones("#studio-sz-bar", "#studio-safe-zone-overlay");
  wireSafeZones("#editor-sz-bar", "#editor-safe-zone-overlay");

  state.camDetectCache = state.camDetectCache || {};
  state.currentDetectedCam = null;
  let _camCanvasRaf = null;

  const drawStudioCamCanvasLoop = () => {
    const canvas = $("#studio-cam-canvas");
    const vid = $("#studio-phone-video");
    const cam = state.currentDetectedCam;
    const camMode = $("#magic-cam-mode")?.value || "auto_bottom";
    const wantsCam = camMode === "auto_bottom" && cam && cam.found && !cam.fullscreen_cam;
    if (!canvas || !vid || vid.classList.contains("hidden") || !wantsCam) {
      _camCanvasRaf = null;
      return;
    }
    if (vid.readyState >= 2 && vid.videoWidth > 0 && vid.videoHeight > 0) {
      const ctx = canvas.getContext("2d");
      if (ctx) {
        const sx = Math.max(0, (Number(cam.cam_x) || 0) * vid.videoWidth);
        const sy = Math.max(0, (Number(cam.cam_y) || 0) * vid.videoHeight);
        const sw = Math.max(20, (Number(cam.cam_w) || 0.25) * vid.videoWidth);
        const sh = Math.max(20, (Number(cam.cam_h) || 0.30) * vid.videoHeight);
        ctx.drawImage(vid, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
      }
    }
    _camCanvasRaf = requestAnimationFrame(drawStudioCamCanvasLoop);
  };

  const syncStudioMock = () => {
    const wm = $("#studio-mock-wm");
    const sub = $("#studio-mock-sub");
    const hook = $("#studio-mock-hook");
    const camBox = $("#studio-mock-cam");
    const camCanvas = $("#studio-cam-canvas");
    const camText = $("#studio-mock-cam-text");
    const camLbl = $("#studio-mock-cam-label");
    const camStatusEl = $("#studio-cam-status");
    const camToggleBtn = $("#btn-studio-cam-toggle");
    const phoneVid = $("#studio-phone-video");
    const metaEl = $("#studio-mock-meta");
    if (wm) {
      const wmTxt = ($("#magic-watermark")?.value || "").trim();
      wm.classList.toggle("hidden", !wmTxt);
      wm.textContent = wmTxt;
      const wmSz = Number($("#magic-watermark-size")?.value || 32);
      wm.style.fontSize = `${Math.max(9, Math.round(wmSz * 0.34))}px`;
    }
    if (sub) {
      const mode = $("#magic-subs-enabled")?.value || "auto";
      const enabled = mode !== "0";
      const subSz = Number($("#magic-sub-size")?.value || 96);
      sub.classList.toggle("hidden", !enabled);
      sub.style.opacity = "1";
      sub.style.fontSize = `${Math.max(13, Math.round(subSz * 0.19))}px`;
      sub.innerHTML = mode === "always"
        ? "SUBTÍTULOS SIEMPRE<br/>PALABRA A PALABRA"
        : "SUBTÍTULOS GRANDES<br/>PALABRA A PALABRA";
    }
    if (hook) {
      const hSize = Number($("#magic-hook-size")?.value ?? 56);
      hook.classList.toggle("hidden", hSize <= 0);
      if (hSize > 0) {
        const tStyle = $("#magic-title-style")?.value || "viral";
        const isGta = ($("#magic-is-gta6")?.value || "0") === "1";
        const hookSamples = {
          viral: isGta ? "¡LOCURA EN GTA 6!" : "¡MIRA ESTO EN DIRECTO!",
          historia: "ANÉCDOTA QUE NO CREERÁS",
          gracioso: "POV: MOMENTO RANDOM 😂",
          epico: "JUGADA HISTÓRICA EN VIVO",
          pregunta: "¿TÚ QUÉ HARÍAS AQUÍ?",
          informativo: "RESUMEN DEL DIRECTO",
        };
        hook.textContent = hookSamples[tStyle] || "¡MIRA ESTO EN DIRECTO!";
        hook.style.opacity = "1";
        hook.style.fontSize = `${Math.max(11, Math.round(hSize * 0.24))}px`;
      }
    }

    const camMode = $("#magic-cam-mode")?.value || "auto_bottom";
    const wantCam = camMode === "auto_bottom";
    const det = state.currentDetectedCam;
    const hasCornerCam = Boolean(det && det.found && !det.fullscreen_cam);
    const hasVid = Boolean(phoneVid && !phoneVid.classList.contains("hidden"));

    if (camStatusEl && !state.camDetecting) {
      if (!det) {
        camStatusEl.textContent = "📷 Cámara: Automática";
      } else if (hasCornerCam) {
        camStatusEl.textContent = "✅ Cámara de streamer detectada";
      } else if (det.fullscreen_cam) {
        camStatusEl.textContent = "👤 Cámara completa detectada";
      } else {
        camStatusEl.textContent = "🎮 Sin webcam de esquina";
      }
    }

    if (camToggleBtn) {
      if (det && !hasCornerCam) {
        camToggleBtn.classList.add("hidden");
      } else {
        camToggleBtn.classList.remove("hidden");
        camToggleBtn.classList.toggle("is-on", wantCam);
        camToggleBtn.classList.toggle("is-off", !wantCam);
        camToggleBtn.textContent = wantCam ? "✓ Poner cámara abajo" : "✕ Sin cámara abajo";
      }
    }

    if (camBox && camLbl) {
      const showMockCam = wantCam && (!det || hasCornerCam);
      camBox.classList.toggle("hidden", !showMockCam);
      const showLiveCrop = showMockCam && hasVid && hasCornerCam;
      camBox.classList.toggle("has-live-cam", showLiveCrop);
      if (camCanvas) camCanvas.classList.toggle("hidden", !showLiveCrop);
      if (camText) camText.classList.toggle("hidden", showLiveCrop);
      if (phoneVid) phoneVid.classList.toggle("has-bottom-cam", showLiveCrop);

      if (showLiveCrop && !_camCanvasRaf) {
        _camCanvasRaf = requestAnimationFrame(drawStudioCamCanvasLoop);
      } else if (!showLiveCrop && _camCanvasRaf) {
        cancelAnimationFrame(_camCanvasRaf);
        _camCanvasRaf = null;
      }

      camLbl.textContent = wantCam
        ? "Si hay webcam la pone abajo; si ya trae subs encaja entero sin taparlos"
        : "Solo centro grande sin cámara con fondo difuminado y seguimiento";
    }

    if (metaEl) {
      const durSec = Number($("#magic-clip-dur")?.value || 24);
      const nClips = Number($("#magic-num-clips")?.value || 2);
      const mMode = $("#magic-music-mode")?.value || "auto_smart";
      const mVolPct = Math.round(Number($("#magic-music-volume")?.value || 0.14) * 100);
      const camSummary = wantCam ? (det && !hasCornerCam ? "Sin esquina cam" : "Con cámara") : "Sin cámara";
      const musicTxt =
        mMode === "none"
          ? "🔇 Sin música"
          : mMode === "manual"
            ? `🎵 Música manual ${mVolPct}%`
            : mMode === "auto_always"
              ? `🎵 Música siempre ${mVolPct}%`
              : `🎵 Música Auto ${mVolPct}%`;
      metaEl.textContent = `⏱ ${durSec}s • ${camSummary} • ${musicTxt} • ${nClips} Short${nClips === 1 ? "" : "s"}`;
    }
  };

  window._detectStudioWebcam = async (filename) => {
    const camStatusEl = $("#studio-cam-status");
    if (!filename) {
      state.camDetecting = false;
      state.currentDetectedCam = null;
      syncStudioMock();
      return;
    }
    if (state.camDetectCache[filename]) {
      state.camDetecting = false;
      state.currentDetectedCam = state.camDetectCache[filename];
      syncStudioMock();
      return;
    }
    state.camDetecting = true;
    state.currentDetectedCam = null;
    if (camStatusEl) camStatusEl.textContent = "⏳ Detectando cámara en el video...";
    try {
      const cam = await api(`/api/videos/${encodeURIComponent(filename)}/detect-cam`, { method: "POST" });
      state.camDetectCache[filename] = cam;
      state.camDetecting = false;
      state.currentDetectedCam = cam;
      syncStudioMock();
    } catch (_) {
      state.camDetecting = false;
      syncStudioMock();
    }
  };

  $("#btn-studio-cam-toggle")?.addEventListener("click", () => {
    const sel = $("#magic-cam-mode");
    if (!sel || sel.disabled) return;
    sel.value = sel.value === "auto_bottom" ? "gameplay_only" : "auto_bottom";
    syncStudioMock();
  });
  window._syncStudioMock = syncStudioMock;
  [
    "#magic-watermark",
    "#magic-watermark-size",
    "#magic-is-gta6",
    "#magic-title-style",
    "#magic-music-mode",
    "#magic-music-volume",
    "#magic-clip-dur",
    "#magic-num-clips",
    "#magic-subs-enabled",
    "#magic-sub-size",
    "#magic-hook-size",
    "#magic-cam-mode",
  ].forEach((sel) => {
    $(sel)?.addEventListener("input", syncStudioMock);
    $(sel)?.addEventListener("change", syncStudioMock);
  });
  $("#magic-preset-chips")?.addEventListener("click", () => setTimeout(syncStudioMock, 30));
  $("#btn-magic-cancel-lock")?.addEventListener("click", openCancelEditModal);
  $("#btn-dock-cancel-job")?.addEventListener("click", openCancelEditModal);
  $("#btn-close-cancel-modal")?.addEventListener("click", closeCancelEditModal);
  $("#btn-cancel-keep-editing")?.addEventListener("click", closeCancelEditModal);
  $("#btn-confirm-cancel-edit")?.addEventListener("click", confirmCancelActiveEdit);
  $("#cancel-edit-modal")?.addEventListener("click", (e) => {
    if (e.target === $("#cancel-edit-modal")) closeCancelEditModal();
  });
  syncStudioMock();
}

// Init
bindEvents();
initNleStudioBindings();
renderSubtitlesList();
refreshLibrary();
loadHomeShowcaseExamples();
setTimeout(() => {
  loadFeaturedIntoKickTwitch();
  refreshFacesBank();
  loadAutopilotStatus(true);
}, 700);
checkMaintenanceHeartbeat();
setInterval(checkMaintenanceHeartbeat, 15000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) checkMaintenanceHeartbeat();
});
