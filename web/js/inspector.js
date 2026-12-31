const FIELD_GROUP_DEFS = [
  { id: "prompt", label: "Prompt" },
  { id: "alt_prompt", label: "Alt / Negative" },
  { id: "seed", label: "Seed" },
  { id: "model", label: "Model" },
  { id: "loras", label: "LoRAs + Mults" },
  { id: "resolution", label: "Size / Length / FPS" },
  { id: "sampling", label: "Steps / CFG / Temp" },
  { id: "custom", label: "Custom Settings" },
];

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, String(v));
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

export function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "";
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

const VOLUME_STORAGE_KEY = "vault_volume";
const MUTED_STORAGE_KEY = "vault_muted";
const LOOP_STORAGE_KEY = "vault_loop";

function getSavedLoop() {
  try {
    const saved = localStorage.getItem(LOOP_STORAGE_KEY);
    if (saved !== null) return saved === "1";
  } catch {
    // ignore storage errors
  }
  return true;
}

function createLoopToggle(mediaEl) {
  const btn = el("button", {
    type: "button",
    class: "btn-subtle",
  });
  const sync = (isOn) => {
    mediaEl.loop = isOn;
    btn.textContent = isOn ? "Loop: On" : "Loop: Off";
    btn.title = isOn ? "Looping enabled (click to disable)" : "Looping disabled (click to enable)";
    btn.setAttribute("aria-pressed", isOn ? "true" : "false");
    btn.style.padding = "2px 7px";
    btn.style.fontSize = "11px";
    btn.style.borderColor = isOn ? "var(--accent)" : "";
    btn.style.background = isOn ? "var(--accent-bg)" : "";
    btn.style.color = isOn ? "var(--accent)" : "";
  };
  sync(getSavedLoop());
  btn.addEventListener("click", () => {
    const next = !mediaEl.loop;
    sync(next);
    try {
      localStorage.setItem(LOOP_STORAGE_KEY, next ? "1" : "0");
    } catch {
      // ignore storage errors
    }
  });
  return btn;
}

function bindPersistentVolume(mediaEl) {
  try {
    const savedVol = localStorage.getItem(VOLUME_STORAGE_KEY);
    if (savedVol !== null) {
      const vol = Number(savedVol);
      if (Number.isFinite(vol) && vol >= 0 && vol <= 1) mediaEl.volume = vol;
    }
    const savedMuted = localStorage.getItem(MUTED_STORAGE_KEY);
    if (savedMuted !== null) mediaEl.muted = savedMuted === "1";
  } catch {
    // ignore storage errors
  }
  mediaEl.addEventListener("volumechange", () => {
    try {
      localStorage.setItem(VOLUME_STORAGE_KEY, String(mediaEl.volume));
      localStorage.setItem(MUTED_STORAGE_KEY, mediaEl.muted ? "1" : "0");
    } catch {
      // ignore storage errors
    }
  });
}

