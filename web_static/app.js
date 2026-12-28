(() => {
  "use strict";

  const TOKEN = window.__API_TOKEN__ || "";
  const state = {
    mode: "upload",          // "upload" | "local"
    items: new Map(),        // id -> serialized report
    order: [],               // ordered ids
    checked: new Set(),      // ids selected for clean
    selectedId: null,
    filter: "all",
    search: "",
    tagTab: "before",        // "before" | "removed" | "remaining"
    previewSide: "before",   // "before" | "after"
    activeJob: null,
    pollTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtBytes(num) {
    if (num == null) return "-";
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 6000);
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) node.setAttribute(k, v === true ? "" : String(v));
    }
    for (const ch of children) {
      if (ch == null) continue;
      node.appendChild(typeof ch === "string" ? document.createTextNode(ch) : ch);
    }
    return node;
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "X-Tag-Remover-Token": TOKEN }, opts.headers || {});
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function visibleItemsForMode() {
    return state.order.map((id) => state.items.get(id)).filter((it) => it && it.source === state.mode);
  }

  function computeSearchText(it) {
    return [
      it.name,
      it.detected_format,
      ...(it.before_tags || []).map((t) => `${t.category} ${t.location} ${t.key} ${t.value_preview}`),
    ].join(" ").toLowerCase();
  }

  function filteredItems() {
    const q = state.search.trim().toLowerCase();
    return visibleItemsForMode().filter((it) => {
      if (state.filter === "ai" && !(it.ai_count > 0)) return false;
      if (state.filter === "image" && it.media_kind !== "image") return false;
      if (state.filter === "video" && it.media_kind !== "video") return false;
      if (state.filter === "issues" && !["error", "unsupported", "needs_exiftool"].includes(it.status)) return false;
      if (q && !(it._searchText || computeSearchText(it)).includes(q)) return false;
      return true;
    });
  }

  function updateStats() {
    const all = Array.from(state.items.values());
    const modeItems = visibleItemsForMode();
    const totalTags = modeItems.reduce((s, it) => s + (it.before_count || 0), 0);
    const totalAi = modeItems.reduce((s, it) => s + (it.ai_count || 0), 0);
    const cleaned = modeItems.filter((it) => it.status === "cleaned" || it.status === "already_clean").length;
    $("statFiles").textContent = String(all.length);
    $("statTags").textContent = String(totalTags);
    $("statAi").textContent = String(totalAi);
    $("statCleaned").textContent = String(cleaned);

    const selCount = modeItems.filter((it) => state.checked.has(it.id)).length;
    const btnClean = $("btnClean");
    const running = state.activeJob && state.activeJob.status === "running";
    btnClean.textContent = `Clean Selected (${selCount})`;
    btnClean.disabled = selCount === 0 || running;
  }

  function makeBadge(text, clsSuffix) {
    return el("span", { class: `badge badge-${clsSuffix || "other"}`, text });
  }

  function renderQueue() {
    const list = $("queueList");
    list.textContent = "";
    const items = filteredItems();
    if (items.length === 0) {
      list.appendChild(
        el("div", { class: "empty-state" }, [
          el("p", { text: visibleItemsForMode().length ? "No files match current filter." : "No media loaded in this tab." }),
          el("p", { class: "muted", text: state.mode === "upload" ? "Upload or drop images/videos above." : "Enter a local folder path and click Scan Path." }),
        ])
      );
      updateStats();
      return;
    }

    for (const it of items) {
      const cb = el("input", {
        type: "checkbox",
        checked: state.checked.has(it.id),
        onclick: (ev) => {
          ev.stopPropagation();
          if (ev.target.checked) state.checked.add(it.id);
          else state.checked.delete(it.id);
          updateStats();
        },
      });

      const subParts = [
        makeBadge(it.status.replace("_", " "), it.status),
        el("span", { text: it.detected_format.toUpperCase() }),
      ];
      if (it.ai_count > 0) subParts.push(makeBadge(`${it.ai_count} AI/C2PA`, "c2pa"));
      if (it.status === "cleaned" || it.status === "already_clean") {
        subParts.push(el("span", { text: `${it.before_count} -> ${it.remaining_removable_count} removable` }));
      } else {
        subParts.push(el("span", { text: `${it.before_count} tags` }));
      }
      subParts.push(el("span", { text: fmtBytes(it.bytes_after ?? it.bytes_before) }));

      const rmBtn = el("button", {
        type: "button",
        class: "file-remove",
        title: "Remove from list",
        text: "x",
        onclick: async (ev) => {
          ev.stopPropagation();
          try {
            await api(`/api/items/${it.id}`, { method: "DELETE" });
            state.items.delete(it.id);
            state.checked.delete(it.id);
            state.order = state.order.filter((x) => x !== it.id);
            if (state.selectedId === it.id) state.selectedId = null;
            renderQueue();
            renderInspector();
          } catch (err) {
            showToast(err.message);
          }
        },
      });

      const row = el(
        "div",
        {
          class: `file-row${state.selectedId === it.id ? " selected" : ""}`,
          onclick: () => {
            state.selectedId = it.id;
            state.previewSide = it.has_output ? "after" : "before";
            renderQueue();
            renderInspector();
          },
        },
        [
          cb,
          el("div", { class: "file-main" }, [
            el("div", { class: "file-name", title: it.name, text: it.name }),
            el("div", { class: "file-sub" }, subParts),
          ]),
          rmBtn,
        ]
      );
      list.appendChild(row);
    }
    updateStats();
  }

  function renderInspector() {
    const it = state.selectedId ? state.items.get(state.selectedId) : null;
    if (!it) {
      $("inspectorEmpty").classList.remove("hidden");
      $("inspectorContent").classList.add("hidden");
      return;
    }
    $("inspectorEmpty").classList.add("hidden");
    $("inspectorContent").classList.remove("hidden");

    $("inspName").textContent = it.name;
    const meta = $("inspMeta");
    meta.textContent = "";
    meta.appendChild(makeBadge(it.status.replace("_", " "), it.status));
    meta.appendChild(el("span", { text: `Format: ${it.detected_format.toUpperCase()}` }));
    meta.appendChild(
      el("span", {
        text: it.bytes_after != null ? `${fmtBytes(it.bytes_before)} -> ${fmtBytes(it.bytes_after)}` : fmtBytes(it.bytes_before),
      })
    );
    if (it.output_path && it.source === "local") {
      meta.appendChild(el("span", { class: "muted", text: `Out: ${it.output_path}` }));
    }

    const actions = $("inspActions");
    actions.textContent = "";
    if (it.download_url) {
      actions.appendChild(el("a", { class: "btn btn-primary btn-sm", href: it.download_url, text: "Download Cleaned" }));
    }

    const toggleBar = $("previewToggleBar");
    if (it.cleaned_preview_url) {
      toggleBar.classList.remove("hidden");
      toggleBar.querySelectorAll(".pill").forEach((b) => {
        b.classList.toggle("active", b.dataset.preview === state.previewSide);
      });
    } else {
      toggleBar.classList.add("hidden");
      state.previewSide = "before";
    }

    const stage = $("previewStage");
    stage.textContent = "";
    const pUrl = state.previewSide === "after" && it.cleaned_preview_url ? it.cleaned_preview_url : it.preview_url;
    if (pUrl && it.media_kind === "image") {
      stage.appendChild(el("img", { src: pUrl, alt: it.name }));
    } else if (pUrl && it.media_kind === "video") {
      stage.appendChild(el("video", { src: pUrl, controls: true, preload: "metadata" }));
    } else {
      stage.appendChild(el("span", { class: "muted", text: "No preview available for this format." }));
    }

    const warnBox = $("inspWarnings");
    warnBox.textContent = "";
    const notes = [...(it.warnings || [])];
    if (it.error) notes.unshift(`Error: ${it.error}`);
    if (notes.length) {
      warnBox.classList.remove("hidden");
      notes.forEach((n) => warnBox.appendChild(el("div", { text: `! ${n}` })));
    } else {
      warnBox.classList.add("hidden");
    }

    $("countBefore").textContent = String((it.before_tags || []).length);
    $("countRemoved").textContent = String((it.removed_tags || []).length);
    $("countRemaining").textContent = String((it.remaining_tags || []).length);

    document.querySelectorAll(".tag-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === state.tagTab);
    });

    const rows =
      state.tagTab === "removed" ? (it.removed_tags || [])
        : state.tagTab === "remaining" ? (it.remaining_tags || [])
        : (it.before_tags || []);
    const tbody = $("tagTableBody");
    tbody.textContent = "";
    if (!rows.length) {
      tbody.appendChild(
        el("tr", {}, [
          el("td", { colspan: 5, class: "muted", text: "No tags in this view." }),
        ])
      );
      return;
    }
    for (const t of rows) {
      tbody.appendChild(
        el("tr", {}, [
          el("td", {}, [makeBadge(t.category, t.category)]),
          el("td", { class: "mono", text: t.location }),
          el("td", { class: "mono", text: t.key }),
          el("td", { class: "mono", text: t.value_preview }),
          el("td", { text: t.removable ? "removable" : "structural" }),
        ])
      );
    }
  }

  function addItem(item) {
    item._searchText = computeSearchText(item);
    state.items.set(item.id, item);
    if (!state.order.includes(item.id)) state.order.push(item.id);
    state.checked.add(item.id);
    if (!state.selectedId) state.selectedId = item.id;
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    switchMode("upload");
    const box = $("uploadProgress");
    box.classList.remove("hidden");
    const fill = $("uploadBarFill");
    fill.classList.add("active");
    let done = 0;

    for (const f of files) {
      $("uploadLabel").textContent = `Inspecting ${f.name}...`;
      $("uploadCount").textContent = `${done} / ${files.length}`;
      fill.style.width = `${Math.round((done / files.length) * 100)}%`;
      try {
        const res = await fetch(`/api/upload?filename=${encodeURIComponent(f.name)}`, {
          method: "POST",
          headers: {
            "X-Tag-Remover-Token": TOKEN,
            "Content-Type": "application/octet-stream",
          },
          body: f,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
        addItem(data.item);
      } catch (err) {
        showToast(`${f.name}: ${err.message}`);
      }
      done += 1;
      $("uploadCount").textContent = `${done} / ${files.length}`;
      fill.style.width = `${Math.round((done / files.length) * 100)}%`;
      renderQueue();
      renderInspector();
    }

    fill.classList.remove("active");
    $("uploadLabel").textContent = `Uploaded & inspected ${files.length} file(s).`;
    setTimeout(() => box.classList.add("hidden"), 1800);
  }

  async function scanLocal() {
    const path = $("localPath").value.trim();
    if (!path) {
      showToast("Enter a file or folder path first.");
      return;
    }
    const btn = $("btnScanLocal");
    btn.disabled = true;
    btn.textContent = "Scanning...";
    try {
      const data = await api("/api/scan-local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          path,
          recursive: $("optRecursive").checked,
          output_dir: $("localOutputDir").value.trim() || null,
        }),
      });
      for (const it of data.items) addItem(it);
      renderQueue();
      renderInspector();
      if (!data.count) showToast("No files found at that path.");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Scan Path";
    }
  }

  function renderJob(job) {
    state.activeJob = job;
    const panel = $("jobPanel");
    panel.classList.remove("hidden");
    const running = job.status === "running" || job.status === "queued";

    $("jobSpinner").classList.toggle("hidden", !running);
    $("btnCancelJob").classList.toggle("hidden", !running);
    $("jobStatusText").textContent =
      running ? `Processing batch (${job.completed}/${job.total})`
      : job.status === "cancelled" ? `Cancelled (${job.completed}/${job.total})`
      : `Finished (${job.completed}/${job.total})`;
    $("jobCurrentFile").textContent = running && job.current_file ? job.current_file : "";
    $("jobPercent").textContent = `${job.percent}%`;

    const fill = $("jobBarFill");
    fill.style.width = `${job.percent}%`;
    fill.classList.toggle("active", running);
    fill.classList.toggle("done", job.status === "done");

    const chips = $("jobChips");
    chips.textContent = "";
    for (const [k, v] of Object.entries(job.counts || {})) {
      chips.appendChild(makeBadge(`${k.replace("_", " ")}: ${v}`, k));
    }

    const dls = $("jobDownloads");
    dls.textContent = "";
    if (job.zip_url) {
      dls.appendChild(el("a", { class: "btn btn-primary btn-sm", href: job.zip_url, text: "Download All (.zip)" }));
    }
    if (!running && job.report_url) {
      dls.appendChild(el("a", { class: "btn btn-secondary btn-sm", href: job.report_url, text: "JSON Report" }));
    }

    const outDirEl = $("jobOutDir");
    if (job.source_mode === "local" && job.output_dir) {
      outDirEl.textContent = `Output folder: ${job.output_dir}`;
      outDirEl.classList.remove("hidden");
    } else {
      outDirEl.classList.add("hidden");
    }

    let selectedChanged = false;
    for (const f of job.files || []) {
      const existing = state.items.get(f.id);
      if (f.report) {
        f.report._searchText = computeSearchText(f.report);
        if (f.id === state.selectedId && (!existing || existing.status !== f.report.status)) {
          selectedChanged = true;
        }
        state.items.set(f.id, f.report);
      } else if (existing) {
        if (f.id === state.selectedId && existing.status !== f.status) {
          selectedChanged = true;
        }
        existing.status = f.status;
        if (f.error) existing.error = f.error;
      }
    }
    renderQueue();
    if (!running || selectedChanged) {
      renderInspector();
    }
  }

  async function pollJob(jobId) {
    clearTimeout(state.pollTimer);
    try {
      const job = await api(`/api/jobs/${jobId}`);
      renderJob(job);
      if (job.status === "running" || job.status === "queued") {
        state.pollTimer = setTimeout(() => pollJob(jobId), 250);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  async function startClean() {
    const modeItems = visibleItemsForMode();
    const ids = modeItems.filter((it) => state.checked.has(it.id)).map((it) => it.id);
    if (!ids.length) return;
    try {
      const job = await api("/api/clean", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          item_ids: ids,
          ai_only: $("optMode").value === "ai",
          strip_color_profile: !$("optKeepColor").checked,
          strip_sei: $("optStripSei").checked,
          drop_subtitles: $("optDropSubs").checked,
          faststart: $("optFaststart").checked,
          recursive: $("optRecursive").checked,
          output_dir: state.mode === "local" ? ($("localOutputDir").value.trim() || null) : null,
          jobs: Number($("optJobs").value) || 1,
        }),
      });
      renderJob(job);
      pollJob(job.job_id);
    } catch (err) {
      showToast(err.message);
    }
  }

  function switchMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".mode-tab").forEach((b) => {
      const active = b.dataset.mode === mode;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("modeUpload").classList.toggle("hidden", mode !== "upload");
    $("modeLocal").classList.toggle("hidden", mode !== "local");
    const first = visibleItemsForMode()[0];
    state.selectedId = first ? first.id : null;
    renderQueue();
    renderInspector();
  }

  // Wire events
  document.querySelectorAll(".mode-tab").forEach((b) => b.addEventListener("click", () => switchMode(b.dataset.mode)));
  $("btnPickFiles").addEventListener("click", () => $("fileInput").click());
  $("btnPickFolder").addEventListener("click", () => $("folderInput").click());
  $("fileInput").addEventListener("change", (ev) => { uploadFiles(ev.target.files); ev.target.value = ""; });
  $("folderInput").addEventListener("change", (ev) => { uploadFiles(ev.target.files); ev.target.value = ""; });

  const dz = $("dropzone");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("dragover"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("dragover"); }));
  dz.addEventListener("drop", (e) => uploadFiles(e.dataTransfer.files));

  $("btnScanLocal").addEventListener("click", scanLocal);
  $("localPath").addEventListener("keydown", (e) => { if (e.key === "Enter") scanLocal(); });

  $("btnClean").addEventListener("click", startClean);
  $("btnCancelJob").addEventListener("click", async () => {
    if (!state.activeJob) return;
    try { await api(`/api/jobs/${state.activeJob.job_id}/cancel`, { method: "POST" }); } catch (err) { showToast(err.message); }
  });

  $("btnSelectAll").addEventListener("click", () => {
    visibleItemsForMode().forEach((it) => state.checked.add(it.id));
    renderQueue();
  });
  $("btnSelectNone").addEventListener("click", () => {
    visibleItemsForMode().forEach((it) => state.checked.delete(it.id));
    renderQueue();
  });
  $("btnClear").addEventListener("click", async () => {
    try {
      await api("/api/items/clear", { method: "POST" });
      state.items.clear();
      state.checked.clear();
      state.order = [];
      state.selectedId = null;
      state.activeJob = null;
      clearTimeout(state.pollTimer);
      $("jobPanel").classList.add("hidden");
      renderQueue();
      renderInspector();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.querySelectorAll("#filterPills .pill").forEach((b) => {
    b.addEventListener("click", () => {
      state.filter = b.dataset.filter;
      document.querySelectorAll("#filterPills .pill").forEach((x) => x.classList.toggle("active", x === b));
      renderQueue();
    });
  });
  $("searchInput").addEventListener("input", (e) => { state.search = e.target.value; renderQueue(); });

  document.querySelectorAll(".tag-tab").forEach((b) => {
    b.addEventListener("click", () => { state.tagTab = b.dataset.tab; renderInspector(); });
  });
  document.querySelectorAll("#previewToggleBar .pill").forEach((b) => {
    b.addEventListener("click", () => { state.previewSide = b.dataset.preview; renderInspector(); });
  });

  renderQueue();
  renderInspector();
})();
