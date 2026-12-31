import { api } from "./api.js";
import { el, formatDuration, renderInspector, renderRenameInline } from "./inspector.js";

const state = {
  items: [],
  total: 0,
  offset: 0,
  limit: 120,
  filters: {
    q: "",
    kind: "",
    model: "",
    root: "",
    rel_dir: "",
    min_rating: 0,
    pinned_only: false,
    sort: "newest",
  },
  activeId: null,
  activeItem: null,
  pendingAutoplay: false,
  selectedIds: new Set(),
  lastClickedIndex: -1,
  selectedReuseGroups: new Set(["prompt"]),
  compareAnchorId: null,
  facets: { kinds: {}, models: [], dirs: [] },
  scanTimer: null,
};

const gridEl = document.getElementById("media-grid");
const inspEl = document.getElementById("inspector");
const countEl = document.getElementById("result-count");
const loadMoreBtn = document.getElementById("load-more-btn");
const scanPill = document.getElementById("scan-pill");
const searchInput = document.getElementById("search-input");
const modelFilter = document.getElementById("model-filter");
const dirFilter = document.getElementById("dir-filter");
const ratingFilter = document.getElementById("rating-filter");
const sortSelect = document.getElementById("sort-select");
const pinnedToggle = document.getElementById("pinned-toggle");
const thumbSlider = document.getElementById("thumb-size");
const bulkBar = document.getElementById("bulk-bar");
const bulkCount = document.getElementById("bulk-count");
const bulkCompareBtn = document.getElementById("bulk-compare-btn");
const modalRoot = document.getElementById("modal-root");
const toastsEl = document.getElementById("toasts");
const resizerEl = document.getElementById("resizer");

const DEFAULT_INSPECTOR_W = 500;
const INSPECTOR_STORAGE_KEY = "vault_inspector_w";
const HOVER_DWELL_MS = 120;
const HOVER_PLAYBACK_RATE = 1.5;

let activeHover = null; // { timer, card, video, progressBar, raf }

function stopHoverPreview() {
  if (!activeHover) return;
  if (activeHover.timer) clearTimeout(activeHover.timer);
  if (activeHover.raf) cancelAnimationFrame(activeHover.raf);
  if (activeHover.video) {
    try {
      activeHover.video.pause();
      activeHover.video.removeAttribute("src");
      activeHover.video.load();
    } catch {
      // ignore teardown errors
    }
    activeHover.video.remove();
  }
  if (activeHover.progressWrap) activeHover.progressWrap.remove();
  activeHover = null;
}

function startHoverPreview(card, mediaBox, item) {
  stopHoverPreview();
  const hoverState = { timer: null, card, video: null, progressWrap: null, raf: null };
  activeHover = hoverState;
  hoverState.timer = setTimeout(() => {
    if (activeHover !== hoverState) return;
    const video = document.createElement("video");
    video.className = "card-hover-video";
    video.muted = true;
    video.loop = true;
    video.playsInline = true;
    video.preload = "auto";
    video.src = api.mediaUrl(item.id, item.mtime);

    const progressWrap = document.createElement("div");
    progressWrap.className = "card-hover-progress";
    const progressFill = document.createElement("span");
    progressWrap.appendChild(progressFill);

    hoverState.video = video;
    hoverState.progressWrap = progressWrap;
    mediaBox.appendChild(video);
    mediaBox.appendChild(progressWrap);

    const tick = () => {
      if (activeHover !== hoverState) return;
      if (video.duration && Number.isFinite(video.duration)) {
        progressFill.style.width = `${Math.min(100, (video.currentTime / video.duration) * 100)}%`;
      }
      hoverState.raf = requestAnimationFrame(tick);
    };

    video.addEventListener("loadeddata", () => {
      if (activeHover !== hoverState) return;
      video.playbackRate = HOVER_PLAYBACK_RATE;
      video.classList.add("ready");
      video.play().catch(() => {});
      hoverState.raf = requestAnimationFrame(tick);
    }, { once: true });
  }, HOVER_DWELL_MS);
}