export function renderInspector(container, item, handlers, selectedGroups) {
  container.textContent = "";
  if (!item) {
    container.appendChild(
      el("div", { class: "inspector-empty" }, [
        el("div", { class: "empty-title", text: "Select a media file" }),
        el("p", { text: "Inspect prompts, seeds, LoRAs, and settings — then send all or selected fields straight to WanGP's generator." }),
      ]),
    );
    return;
  }

  // Media preview
  const preview = el("div", { class: `preview-box${item.kind === "audio" ? " is-audio" : ""}` });
  const mediaSrc = handlers.mediaUrl(item);
  let videoEl = null;
  let audioEl = null;
  if (item.kind === "image") {
    preview.appendChild(el("img", { src: mediaSrc, alt: item.filename }));
  } else if (item.kind === "video") {
    videoEl = el("video", { src: mediaSrc, controls: true, loop: getSavedLoop(), preload: "metadata" });
    bindPersistentVolume(videoEl);
    if (handlers.autoplay) {
      videoEl.autoplay = true;
      videoEl.play().catch(() => {});
    }
    preview.appendChild(videoEl);
  } else if (item.kind === "audio") {
    audioEl = el("audio", { src: mediaSrc, controls: true, loop: getSavedLoop(), preload: "metadata" });
    bindPersistentVolume(audioEl);
    if (handlers.autoplay) {
      audioEl.autoplay = true;
      audioEl.play().catch(() => {});
    }
    preview.appendChild(audioEl);
  } else {
    preview.appendChild(el("div", { class: "empty-title", text: item.filename }));
  }
  if (handlers.positionLabel) {
    preview.appendChild(el("span", { class: "preview-index-badge", text: handlers.positionLabel }));
  }
  preview.appendChild(
    el("button", {
      type: "button",
      class: "preview-overlay-btn preview-delete-btn",
      text: "🗑",
      title: "Recycle this file (Del)",
      "aria-label": "Recycle this file",
      onclick: (e) => {
        e.stopPropagation();
        handlers.deleteItems([item.id], true);
      },
    }),
  );
  preview.appendChild(
    el("button", {
      type: "button",
      class: "preview-overlay-btn preview-nav-btn prev",
      text: "‹",
      title: "Previous item (← / ↑)",
      "aria-label": "Previous item",
      disabled: !handlers.hasPrev,
      onclick: (e) => {
        e.stopPropagation();
        handlers.stepItem(-1);
      },
    }),
  );
  preview.appendChild(
    el("button", {
      type: "button",
      class: "preview-overlay-btn preview-nav-btn next",
      text: "›",
      title: "Next item (→ / ↓)",
      "aria-label": "Next item",
      disabled: !handlers.hasNext,
      onclick: (e) => {
        e.stopPropagation();
        handlers.stepItem(1);
      },
    }),
  );
  container.appendChild(preview);

  // Extract-frame bar for videos
  if (videoEl) {
    const fps = item.fps && item.fps > 0
      ? item.fps
      : (item.frames > 0 && item.duration_s > 0 ? item.frames / item.duration_s : 24);
    const stepFrame = (delta) => {
      videoEl.pause();
      const curIdx = Math.round((videoEl.currentTime || 0) * fps);
      const maxT = Number.isFinite(videoEl.duration) ? videoEl.duration : Infinity;
      const target = Math.max(0, Math.min(maxT, (curIdx + delta) / fps));
      // Slight nudge past exact boundary prevents decoders from snapping back to the prior frame.
      videoEl.currentTime = target > 0 ? Math.min(maxT, target + 0.001) : 0;
    };
    const tsLabel = el("span", { class: "frame-ts", text: "Frame @ 0.00s" });
    const updateTs = () => {
      tsLabel.textContent = `Frame @ ${(videoEl.currentTime || 0).toFixed(2)}s`;
    };
    videoEl.addEventListener("timeupdate", updateTs);
    videoEl.addEventListener("seeked", updateTs);
    container.appendChild(
      el("div", { class: "frame-bar" }, [
        el("div", { style: "display:flex;align-items:center;gap:5px" }, [
          tsLabel,
          el("button", {
            class: "btn-subtle",
            style: "padding:2px 6px;font-size:11px",
            text: "‹ 1f",
            title: `Previous frame (${fps.toFixed(1)} fps)`,
            onclick: () => stepFrame(-1),
          }),
          el("button", {
            class: "btn-subtle",
            style: "padding:2px 6px;font-size:11px",
            text: "1f ›",
            title: `Advance 1 frame (${fps.toFixed(1)} fps)`,
            onclick: () => stepFrame(1),
          }),
          createLoopToggle(videoEl),
        ]),
        el("div", { class: "frame-btns" }, [
          el("button", {
            class: "btn-subtle",
            style: "padding:3px 8px;font-size:11px",
            text: "Save Frame",
            title: "Save full-res PNG next to the video and index it",
            onclick: () => handlers.saveFrame(item, videoEl.currentTime || 0),
          }),
          el("button", {
            class: "btn-subtle",
            style: "padding:3px 8px;font-size:11px",
            text: "Copy Frame",
            title: "Copy full-res PNG frame to clipboard",
            onclick: () => handlers.copyFrame(item, videoEl.currentTime || 0),
          }),
          el("button", {
            class: "btn-subtle",
            style: "padding:3px 8px;font-size:11px",
            text: "Download PNG",
            title: "Download full-res PNG frame without saving to disk",
            onclick: () => handlers.downloadFrame(item, videoEl.currentTime || 0),
          }),
        ]),
      ]),
    );
  } else if (audioEl) {
    container.appendChild(
      el("div", { class: "frame-bar" }, [
        el("span", { class: "frame-ts", text: "Audio playback" }),
        createLoopToggle(audioEl),
      ]),
    );
  }

  // Lightweight clip trimming bar for video and audio
  const trimMediaEl = videoEl || audioEl;
  if (trimMediaEl) {
    const initialDur = item.duration_s && item.duration_s > 0 ? Number(item.duration_s) : 0;
    let previewStopHandler = null;

    const inInput = el("input", {
      type: "number",
      class: "trim-input",
      min: "0",
      step: "0.05",
      value: "0.00",
      title: "Trim start time (seconds)",
      "aria-label": "Trim start time",
    });
    const outInput = el("input", {
      type: "number",
      class: "trim-input",
      min: "0.05",
      step: "0.05",
      value: initialDur > 0 ? initialDur.toFixed(2) : "",
      placeholder: "end",
      title: "Trim end time (seconds)",
      "aria-label": "Trim end time",
    });
    const durLabel = el("span", { class: "trim-dur", text: initialDur > 0 ? `Δ ${initialDur.toFixed(2)}s` : "" });

    const getRange = () => {
      const maxD = Number.isFinite(trimMediaEl.duration) && trimMediaEl.duration > 0
        ? trimMediaEl.duration
        : (initialDur > 0 ? initialDur : Infinity);
      const s = Math.max(0, Number(inInput.value) || 0);
      const rawE = outInput.value === "" ? (Number.isFinite(maxD) ? maxD : 0) : Number(outInput.value);
      const e = Number.isFinite(maxD) ? Math.min(maxD, rawE) : rawE;
      return { s, e };
    };
    const updateDur = () => {
      const { s, e } = getRange();
      durLabel.textContent = e > s ? `Δ ${(e - s).toFixed(2)}s` : "invalid";
      durLabel.style.color = e - s >= 0.05 ? "var(--accent)" : "var(--danger)";
    };
    inInput.addEventListener("input", updateDur);
    outInput.addEventListener("input", updateDur);
    trimMediaEl.addEventListener("loadedmetadata", () => {
      if (Number.isFinite(trimMediaEl.duration) && trimMediaEl.duration > 0) {
        if (!outInput.value) outInput.value = trimMediaEl.duration.toFixed(2);
        inInput.max = trimMediaEl.duration.toFixed(3);
        outInput.max = trimMediaEl.duration.toFixed(3);
        updateDur();
      }
    });

    const clearPreviewStop = () => {
      if (previewStopHandler) {
        trimMediaEl.removeEventListener("timeupdate", previewStopHandler);
        previewStopHandler = null;
      }
    };
    const previewBtn = el("button", {
      type: "button",
      class: "btn-subtle",
      style: "padding:2px 7px;font-size:11px",
      text: "Preview",
      title: "Play only the selected In→Out range",
      onclick: () => {
        const { s, e } = getRange();
        if (e - s < 0.05) {
          handlers.toast("End time must be after start time.", "error");
          return;
        }
        clearPreviewStop();
        trimMediaEl.currentTime = s;
        previewStopHandler = () => {
          if (trimMediaEl.currentTime >= e) {
            trimMediaEl.pause();
            clearPreviewStop();
          }
        };
        trimMediaEl.addEventListener("timeupdate", previewStopHandler);
        trimMediaEl.play().catch(() => {});
      },
    });
    const saveTrimBtn = el("button", {
      type: "button",
      class: "btn-subtle",
      style: "padding:2px 8px;font-size:11px",
      text: "Save Clip",
      title: "Trim segment next to source (CPU-only, keeps metadata, auto-indexed)",
      onclick: async () => {
        const { s, e } = getRange();
        if (e - s < 0.05) {
          handlers.toast("End time must be at least 0.05s after start time.", "error");
          return;
        }
        saveTrimBtn.disabled = true;
        saveTrimBtn.textContent = "Trimming…";
        try {
          await handlers.saveTrim(item, s, e);
        } finally {
          saveTrimBtn.disabled = false;
          saveTrimBtn.textContent = "Save Clip";
        }
      },
    });
    const downloadTrimBtn = el("button", {
      type: "button",
      class: "btn-subtle",
      style: "padding:2px 8px;font-size:11px",
      text: "Download",
      title: "Download trimmed segment without saving to disk",
      onclick: () => {
        const { s, e } = getRange();
        if (e - s < 0.05) {
          handlers.toast("End time must be at least 0.05s after start time.", "error");
          return;
        }
        handlers.downloadTrim(item, s, e);
      },
    });

    container.appendChild(
      el("div", { class: "trim-bar" }, [
        el("div", { class: "trim-row" }, [
          el("span", { class: "frame-ts", text: "Trim" }),
          el("button", {
            type: "button",
            class: "btn-subtle",
            style: "padding:2px 6px;font-size:11px",
            text: "Set In",
            title: "Use current playback position as start",
            onclick: () => {
              inInput.value = (trimMediaEl.currentTime || 0).toFixed(2);
              updateDur();
            },
          }),
          inInput,
          el("button", {
            type: "button",
            class: "btn-subtle",
            style: "padding:2px 6px;font-size:11px",
            text: "Set Out",
            title: "Use current playback position as end",
            onclick: () => {
              outInput.value = (trimMediaEl.currentTime || 0).toFixed(2);
              updateDur();
            },
          }),
          outInput,
          durLabel,
        ]),
        el("div", { class: "trim-row" }, [
          previewBtn,
          saveTrimBtn,
          downloadTrimBtn,
        ]),
      ]),
    );
  }

  // Title + rename slot
  const titleRow = el("div", { class: "insp-title-row", id: "insp-title-row" }, [
    el("div", { class: "insp-filename", text: item.filename, title: item.abs_path }),
    el("button", { class: "btn-subtle", text: "Rename", title: "Rename file (F2)", onclick: () => handlers.startRename(item) }),
  ]);
  container.appendChild(titleRow);

  // File info line
  const metaBits = [formatBytes(item.size)];
  if (item.duration_s != null) metaBits.push(formatDuration(item.duration_s));
  if (item.resolution) metaBits.push(item.resolution);
  if (item.rel_dir) metaBits.push(item.rel_dir);
  container.appendChild(el("div", { class: "insp-meta-line", text: metaBits.join(" · ") }));

  // Quick actions
  const actionRow = el("div", { class: "insp-actions-row" }, [
    el("button", {
      class: "btn-subtle",
      text: item.pinned ? "📌 Unpin" : "📌 Pin",
      onclick: () => handlers.updateCuration(item.id, { pinned: !item.pinned }),
    }),
    el("button", {
      class: "btn-subtle",
      text: handlers.compareAnchorId === item.id ? "Compare A ✓" : "Set Compare A",
      onclick: () => handlers.setCompareAnchor(item),
    }),
    handlers.compareAnchorId && handlers.compareAnchorId !== item.id
      ? el("button", {
          class: "btn-subtle",
          text: "Compare w/ A",
          onclick: () => handlers.openCompare(handlers.compareAnchorId, item.id),
        })
      : null,
    el("button", {
      class: "btn-subtle",
      text: "Copy JSON",
      disabled: !item.raw,
      onclick: () => handlers.copyText(JSON.stringify(item.raw, null, 2), "Settings JSON copied"),
    }),
    el("a", {
      class: `btn-subtle${item.raw ? "" : " hidden"}`,
      href: handlers.jsonUrl(item.id),
      text: "Download JSON",
      style: "text-decoration:none",
    }),
    el("button", {
      class: "btn-danger",
      text: "Recycle",
      title: "Move file to Windows Recycle Bin (Del)",
      onclick: () => handlers.deleteItems([item.id]),
    }),
  ]);
  container.appendChild(actionRow);

  // Prompt section
  if (item.has_metadata && item.prompt) {
    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head" }, [
          el("span", { text: "Prompt" }),
          el("div", { style: "display:flex;gap:5px" }, [
            el("button", {
              class: "btn-ghost",
              style: "padding:1px 6px;font-size:11px",
              text: "Copy (C)",
              onclick: () => handlers.copyText(item.prompt, "Prompt copied"),
            }),
            el("button", {
              class: "btn-subtle",
              style: "padding:1px 7px;font-size:11px",
              text: "→ Generator",
              onclick: () => handlers.reuse(item.id, ["prompt"]),
            }),
          ]),
        ]),
        el("div", { class: "prompt-text", text: item.prompt }),
      ]),
    );
  }

  if (item.alt_prompt) {
    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head" }, [
          el("span", { text: "Alt / Negative Prompt" }),
          el("button", {
            class: "btn-ghost",
            style: "padding:1px 6px;font-size:11px",
            text: "Copy",
            onclick: () => handlers.copyText(item.alt_prompt, "Alt prompt copied"),
          }),
        ]),
        el("div", { class: "prompt-text", text: item.alt_prompt, style: "max-height:110px" }),
      ]),
    );
  }

  // Key settings grid
  if (item.has_metadata) {
    const kvItems = [
      ["Model", item.model_label || item.model_type || "—", item.model_type],
      ["Seed", item.seed || "—", item.seed],
      ["Resolution", item.resolution || "—", item.resolution],
      ["Steps", item.steps != null ? String(item.steps) : "—", item.steps != null ? String(item.steps) : ""],
      ["CFG / Temp", item.cfg != null ? String(item.cfg) : "—", item.cfg != null ? String(item.cfg) : ""],
      ["FPS / Frames", [item.fps != null ? `${item.fps} fps` : "", item.frames != null ? `${item.frames} f` : ""].filter(Boolean).join(" / ") || "—", ""],
      ["Duration", item.duration_s != null ? formatDuration(item.duration_s) : "—", ""],
      ["Gen Time", item.gen_time_s != null ? formatDuration(item.gen_time_s) : "—", ""],
    ];
    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head", text: "Key Settings" }),
        el(
          "div",
          { class: "kv-grid" },
          kvItems.map(([label, val, copyVal]) =>
            el("div", { class: "kv-cell" }, [
              el("div", { class: "kv-label", text: label }),
              el("div", {
                class: `kv-val${copyVal ? " clickable" : ""}`,
                text: val,
                title: copyVal ? `Click to copy: ${copyVal}` : val,
                onclick: copyVal ? () => handlers.copyText(copyVal, `${label} copied`) : null,
              }),
            ]),
          ),
        ),
      ]),
    );
  } else {
    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head", text: "Metadata" }),
        el("div", { style: "color:var(--text-muted);font-size:12px", text: "No embedded WanGP settings or sidecar JSON found for this file." }),
      ]),
    );
  }

  // LoRAs
  if (item.loras && item.loras.length > 0) {
    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head" }, [
          el("span", { text: `LoRAs (${item.loras.length})` }),
          el("button", {
            class: "btn-ghost",
            style: "padding:1px 6px;font-size:11px",
            text: "Copy Mults",
            onclick: () => handlers.copyText(item.loras_multipliers || "", "LoRA multipliers copied"),
          }),
        ]),
        el(
          "div",
          { class: "chip-list" },
          item.loras.map((l) =>
            el("span", { class: "chip", title: l.name }, [
              l.label,
              l.multiplier ? el("strong", { text: l.multiplier }) : null,
            ]),
          ),
        ),
      ]),
    );
  }

  // Selective reuse panel
  if (item.raw) {
    const available = new Set(item.available_groups || []);
    const checks = el(
      "div",
      { class: "field-checks" },
      FIELD_GROUP_DEFS.map((def) => {
        const isAvail = available.has(def.id);
        const cb = el("input", {
          type: "checkbox",
          checked: isAvail && selectedGroups.has(def.id),
          disabled: !isAvail,
          onchange: (e) => {
            if (e.target.checked) selectedGroups.add(def.id);
            else selectedGroups.delete(def.id);
          },
        });
        return el("label", { class: `field-check${isAvail ? "" : " disabled"}` }, [cb, el("span", { text: def.label })]);
      }),
    );

    container.appendChild(
      el("div", { class: "section" }, [
        el("div", { class: "section-head", text: "Reuse in WanGP Generator" }),
        el("div", { class: "reuse-btns" }, [
          el("button", {
            class: "btn-primary",
            text: "Send All to Generator",
            onclick: () => handlers.reuse(item.id, ["all"]),
          }),
          el("button", {
            class: "btn-subtle",
            text: "Send Selected Fields",
            onclick: () => {
              const chosen = FIELD_GROUP_DEFS.map((d) => d.id).filter((id) => selectedGroups.has(id) && available.has(id));
              if (!chosen.length) {
                handlers.toast("Select at least one available field.", "error");
                return;
              }
              handlers.reuse(item.id, chosen);
            },
          }),
          available.has("prompt")
            ? el("button", {
                class: "btn-subtle",
                text: "Prompt Only",
                onclick: () => handlers.reuse(item.id, ["prompt"]),
              })
            : null,
        ]),
        checks,
      ]),
    );
  }

  // Curation (rating, tags, notes)
  const stars = el("div", { class: "stars" });
  for (let i = 1; i <= 5; i += 1) {
    stars.appendChild(
      el("button", {
        class: `star-btn${i <= (item.rating || 0) ? " on" : ""}`,
        text: "★",
        title: `Rate ${i} star${i > 1 ? "s" : ""} (click again to clear)`,
        onclick: () => handlers.updateCuration(item.id, { rating: item.rating === i ? 0 : i }),
      }),
    );
  }

  const tagsInput = el("input", {
    class: "curation-input",
    type: "text",
    value: (item.tags || []).join(", "),
    placeholder: "Tags (comma-separated, Enter to save)",
    onkeydown: (e) => {
      if (e.key === "Enter") {
        const parsed = e.target.value.split(",").map((s) => s.trim()).filter(Boolean);
        handlers.updateCuration(item.id, { tags: parsed });
      }
    },
    onblur: (e) => {
      const parsed = e.target.value.split(",").map((s) => s.trim()).filter(Boolean);
      const prev = (item.tags || []).join(",");
      if (parsed.join(",") !== prev) handlers.updateCuration(item.id, { tags: parsed });
    },
  });

  const notesInput = el("textarea", {
    class: "curation-input",
    placeholder: "Notes about what worked or what to tweak…",
    value: item.notes || "",
    onblur: (e) => {
      if (e.target.value !== (item.notes || "")) handlers.updateCuration(item.id, { notes: e.target.value });
    },
  });
  notesInput.value = item.notes || "";

  container.appendChild(
    el("div", { class: "section" }, [
      el("div", { class: "section-head" }, [el("span", { text: "Curation" }), stars]),
      tagsInput,
      notesInput,
    ]),
  );

  // Raw metadata collapsible
  if (item.raw) {
    container.appendChild(
      el("div", { class: "section" }, [
        el("details", {}, [
          el("summary", { text: `Raw Metadata (${Object.keys(item.raw).length} keys)` }),
          el("pre", { class: "raw-json", text: JSON.stringify(item.raw, null, 2) }),
        ]),
      ]),
    );
  }
}

export function renderRenameInline(item, onCommit, onCancel) {
  const row = document.getElementById("insp-title-row");
  if (!row) return;
  const dot = item.filename.lastIndexOf(".");
  const stem = dot > 0 ? item.filename.slice(0, dot) : item.filename;
  const ext = dot > 0 ? item.filename.slice(dot) : "";
  row.textContent = "";

  const input = el("input", { class: "rename-input", type: "text", value: stem });
  const commit = () => {
    const val = input.value.trim();
    if (!val || val === stem) onCancel();
    else onCommit(val);
  };
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") commit();
    else if (e.key === "Escape") onCancel();
  });

  row.appendChild(input);
  row.appendChild(el("span", { style: "color:var(--text-muted);align-self:center;font-size:11px", text: ext }));
  row.appendChild(el("button", { class: "btn-primary", text: "Save", onclick: commit }));
  row.appendChild(el("button", { class: "btn-ghost", text: "Cancel", onclick: onCancel }));
  input.focus();
  input.select();
}
