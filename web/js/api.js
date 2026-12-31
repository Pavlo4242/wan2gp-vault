async function request(url, options = {}) {
  const init = { ...options };
  if (init.body && typeof init.body === "object") {
    init.headers = { "Content-Type": "application/json", ...(init.headers || {}) };
    init.body = JSON.stringify(init.body);
  }
  const res = await fetch(url, init);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      if (data && data.detail) detail = data.detail;
    } catch {
      // keep status text
    }
    throw new Error(detail);
  }
  return res.json();
}

export const api = {
  listItems(params) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== "" && v !== null && v !== undefined && v !== false && v !== 0) {
        qs.set(k, String(v));
      }
    }
    return request(`api/items?${qs.toString()}`);
  },
  getItem(id) {
    return request(`api/items/${id}`);
  },
  renameItem(id, newName) {
    return request(`api/items/${id}/rename`, { method: "POST", body: { new_name: newName } });
  },
  deleteItems(ids) {
    return request("api/items/delete", { method: "POST", body: { ids } });
  },
  updateCuration(id, patch) {
    return request(`api/items/${id}/curation`, { method: "PATCH", body: patch });
  },
  stageReuse(id, fields) {
    return request(`api/items/${id}/reuse`, { method: "POST", body: { fields } });
  },
  extractFrame(id, timestampS) {
    return request(`api/items/${id}/extract-frame`, { method: "POST", body: { timestamp_s: timestampS } });
  },
  frameUrl(id, timestampS, download = false) {
    const t = Math.max(0, Number(timestampS) || 0).toFixed(3);
    return `api/items/${id}/frame?t=${encodeURIComponent(t)}${download ? "&download=1" : ""}`;
  },
  trimClip(id, startS, endS) {
    return request(`api/items/${id}/trim`, { method: "POST", body: { start_s: startS, end_s: endS } });
  },
  trimUrl(id, startS, endS) {
    const s = Math.max(0, Number(startS) || 0).toFixed(3);
    const e = Math.max(0, Number(endS) || 0).toFixed(3);
    return `api/items/${id}/trim?start=${encodeURIComponent(s)}&end=${encodeURIComponent(e)}`;
  },
  getRoots() {
    return request("api/roots");
  },
  addRoot(path) {
    return request("api/roots", { method: "POST", body: { path } });
  },
  removeRoot(path) {
    return request(`api/roots?path=${encodeURIComponent(path)}`, { method: "DELETE" });
  },
  toggleWorkspaces(enabled) {
    return request("api/roots/workspaces", { method: "POST", body: { enabled } });
  },
  triggerScan() {
    return request("api/scan", { method: "POST" });
  },
  scanStatus() {
    return request("api/scan/status");
  },
  thumbUrl(id, thumbKey) {
    return `api/items/${id}/thumb?v=${encodeURIComponent(thumbKey || "")}`;
  },
  mediaUrl(id, mtime) {
    return `api/items/${id}/media?v=${encodeURIComponent(String(mtime || ""))}`;
  },
  jsonUrl(id) {
    return `api/items/${id}/json`;
  },
};