function applyInspectorWidth(widthPx) {
  const maxW = Math.max(360, Math.floor(window.innerWidth * 0.72));
  const clamped = Math.max(320, Math.min(maxW, Math.round(widthPx)));
  document.documentElement.style.setProperty("--inspector-w", `${clamped}px`);
  return clamped;
}

function initResizer() {
  try {
    const saved = Number(localStorage.getItem(INSPECTOR_STORAGE_KEY));
    if (Number.isFinite(saved) && saved >= 320) applyInspectorWidth(saved);
  } catch {
    // ignore storage errors
  }
  if (!resizerEl) return;
  let dragging = false;
  resizerEl.addEventListener("pointerdown", (e) => {
    dragging = true;
    resizerEl.classList.add("dragging");
    document.body.classList.add("resizing");
    resizerEl.setPointerCapture(e.pointerId);
  });
  resizerEl.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const width = window.innerWidth - e.clientX;
    const applied = applyInspectorWidth(width);
    try {
      localStorage.setItem(INSPECTOR_STORAGE_KEY, String(applied));
    } catch {
      // ignore storage errors
    }
  });
  const endDrag = () => {
    if (!dragging) return;
    dragging = false;
    resizerEl.classList.remove("dragging");
    document.body.classList.remove("resizing");
  };
  resizerEl.addEventListener("pointerup", endDrag);
  resizerEl.addEventListener("pointercancel", endDrag);
  resizerEl.addEventListener("dblclick", () => {
    applyInspectorWidth(DEFAULT_INSPECTOR_W);
    try {
      localStorage.setItem(INSPECTOR_STORAGE_KEY, String(DEFAULT_INSPECTOR_W));
    } catch {
      // ignore storage errors
    }
  });
}

function toast(message, kind = "") {
  const node = el("div", { class: `toast ${kind}`, text: message });
  toastsEl.appendChild(node);
  setTimeout(() => node.remove(), kind === "error" ? 4200 : 2400);
}

async function copyText(text, label = "Copied") {
  try {
    await navigator.clipboard.writeText(text || "");
    toast(label, "ok");
  } catch {
    const ta = el("textarea", { value: text || "" });
    ta.value = text || "";
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(label, "ok");
  }
}

function attachFullscreenButton() {
  try {
    const toolbar = document.querySelector(".toolbar-actions");
    if (toolbar && window.parent && window.parent.WanGPAddonNavigation?.headerButton && window.frameElement) {
      window.parent.WanGPAddonNavigation.headerButton(window.frameElement, toolbar, "btn-subtle");
    }
  } catch {
    // ignore cross-origin or standalone context
  }
}

function updateScanPill(scan) {
  if (!scan) return;
  if (scan.scanning) {
    scanPill.classList.remove("hidden");
    scanPill.textContent = scan.total > 0 ? `Indexing ${scan.indexed}/${scan.total}` : "Scanning…";
    if (!state.scanTimer) {
      state.scanTimer = setInterval(pollScan, 900);
    }
  } else {
    scanPill.classList.add("hidden");
    if (state.scanTimer) {
      clearInterval(state.scanTimer);
      state.scanTimer = null;
      if ((scan.added || 0) + (scan.updated || 0) + (scan.removed || 0) > 0) {
        loadItems(true);
      }
    }
  }
}

async function pollScan() {
  try {
    const scan = await api.scanStatus();
    updateScanPill(scan);
  } catch {
    if (state.scanTimer) {
      clearInterval(state.scanTimer);
      state.scanTimer = null;
    }
  }
}

function updateFacets(facets) {
  state.facets = facets || { kinds: {}, models: [], dirs: [] };

  const curModel = state.filters.model;
  modelFilter.textContent = "";
  modelFilter.appendChild(el("option", { value: "", text: "All models" }));
  for (const m of state.facets.models || []) {
    modelFilter.appendChild(el("option", { value: m.value, text: `${m.label} (${m.count})` }));
  }
  modelFilter.value = curModel;

  const curDirVal = state.filters.root || state.filters.rel_dir ? `${state.filters.root}||${state.filters.rel_dir}` : "";
  dirFilter.textContent = "";
  dirFilter.appendChild(el("option", { value: "", text: "All folders" }));
  for (const d of state.facets.dirs || []) {
    const rootName = d.root_path.split(/[\\/]/).filter(Boolean).pop() || d.root_path;
    const label = d.rel_dir ? `${rootName}/${d.rel_dir} (${d.count})` : `${rootName} (${d.count})`;
    const val = `${d.root_path}||${d.rel_dir || "__ROOT__"}`;
    dirFilter.appendChild(el("option", { value: val, text: label }));
  }
  dirFilter.value = curDirVal;
}

function updateBulkBar() {
  const n = state.selectedIds.size;
  bulkBar.classList.toggle("hidden", n < 1);
  gridEl.classList.toggle("selecting", n > 0);
  bulkCount.textContent = `${n} selected`;
  bulkCompareBtn.classList.toggle("hidden", n !== 2);
}

function syncCardSelectionClasses() {
  const cards = gridEl.querySelectorAll(".card");
  for (const card of cards) {
    const id = Number(card.dataset.id);
    const isActive = id === state.activeId;
    const isSelected = state.selectedIds.has(id);
    card.classList.toggle("active", isActive);
    card.classList.toggle("selected", isSelected);
    const check = card.querySelector(".card-check");
    if (check) {
      check.setAttribute("aria-pressed", isSelected ? "true" : "false");
      check.setAttribute("aria-label", isSelected ? "Deselect item" : "Select item");
      check.title = isSelected ? "Deselect item" : "Select item for bulk actions";
    }
  }
  updateBulkBar();
}

function stepItem(delta) {
  if (!state.items.length) return;
  const cur = state.items.findIndex((x) => x.id === state.activeId);
  const nextIdx = cur < 0 ? 0 : Math.max(0, Math.min(state.items.length - 1, cur + delta));
  if (nextIdx === cur) return;
  const next = state.items[nextIdx];
  state.lastClickedIndex = nextIdx;
  selectItem(next.id);
  syncCardSelectionClasses();
  const card = gridEl.querySelector(`[data-id="${next.id}"]`);
  if (card) card.scrollIntoView({ block: "nearest" });
}

function renderGrid() {
  stopHoverPreview();
  gridEl.textContent = "";
  const frag = document.createDocumentFragment();
  state.items.forEach((item, index) => {
    const isActive = item.id === state.activeId;
    const isSelected = state.selectedIds.has(item.id);
    const mediaBox = el("div", { class: "card-media" });

    if (item.kind === "audio") {
      mediaBox.appendChild(
        el("div", { class: "audio-tile" }, [
          el("div", { class: "audio-tile-icon", text: "♫" }),
          el("div", { class: "audio-tile-label", text: item.ext.replace(".", "") }),
        ]),
      );
    } else {
      const img = el("img", {
        src: api.thumbUrl(item.id, item.thumb_key),
        alt: item.filename,
        loading: "lazy",
        decoding: "async",
      });
      img.addEventListener("error", () => {
        img.replaceWith(
          el("div", { class: "audio-tile" }, [
            el("div", { class: "audio-tile-icon", text: item.kind === "video" ? "🎬" : "🖼" }),
            el("div", { class: "audio-tile-label", text: item.ext.replace(".", "") }),
          ]),
        );
      });
      mediaBox.appendChild(img);
    }

    const badges = el("div", { class: "badge-row" });
    if (item.pinned) badges.appendChild(el("span", { class: "badge badge-pin", text: "📌" }));
    if (item.kind === "video") {
      badges.appendChild(
        el("span", {
          class: "badge badge-video",
          text: item.duration_s != null ? formatDuration(item.duration_s) : "VID",
        }),
      );
    } else if (item.kind === "audio") {
      badges.appendChild(
        el("span", {
          class: "badge badge-audio",
          text: item.duration_s != null ? formatDuration(item.duration_s) : "AUD",
        }),
      );
    }
    mediaBox.appendChild(badges);

    if (item.rating > 0) {
      mediaBox.appendChild(el("span", { class: "badge-star", text: `★ ${item.rating}` }));
    }
    if (!item.has_metadata) {
      mediaBox.appendChild(el("span", { class: "badge-nometa", text: "no meta" }));
    }

    const title = item.prompt_preview ? item.prompt_preview : item.filename;
    const subParts = [item.model_label || item.ext.replace(".", "").toUpperCase()];
    if (item.seed) subParts.push(`#${item.seed}`);

    const checkBtn = el("button", {
      type: "button",
      class: "card-check",
      text: "✓",
      title: isSelected ? "Deselect item" : "Select item for bulk actions",
      "aria-label": isSelected ? "Deselect item" : "Select item",
      "aria-pressed": isSelected ? "true" : "false",
      onclick: (e) => {
        e.stopPropagation();
        if (e.shiftKey && state.lastClickedIndex >= 0) {
          const start = Math.min(state.lastClickedIndex, index);
          const end = Math.max(state.lastClickedIndex, index);
          for (let i = start; i <= end; i += 1) {
            state.selectedIds.add(state.items[i].id);
          }
        } else if (state.selectedIds.has(item.id)) {
          state.selectedIds.delete(item.id);
        } else {
          state.selectedIds.add(item.id);
        }
        state.lastClickedIndex = index;
        syncCardSelectionClasses();
      },
    });
    mediaBox.appendChild(checkBtn);

    const card = el(
      "div",
      {
        class: `card${isActive ? " active" : ""}${isSelected ? " selected" : ""}`,
        dataset: undefined,
        title: `${item.filename}\n${item.prompt_preview || ""}`,
        onclick: (e) => handleCardClick(e, item, index),
      },
      [
        mediaBox,
        el("div", { class: "card-body" }, [
          el("div", { class: "card-title", text: title }),
          el("div", { class: "card-sub", text: subParts.join(" · ") }),
        ]),
      ],
    );
    card.dataset.id = String(item.id);
    if (item.kind === "video") {
      card.addEventListener("mouseenter", () => startHoverPreview(card, mediaBox, item));
      card.addEventListener("mouseleave", () => {
        if (activeHover && activeHover.card === card) stopHoverPreview();
      });
    }
    frag.appendChild(card);
  });
  gridEl.appendChild(frag);
  countEl.textContent = `${state.items.length} of ${state.total} items`;
  loadMoreBtn.classList.toggle("hidden", state.items.length >= state.total);
  updateBulkBar();
}

function handleCardClick(event, item, index) {
  // During multi-select (checkbox mode active or modifier held), toggle selection without switching the Inspector.
  if (event.shiftKey && state.lastClickedIndex >= 0) {
    const start = Math.min(state.lastClickedIndex, index);
    const end = Math.max(state.lastClickedIndex, index);
    for (let i = start; i <= end; i += 1) {
      state.selectedIds.add(state.items[i].id);
    }
    state.lastClickedIndex = index;
    syncCardSelectionClasses();
    return;
  }
  if (event.ctrlKey || event.metaKey || state.selectedIds.size > 0) {
    if (state.selectedIds.has(item.id)) state.selectedIds.delete(item.id);
    else state.selectedIds.add(item.id);
    state.lastClickedIndex = index;
    syncCardSelectionClasses();
    return;
  }
  state.lastClickedIndex = index;
  selectItem(item.id);
  syncCardSelectionClasses();
}

const inspectorHandlers = {
  mediaUrl: (item) => api.mediaUrl(item.id, item.mtime),
  jsonUrl: (id) => api.jsonUrl(id),
  compareAnchorId: null,
  copyText,
  toast,
  reuse: reuseItem,
  updateCuration,
  deleteItems: confirmDelete,
  startRename(item) {
    renderRenameInline(
      item,
      async (newName) => {
        try {
          const updated = await api.renameItem(item.id, newName);
          replaceItem(updated);
          toast(`Renamed to ${updated.filename}`, "ok");
        } catch (err) {
          toast(err.message, "error");
          refreshInspector();
        }
      },
      () => refreshInspector(),
    );
  },
  setCompareAnchor(item) {
    state.compareAnchorId = item.id;
    inspectorHandlers.compareAnchorId = item.id;
    toast(`Compare A set: ${item.filename}`);
    refreshInspector();
  },
  openCompare,
  async saveFrame(item, timestampS) {
    try {
      const res = await api.extractFrame(item.id, timestampS);
      toast(`Saved ${res.filename}`, "ok");
      if (res.item) {
        state.items.unshift(res.item);
        state.total += 1;
        renderGrid();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  },
  async copyFrame(item, timestampS) {
    try {
      const res = await fetch(api.frameUrl(item.id, timestampS, false));
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const blob = await res.blob();
      if (!navigator.clipboard?.write || typeof ClipboardItem === "undefined") {
        throw new Error("Clipboard image copy is not supported in this browser context.");
      }
      await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
      toast(`Frame @ ${timestampS.toFixed(2)}s copied to clipboard`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  },
  downloadFrame(item, timestampS) {
    const a = document.createElement("a");
    a.href = api.frameUrl(item.id, timestampS, true);
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(`Downloading frame @ ${timestampS.toFixed(2)}s…`);
  },
  async saveTrim(item, startS, endS) {
    try {
      const res = await api.trimClip(item.id, startS, endS);
      toast(`Saved ${res.filename}`, "ok");
      if (res.item) {
        state.items.unshift(res.item);
        state.total += 1;
        renderGrid();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  },
  downloadTrim(item, startS, endS) {
    const a = document.createElement("a");
    a.href = api.trimUrl(item.id, startS, endS);
    a.download = "";
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(`Trimming ${startS.toFixed(2)}s–${endS.toFixed(2)}s for download…`);
  },
};

function refreshInspector() {
  const idx = state.items.findIndex((x) => x.id === state.activeId);
  inspectorHandlers.compareAnchorId = state.compareAnchorId;
  inspectorHandlers.hasPrev = idx > 0;
  inspectorHandlers.hasNext = idx >= 0 && idx < state.items.length - 1;
  inspectorHandlers.positionLabel = idx >= 0 ? `${idx + 1} / ${state.total}` : "";
  inspectorHandlers.stepItem = stepItem;
  inspectorHandlers.autoplay = state.pendingAutoplay;
  state.pendingAutoplay = false;
  renderInspector(inspEl, state.activeItem, inspectorHandlers, state.selectedReuseGroups);
}

function replaceItem(updated) {
  const idx = state.items.findIndex((x) => x.id === updated.id);
  if (idx >= 0) state.items[idx] = { ...state.items[idx], ...updated };
  if (state.activeId === updated.id) state.activeItem = updated;
  renderGrid();
  refreshInspector();
}

async function selectItem(id) {
  const changed = state.activeId !== id;
  state.activeId = id;
  try {
    const full = await api.getItem(id);
    if (state.activeId === id) {
      state.activeItem = full;
      if (changed) state.pendingAutoplay = true;
      refreshInspector();
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function updateCuration(id, patch) {
  try {
    const updated = await api.updateCuration(id, patch);
    replaceItem(updated);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function reuseItem(id, fields) {
  try {
    const res = await api.stageReuse(id, fields);
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ wangpVault: "generator", path: res.path }, location.origin);
      toast(res.mode === "full" ? "Sending full settings to generator…" : `Sending ${fields.join(", ")} to generator…`, "ok");
    } else {
      await copyText(res.path, "Staged path copied (open inside WanGP to load directly)");
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function confirmDelete(ids, skipConfirm = false) {
  if (!ids.length) return;
  if (!skipConfirm) {
    const label = ids.length === 1 ? "this file" : `${ids.length} files`;
    if (!window.confirm(`Move ${label} (and any matching sidecar JSON) to the Windows Recycle Bin?`)) return;
  }
  try {
    const prevIdx = state.items.findIndex((x) => x.id === state.activeId);
    const res = await api.deleteItems(ids);
    const removed = new Set(res.deleted_ids || []);
    state.items = state.items.filter((x) => !removed.has(x.id));
    state.total = Math.max(0, state.total - removed.size);
    for (const id of removed) state.selectedIds.delete(id);
    let nextActiveId = null;
    if (removed.has(state.activeId)) {
      if (state.items.length > 0 && prevIdx >= 0) {
        nextActiveId = state.items[Math.min(prevIdx, state.items.length - 1)].id;
      }
      state.activeId = null;
      state.activeItem = null;
    }
    renderGrid();
    if (nextActiveId != null) {
      selectItem(nextActiveId);
    } else {
      refreshInspector();
    }
    if (res.errors && res.errors.length) {
      toast(`Recycled ${removed.size}; ${res.errors.length} error(s).`, "error");
    } else {
      toast(`Moved ${removed.size} item(s) to Recycle Bin.`, "ok");
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function loadItems(reset = true) {
  if (reset) state.offset = 0;
  try {
    const data = await api.listItems({
      ...state.filters,
      offset: state.offset,
      limit: state.limit,
    });
    state.total = data.total;
    if (reset) state.items = data.items;
    else state.items = state.items.concat(data.items);
    updateFacets(data.facets);
    updateScanPill(data.scan);
    renderGrid();
  } catch (err) {
    toast(err.message, "error");
  }
}

function closeModal() {
  modalRoot.textContent = "";
}

async function openFoldersModal() {
  const data = await api.getRoots();
  const render = (roots, includeWorkspaces) => {
    modalRoot.textContent = "";
    const addInput = el("input", { type: "text", placeholder: "C:\\path\\to\\external\\folder" });
    const body = el("div", { class: "modal-body" }, [
      el("div", { style: "color:var(--text-dim);font-size:12px", text: "Manage folders indexed by Media Vault. Default WanGP output folders are always included." }),
      el("label", { style: "display:flex;align-items:center;gap:8px;cursor:pointer" }, [
        el("input", {
          type: "checkbox",
          checked: includeWorkspaces,
          onchange: async (e) => {
            try {
              const r = await api.toggleWorkspaces(e.target.checked);
              render(r.roots, r.include_workspaces);
              toast("Updated workspace indexing", "ok");
            } catch (err) {
              toast(err.message, "error");
            }
          },
        }),
        el("span", { text: "Include WanGP workspaces folder" }),
      ]),
      el(
        "div",
        { style: "display:flex;flex-direction:column;gap:6px" },
        roots.map((r) =>
          el("div", { class: "root-row" }, [
            el("span", { class: "root-badge", text: r.source }),
            el("span", { class: "root-path", text: r.path }),
            r.source === "custom"
              ? el("button", {
                  class: "btn-danger",
                  text: "Remove",
                  onclick: async () => {
                    try {
                      const res = await api.removeRoot(r.path);
                      render(res.roots, includeWorkspaces);
                      loadItems(true);
                    } catch (err) {
                      toast(err.message, "error");
                    }
                  },
                })
              : null,
          ]),
        ),
      ),
      el(
        "form",
        {
          class: "add-root-form",
          onsubmit: async (e) => {
            e.preventDefault();
            const val = addInput.value.trim();
            if (!val) return;
            try {
              const res = await api.addRoot(val);
              addInput.value = "";
              render(res.roots, includeWorkspaces);
              toast("Folder added — scanning…", "ok");
              pollScan();
            } catch (err) {
              toast(err.message, "error");
            }
          },
        },
        [addInput, el("button", { class: "btn-primary", type: "submit", text: "Add Folder" })],
      ),
    ]);

    modalRoot.appendChild(
      el("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === e.currentTarget) closeModal(); } }, [
        el("div", { class: "modal" }, [
          el("div", { class: "modal-head" }, [
            el("span", { text: "Indexed Folders" }),
            el("button", { class: "btn-ghost", text: "Close", onclick: closeModal }),
          ]),
          body,
        ]),
      ]),
    );
  };
  render(data.roots, data.include_workspaces);
}

async function openCompare(idA, idB) {
  try {
    const [a, b] = await Promise.all([api.getItem(idA), api.getItem(idB)]);
    const previewFor = (item) => {
      const box = el("div", { class: "compare-media" });
      const src = api.mediaUrl(item.id, item.mtime);
      if (item.kind === "image") box.appendChild(el("img", { src, alt: item.filename }));
      else if (item.kind === "video") box.appendChild(el("video", { src, controls: true, loop: true, preload: "metadata" }));
      else if (item.kind === "audio") box.appendChild(el("audio", { src, controls: true, preload: "metadata" }));
      box.appendChild(el("div", { class: "card-sub", text: item.filename }));
      return box;
    };

    const rows = [
      ["Model", a.model_label, b.model_label],
      ["Seed", a.seed, b.seed],
      ["Resolution", a.resolution, b.resolution],
      ["Steps", a.steps ?? "", b.steps ?? ""],
      ["CFG / Temp", a.cfg ?? "", b.cfg ?? ""],
      ["FPS / Frames", `${a.fps ?? ""}/${a.frames ?? ""}`, `${b.fps ?? ""}/${b.frames ?? ""}`],
      ["LoRAs", (a.loras || []).map((l) => `${l.label} ${l.multiplier}`).join("\n"), (b.loras || []).map((l) => `${l.label} ${l.multiplier}`).join("\n")],
      ["Prompt", a.prompt, b.prompt],
      ["Alt / Neg", a.alt_prompt, b.alt_prompt],
    ];

    const table = el("table", { class: "diff-table" }, [
      el("thead", {}, [el("tr", {}, [el("th", { text: "Field" }), el("th", { text: "A" }), el("th", { text: "B" })])]),
      el(
        "tbody",
        {},
        rows.map(([label, va, vb]) => {
          const sa = String(va ?? "");
          const sb = String(vb ?? "");
          return el("tr", { class: sa !== sb ? "diff-row-diff" : "" }, [
            el("td", { text: label, style: "font-weight:600;width:110px" }),
            el("td", { text: sa || "—" }),
            el("td", { text: sb || "—" }),
          ]);
        }),
      ),
    ]);

    modalRoot.appendChild(
      el("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === e.currentTarget) closeModal(); } }, [
        el("div", { class: "modal wide" }, [
          el("div", { class: "modal-head" }, [
            el("span", { text: "Compare A / B" }),
            el("button", { class: "btn-ghost", text: "Close", onclick: closeModal }),
          ]),
          el("div", { class: "modal-body" }, [
            el("div", { class: "compare-grid" }, [previewFor(a), previewFor(b)]),
            table,
          ]),
        ]),
      ]),
    );
  } catch (err) {
    toast(err.message, "error");
  }
}

// Event bindings
let searchDebounce = null;
searchInput.addEventListener("input", () => {
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(() => {
    state.filters.q = searchInput.value.trim();
    loadItems(true);
  }, 180);
});

document.getElementById("kind-pills").addEventListener("click", (e) => {
  const btn = e.target.closest(".pill");
  if (!btn) return;
  document.querySelectorAll("#kind-pills .pill").forEach((p) => p.classList.remove("active"));
  btn.classList.add("active");
  state.filters.kind = btn.dataset.kind || "";
  loadItems(true);
});

modelFilter.addEventListener("change", () => {
  state.filters.model = modelFilter.value;
  loadItems(true);
});

dirFilter.addEventListener("change", () => {
  const val = dirFilter.value;
  if (!val) {
    state.filters.root = "";
    state.filters.rel_dir = "";
  } else {
    const [root, rel] = val.split("||");
    state.filters.root = root || "";
    state.filters.rel_dir = rel || "";
  }
  loadItems(true);
});

ratingFilter.addEventListener("change", () => {
  state.filters.min_rating = Number(ratingFilter.value || 0);
  loadItems(true);
});

pinnedToggle.addEventListener("click", () => {
  state.filters.pinned_only = !state.filters.pinned_only;
  pinnedToggle.classList.toggle("active", state.filters.pinned_only);
  loadItems(true);
});

sortSelect.addEventListener("change", () => {
  state.filters.sort = sortSelect.value;
  loadItems(true);
});

thumbSlider.addEventListener("input", () => {
  document.documentElement.style.setProperty("--thumb-size", `${thumbSlider.value}px`);
});

document.getElementById("folders-btn").addEventListener("click", openFoldersModal);
document.getElementById("rescan-btn").addEventListener("click", async () => {
  try {
    const res = await api.triggerScan();
    updateScanPill(res.scan);
    toast(res.started ? "Incremental rescan started" : "Scan already running");
  } catch (err) {
    toast(err.message, "error");
  }
});

loadMoreBtn.addEventListener("click", () => {
  state.offset = state.items.length;
  loadItems(false);
});

document.getElementById("bulk-select-all-btn").addEventListener("click", () => {
  for (const item of state.items) state.selectedIds.add(item.id);
  syncCardSelectionClasses();
});
document.getElementById("bulk-delete-btn").addEventListener("click", () => confirmDelete([...state.selectedIds]));
document.getElementById("bulk-clear-btn").addEventListener("click", () => {
  state.selectedIds.clear();
  syncCardSelectionClasses();
});
bulkCompareBtn.addEventListener("click", () => {
  const ids = [...state.selectedIds];
  if (ids.length === 2) openCompare(ids[0], ids[1]);
});

// Keyboard shortcuts
window.addEventListener("keydown", (e) => {
  const tag = (e.target?.tagName || "").toLowerCase();
  const inInput = tag === "input" || tag === "textarea" || tag === "select";

  if (e.key === "Escape") {
    if (modalRoot.childElementCount > 0) closeModal();
    else if (inInput) e.target.blur();
    else {
      state.selectedIds.clear();
      syncCardSelectionClasses();
    }
    return;
  }
  if (inInput) return;

  if (e.key === "/") {
    e.preventDefault();
    searchInput.focus();
  } else if (e.key === "ArrowRight" || e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "ArrowUp") {
    if (!state.items.length) return;
    e.preventDefault();
    const delta = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : -1;
    stepItem(delta);
  } else if (e.key === " " && state.activeItem?.kind === "video") {
    const vid = inspEl.querySelector("video");
    if (vid) {
      e.preventDefault();
      if (vid.paused) vid.play();
      else vid.pause();
    }
  } else if (e.key.toLowerCase() === "c" && state.activeItem?.prompt) {
    copyText(state.activeItem.prompt, "Prompt copied");
  } else if (e.key.toLowerCase() === "s" && state.activeItem?.seed) {
    copyText(state.activeItem.seed, "Seed copied");
  } else if (e.key === "Enter" && state.activeItem?.raw) {
    reuseItem(state.activeItem.id, ["all"]);
  } else if (e.key === "F2" && state.activeItem) {
    e.preventDefault();
    inspectorHandlers.startRename(state.activeItem);
  } else if (e.key === "Delete") {
    const targets = state.selectedIds.size > 0 ? [...state.selectedIds] : (state.activeId != null ? [state.activeId] : []);
    if (targets.length > 0) confirmDelete(targets);
  } else if (["1", "2", "3", "4", "5"].includes(e.key) && state.activeItem) {
    const r = Number(e.key);
    updateCuration(state.activeItem.id, { rating: state.activeItem.rating === r ? 0 : r });
  }
});

// Boot
initResizer();
attachFullscreenButton();
loadItems(true);
pollScan();
