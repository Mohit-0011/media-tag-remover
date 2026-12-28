(() => {
  "use strict";

  const Engine = window.TagRemoverEngine;
  const REDUCED_MOTION = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (id) => document.getElementById(id);

  const state = {
    items: new Map(),
    order: [],
    checked: new Set(),
    selectedId: null,
    fullDetailsOpen: false,
    tagTab: "before",
    previewSide: "before",
    filter: "all",
    search: "",
    drawerOpen: false,
    cleaning: false,
    zipUrl: null,
    reportUrl: null,
    lastJob: null,
  };

  // --- Interruptible substepped spring solver (zero deps) ---
  function createSpring({ value = 0, damping = 0.85, response = 0.32, onUpdate, onRest }) {
    let pos = value, vel = 0, target = value, raf = 0, last = 0;
    function tick(now) {
      let rem = Math.min(0.05, Math.max(0.001, (now - last) / 1000));
      last = now;
      const omega = (2 * Math.PI) / response;
      const k = omega * omega, c = 2 * damping * omega;
      while (rem > 0) {
        const step = Math.min(rem, 1 / 120);
        const acc = k * (target - pos) - c * vel;
        vel += acc * step;
        pos += vel * step;
        rem -= step;
      }
      onUpdate(pos);
      if (Math.abs(target - pos) < 0.0015 && Math.abs(vel) < 0.01) {
        pos = target; vel = 0; onUpdate(pos); raf = 0;
        if (onRest) onRest(pos);
        return;
      }
      raf = requestAnimationFrame(tick);
    }
    return {
      get value() { return pos; },
      stop() { if (raf) cancelAnimationFrame(raf); raf = 0; },
      set(next) { this.stop(); pos = next; target = next; vel = 0; onUpdate(pos); },
      to(next, { initialVelocity, damping: d, response: r } = {}) {
        if (typeof d === "number") damping = d;
        if (typeof r === "number") response = r;
        target = next;
        if (typeof initialVelocity === "number") vel = initialVelocity;
        if (REDUCED_MOTION) { this.set(next); if (onRest) onRest(next); return; }
        if (!raf) { last = performance.now(); raf = requestAnimationFrame(tick); }
      },
    };
  }

  const project = (v, decel = 0.996) => ((v / 1000) * decel) / (1 - decel);
  const rubberBand = (offset, dim, c = 0.55) => (offset * dim * c) / (dim + c * Math.abs(offset));

  const drawerEl = $("drawerSheet");
  const scrimEl = $("drawerScrim");
  drawerEl.inert = true;

  const drawerSpring = createSpring({
    value: 1, damping: 0.96, response: 0.32,
    onUpdate(p) {
      drawerEl.style.transform = `translate3d(${p * 108}%, 0, 0)`;
      scrimEl.style.opacity = String(Math.max(0, Math.min(1, 1 - p)));
    },
    onRest(p) {
      if (p >= 0.99) {
        scrimEl.classList.add("hidden");
        drawerEl.classList.remove("is-open");
        drawerEl.setAttribute("aria-hidden", "true");
        drawerEl.inert = true;
      }
    },
  });

  function setDrawerOpen(open, { velocity = 0, bounce = false } = {}) {
    state.drawerOpen = open;
    $("btnToggleMode").setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      scrimEl.classList.remove("hidden");
      drawerEl.classList.add("is-open");
      drawerEl.setAttribute("aria-hidden", "false");
      drawerEl.inert = false;
    }
    drawerSpring.to(open ? 0 : 1, { initialVelocity: velocity, damping: bounce ? 0.78 : 0.96, response: open ? 0.34 : 0.28 });
  }

  let drag = null;
  drawerEl.addEventListener("pointerdown", (e) => {
    if (!state.drawerOpen) return;
    if (e.target.closest("input, select, button, a")) return;
    if (!e.target.closest("#drawerHandle") && e.clientX > drawerEl.getBoundingClientRect().left + 32) return;
    const width = drawerEl.offsetWidth || 440;
    drag = { id: e.pointerId, startX: e.clientX, grabOffset: drawerSpring.value * width, lastX: e.clientX, lastT: performance.now(), vx: 0, locked: false, width };
    drawerEl.setPointerCapture(e.pointerId);
  });
  drawerEl.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.startX;
    if (!drag.locked) { if (Math.abs(dx) < 10) return; drag.locked = true; drawerSpring.stop(); }
    const now = performance.now();
    drag.vx = 0.7 * ((e.clientX - drag.lastX) / Math.max(1, now - drag.lastT)) + 0.3 * drag.vx;
    drag.lastX = e.clientX; drag.lastT = now;
    const rawPx = drag.grabOffset + dx;
    drawerSpring.set((rawPx < 0 ? rubberBand(rawPx, drag.width * 0.45) : rawPx) / drag.width);
  });
  function endDrag(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag; drag = null;
    try { drawerEl.releasePointerCapture(e.pointerId); } catch {}
    if (!d.locked) return;
    const pxPerSec = d.vx * 1000;
    const shouldClose = (drawerSpring.value * d.width + project(pxPerSec)) / d.width > 0.38;
    setDrawerOpen(!shouldClose, { velocity: pxPerSec / d.width, bounce: Math.abs(pxPerSec) > 350 });
  }
  drawerEl.addEventListener("pointerup", endDrag);
  drawerEl.addEventListener("pointercancel", endDrag);

  document.addEventListener("pointerdown", (e) => {
    const t = e.target.closest(".btn, .pill-btn, .chip, .icon-btn, .full-toggle, .file-row");
    if (!t || t.disabled) return;
    t.classList.add("is-pressed");
    const clear = () => {
      t.classList.remove("is-pressed");
      window.removeEventListener("pointerup", clear);
      window.removeEventListener("pointercancel", clear);
      t.removeEventListener("pointerleave", clear);
    };
    window.addEventListener("pointerup", clear, { once: true });
    window.addEventListener("pointercancel", clear, { once: true });
    t.addEventListener("pointerleave", clear, { once: true });
  });

  // --- Helpers ---
  function fmtBytes(n) {
    if (n == null) return "-";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }
  function showToast(msg) {
    const t = $("toast");
    t.textContent = msg; t.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => t.classList.add("hidden"), 5500);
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
  const makeBadge = (text, cls) => el("span", { class: `badge badge-${cls || "other"}`, text });
  function revokeUrls(it) {
    if (it.previewUrl) URL.revokeObjectURL(it.previewUrl);
    if (it.cleanedUrl) URL.revokeObjectURL(it.cleanedUrl);
  }
  function revokeJobUrls() {
    if (state.zipUrl) { URL.revokeObjectURL(state.zipUrl); state.zipUrl = null; }
    if (state.reportUrl) { URL.revokeObjectURL(state.reportUrl); state.reportUrl = null; }
  }
  function resetIdleDock() {
    revokeJobUrls();
    state.lastJob = null;
    $("jobPanel").classList.add("hidden");
    $("dockIdle").classList.remove("hidden");
  }
  function computeSearch(it) {
    return [it.name, it.fmt, ...(it.beforeTags || []).map((t) => `${t.category} ${t.location} ${t.key} ${t.value_preview}`)].join(" ").toLowerCase();
  }
  function allItems() { return state.order.map((id) => state.items.get(id)).filter(Boolean); }
  function filteredItems() {
    const q = state.search.trim().toLowerCase();
    return allItems().filter((it) => {
      if (state.filter === "ai" && !(it.aiCount > 0)) return false;
      if (state.filter === "image" && it.mediaKind !== "image") return false;
      if (state.filter === "inspect_only" && it.canClean) return false;
      if (q && !(it._search || "").includes(q)) return false;
      return true;
    });
  }

  function updateChrome() {
    const items = allItems();
    const hasFiles = items.length > 0;
    $("dropzone").classList.toggle("compact", hasFiles);
    $("heroTitle").textContent = hasFiles ? "Drop more images or videos" : "Drop images to strip hidden tags";
    $("queueSection").classList.toggle("hidden", !hasFiles);
    $("actionDock").classList.toggle("hidden", !hasFiles && !state.lastJob);

    const totalTags = items.reduce((s, it) => s + it.beforeTags.length, 0);
    const totalAi = items.reduce((s, it) => s + it.aiCount, 0);
    const cleaned = items.filter((it) => it.status === "cleaned" || it.status === "already_clean").length;
    $("statFiles").textContent = String(items.length);
    $("statTags").textContent = String(totalTags);
    $("statAi").textContent = String(totalAi);
    $("statCleaned").textContent = String(cleaned);

    const mini = $("miniStats");
    mini.classList.toggle("hidden", !hasFiles);
    mini.textContent = totalAi > 0 ? `${items.length} · ${totalAi} AI` : `${items.length} ${items.length === 1 ? "file" : "files"}`;

    const selCleanable = items.filter((it) => state.checked.has(it.id) && it.canClean).length;
    $("queueHeading").textContent = `${items.length} ${items.length === 1 ? "file" : "files"}`;
    $("dockSummary").textContent = totalTags > 0 ? `${selCleanable} ready · ${totalTags} tags found` : `${selCleanable} ready`;
    $("btnClean").textContent = `Clean ${selCleanable}`;
    $("btnClean").disabled = selCleanable === 0 || state.cleaning;
  }

  function buildInlineDetails(it) {
    const box = el("div", { class: "inline-details" });
    const infoChildren = [];
    const thumb = it.cleanedUrl || it.previewUrl;
    if (thumb && it.mediaKind === "image") infoChildren.push(el("img", { class: "mini-thumb", src: thumb, alt: it.name }));

    const chips = [makeBadge(it.status.replace("_", " "), it.status)];
    chips.push(el("span", { text: it.bytesAfter != null ? `${fmtBytes(it.bytesBefore)} -> ${fmtBytes(it.bytesAfter)}` : fmtBytes(it.bytesBefore) }));
    chips.push(el("span", { text: `${it.beforeTags.length} tags` }));
    if (it.aiCount > 0) chips.push(makeBadge(`${it.aiCount} AI`, "c2pa"));
    if (it.removedTags.length > 0) chips.push(el("span", { text: `${it.removedTags.length} removed` }));
    infoChildren.push(el("div", { class: "mini-summary" }, [el("div", { class: "mini-chips" }, chips)]));

    const right = [];
    if (it.cleanedUrl) {
      right.push(el("a", {
        class: "btn btn-primary btn-sm",
        href: it.cleanedUrl,
        download: it.cleanedName,
        text: "Download",
        onclick: (ev) => ev.stopPropagation(),
      }));
    }
    right.push(el("button", {
      type: "button",
      class: "full-toggle",
      "aria-expanded": state.fullDetailsOpen ? "true" : "false",
      text: state.fullDetailsOpen ? "Hide full details ▲" : "Full details ▼",
      onclick: (ev) => { ev.stopPropagation(); state.fullDetailsOpen = !state.fullDetailsOpen; renderQueue(); },
    }));

    box.appendChild(el("div", { class: "mini-details-bar" }, [
      el("div", { class: "mini-details-info" }, infoChildren),
      el("div", { class: "mini-actions" }, right),
    ]));

    const notes = [...(it.warnings || [])];
    if (it.error) notes.unshift(`Error: ${it.error}`);
    if (notes.length) {
      const warn = el("div", { class: "warnings-box" });
      notes.forEach((n) => warn.appendChild(el("div", { text: `! ${n}` })));
      box.appendChild(warn);
    }

    if (!state.fullDetailsOpen) return box;

    const full = el("div", { class: "full-details-body" });
    const previewCard = el("div", { class: "preview-card" });
    const stage = el("div", { class: "preview-stage" });

    function drawPreview() {
      stage.textContent = "";
      const url = state.previewSide === "after" && it.cleanedUrl ? it.cleanedUrl : it.previewUrl;
      if (url && it.mediaKind === "image") stage.appendChild(el("img", { src: url, alt: it.name }));
      else if (url && it.mediaKind === "video") stage.appendChild(el("video", { src: url, controls: true, preload: "metadata" }));
      else stage.appendChild(el("span", { class: "muted", text: "No browser preview for this format." }));
    }

    if (it.cleanedUrl) {
      const pBtns = [];
      const tb = el("div", { class: "preview-toolbar" }, [["before", "Original"], ["after", "Cleaned"]].map(([side, label]) => {
        const b = el("button", {
          type: "button",
          class: `chip${state.previewSide === side ? " active" : ""}`,
          text: label,
          onclick: () => {
            state.previewSide = side;
            pBtns.forEach((entry) => entry.b.classList.toggle("active", entry.side === side));
            drawPreview();
          },
        });
        pBtns.push({ side, b });
        return b;
      }));
      previewCard.appendChild(tb);
    } else state.previewSide = "before";
    drawPreview();
    previewCard.appendChild(stage);
    full.appendChild(previewCard);

    const tbody = el("tbody");
    function fillTable() {
      tbody.textContent = "";
      const rows = state.tagTab === "removed" ? it.removedTags : state.tagTab === "remaining" ? it.remainingTags : it.beforeTags;
      if (!rows.length) {
        tbody.appendChild(el("tr", {}, [el("td", { colspan: 4, class: "muted", text: "No tags." })]));
        return;
      }
      for (const t of rows) {
        tbody.appendChild(el("tr", {}, [
          el("td", {}, [makeBadge(t.category, t.category)]),
          el("td", { class: "mono", title: t.location, text: t.key }),
          el("td", { class: "mono", text: t.value_preview }),
          el("td", { text: t.removable ? "remove" : "keep" }),
        ]));
      }
    }

    const tabBtns = [];
    const tabs = el("div", { class: "tag-tabs" }, [
      ["before", `Before (${it.beforeTags.length})`],
      ["removed", `Removed (${it.removedTags.length})`],
      ["remaining", `Remaining (${it.remainingTags.length})`],
    ].map(([key, label]) => {
      const btn = el("button", {
        type: "button",
        class: `tag-tab${state.tagTab === key ? " active" : ""}`,
        text: label,
        onclick: () => {
          state.tagTab = key;
          tabBtns.forEach((entry) => entry.btn.classList.toggle("active", entry.key === key));
          fillTable();
        },
      });
      tabBtns.push({ key, btn });
      return btn;
    }));
    full.appendChild(tabs);
    fillTable();
    full.appendChild(el("div", { class: "tag-table-wrap" }, [
      el("table", { class: "tag-table" }, [
        el("thead", {}, [el("tr", {}, [el("th", { text: "Tag" }), el("th", { text: "Key" }), el("th", { text: "Value" }), el("th", { text: "State" })])]),
        tbody,
      ]),
    ]));
    box.appendChild(full);
    return box;
  }

  function renderQueue() {
    const list = $("queueList");
    list.textContent = "";
    const items = filteredItems();
    if (!items.length && allItems().length) {
      list.appendChild(el("div", { class: "empty-state muted", text: "No files match filter." }));
      updateChrome();
      return;
    }

    for (const it of items) {
      const cb = el("input", {
        type: "checkbox",
        disabled: !it.canClean,
        checked: state.checked.has(it.id) && it.canClean,
        onclick: (ev) => {
          ev.stopPropagation();
          if (ev.target.checked) state.checked.add(it.id); else state.checked.delete(it.id);
          updateChrome();
        },
      });

      const sub = [el("span", { text: it.fmt.toUpperCase() })];
      if (!it.canClean) sub.push(makeBadge("inspect only", "inspect_only"));
      else if (it.status === "cleaned" || it.status === "already_clean") {
        sub.push(makeBadge(it.status.replace("_", " "), it.status));
        sub.push(el("span", { text: `${it.beforeTags.length} -> ${it.remainingTags.length}` }));
      } else if (it.status === "error") sub.push(makeBadge("error", "error"));
      else sub.push(el("span", { text: `${it.beforeTags.length} tags` }));
      if (it.aiCount > 0) sub.push(makeBadge(`${it.aiCount} AI`, "c2pa"));
      sub.push(el("span", { text: fmtBytes(it.bytesAfter ?? it.bytesBefore) }));

      const acts = [];
      if (it.cleanedUrl) {
        acts.push(el("a", { class: "file-dl", href: it.cleanedUrl, download: it.cleanedName, text: "Download", onclick: (ev) => ev.stopPropagation() }));
      }
      acts.push(el("button", {
        type: "button", class: "file-remove", title: "Remove", text: "×",
        onclick: (ev) => {
          ev.stopPropagation();
          revokeUrls(it);
          state.items.delete(it.id); state.checked.delete(it.id);
          state.order = state.order.filter((x) => x !== it.id);
          if (state.selectedId === it.id) { state.selectedId = null; state.fullDetailsOpen = false; }
          if (state.items.size === 0 && !state.cleaning) resetIdleDock();
          renderQueue();
        },
      }));

      const isSelected = state.selectedId === it.id;
      const children = [el("div", {
        class: "file-row",
        onclick: () => {
          if (isSelected) { state.selectedId = null; state.fullDetailsOpen = false; }
          else { state.selectedId = it.id; state.previewSide = it.cleanedUrl ? "after" : "before"; state.fullDetailsOpen = false; }
          renderQueue();
        },
      }, [cb, el("div", { class: "file-main" }, [el("div", { class: "file-name", title: it.name, text: it.name }), el("div", { class: "file-sub" }, sub)]), el("div", { class: "file-actions" }, acts)])];
      if (isSelected) children.push(buildInlineDetails(it));
      list.appendChild(el("div", { class: `file-item${isSelected ? " selected" : ""}` }, children));
    }
    updateChrome();
  }

  let seq = 0;
  async function ingestFiles(fileObjs) {
    for (const file of Array.from(fileObjs || [])) {
      try {
        const res = await Engine.inspectFile(file, file.name);
        const id = `f${++seq}`;
        const item = {
          id, name: file.name, cleanedName: Engine.cleanedFilename(file.name),
          file, fmt: res.fmt, mediaKind: res.mediaKind, canClean: res.canCleanInBrowser,
          status: res.canCleanInBrowser ? "ready" : (res.fmt === "unsupported" ? "unsupported" : "inspect_only"),
          bytesBefore: res.size, bytesAfter: null,
          beforeTags: res.tags, removedTags: [], remainingTags: res.tags,
          aiCount: res.tags.filter(Engine.isAiTag).length,
          warnings: res.warnings || [], error: null,
          previewUrl: (res.mediaKind === "image" || res.mediaKind === "video") ? URL.createObjectURL(file) : null,
          cleanedUrl: null, cleanedBytes: null,
        };
        item._search = computeSearch(item);
        state.items.set(id, item);
        state.order.push(id);
        if (item.canClean) state.checked.add(id);
        if (!state.selectedId && fileObjs.length === 1) state.selectedId = id;
        renderQueue();
      } catch (err) {
        showToast(`${file.name}: ${err.message}`);
      }
    }
  }

  async function runClean() {
    const targets = allItems().filter((it) => state.checked.has(it.id) && it.canClean);
    if (!targets.length || state.cleaning) return;

    revokeJobUrls();
    state.cleaning = true;
    const opts = { aiOnly: $("optMode").value === "ai", stripColor: !$("optKeepColor").checked };
    $("dockIdle").classList.add("hidden");
    $("jobPanel").classList.remove("hidden");
    $("jobSpinner").classList.remove("hidden");
    $("jobBarFill").classList.add("active");
    $("jobBarFill").classList.remove("done");
    $("jobDownloads").textContent = "";
    $("jobChips").textContent = "";
    updateChrome();

    const counts = {};
    const zipEntries = [];
    const reportRows = [];
    let done = 0;

    for (const it of targets) {
      $("jobStatusText").textContent = `Cleaning ${done}/${targets.length}`;
      $("jobCurrentFile").textContent = it.name;
      $("jobPercent").textContent = `${Math.round((done / targets.length) * 100)}%`;
      $("jobBarFill").style.width = `${Math.round((done / targets.length) * 100)}%`;
      await new Promise((r) => setTimeout(r, 0));

      try {
        const raw = new Uint8Array(await it.file.arrayBuffer());
        const out = await Engine.cleanBytes(raw, it.fmt, opts);
        if (it.cleanedUrl) URL.revokeObjectURL(it.cleanedUrl);
        it.cleanedBytes = out.bytes;
        it.cleanedUrl = URL.createObjectURL(new Blob([out.bytes], { type: out.mime }));
        it.bytesAfter = out.bytes.length;
        it.removedTags = out.removedTags;
        it.remainingTags = out.remainingTags;
        it.warnings = Array.from(new Set([...(it.warnings || []), ...(out.warnings || [])]));
        it.status = out.removedTags.length || out.bytes.length !== it.bytesBefore ? "cleaned" : "already_clean";
        it.error = null;
        zipEntries.push({ name: it.cleanedName, bytes: out.bytes });
      } catch (err) {
        it.status = "error";
        it.error = err.message;
      }
      counts[it.status] = (counts[it.status] || 0) + 1;
      reportRows.push({
        name: it.name, cleaned_name: it.cleanedName, format: it.fmt, status: it.status,
        bytes_before: it.bytesBefore, bytes_after: it.bytesAfter,
        removed_count: it.removedTags.length, remaining_count: it.remainingTags.length,
        removed_tags: it.removedTags, remaining_tags: it.remainingTags, warnings: it.warnings, error: it.error,
      });
      done += 1;
      renderQueue();
    }

    state.cleaning = false;
    state.lastJob = { counts, total: targets.length };
    $("jobSpinner").classList.add("hidden");
    $("jobBarFill").classList.remove("active");
    $("jobBarFill").classList.add("done");
    $("jobBarFill").style.width = "100%";
    $("jobPercent").textContent = "100%";
    $("jobStatusText").textContent = `Done (${done}/${targets.length})`;
    $("jobCurrentFile").textContent = "";
    $("dockIdle").classList.remove("hidden");

    const chips = $("jobChips");
    chips.textContent = "";
    for (const [k, v] of Object.entries(counts)) chips.appendChild(makeBadge(`${k.replace("_", " ")}: ${v}`, k));

    const dls = $("jobDownloads");
    if (zipEntries.length) {
      state.zipUrl = URL.createObjectURL(new Blob([Engine.buildZip(zipEntries)], { type: "application/zip" }));
      dls.appendChild(el("a", { class: "btn btn-primary btn-sm", href: state.zipUrl, download: "cleaned_media.zip", text: "Download ZIP" }));
    }
    state.reportUrl = URL.createObjectURL(new Blob([JSON.stringify({ mode: opts, total: targets.length, counts, files: reportRows }, null, 2)], { type: "application/json" }));
    dls.appendChild(el("a", { class: "btn btn-ghost-glass btn-sm", href: state.reportUrl, download: "tag_remover_report.json", text: "Report" }));
    updateChrome();
  }

  // --- Wire events ---
  $("btnToggleMode").addEventListener("click", () => setDrawerOpen(!state.drawerOpen));
  $("btnCloseDrawer").addEventListener("click", () => setDrawerOpen(false));
  scrimEl.addEventListener("click", () => setDrawerOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.drawerOpen) setDrawerOpen(false); });

  $("btnPickFiles").addEventListener("click", () => $("fileInput").click());
  $("fileInput").addEventListener("change", (ev) => { ingestFiles(ev.target.files); ev.target.value = ""; });
  $("btnTrySample").addEventListener("click", () => {
    const sampleBytes = Engine.createSampleAiPng();
    const file = new File([sampleBytes], "sample_ai_photo.png", { type: "image/png" });
    ingestFiles([file]);
  });

  const dz = $("dropzone");
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("dragover"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("dragover"); }));
  dz.addEventListener("drop", (e) => ingestFiles(e.dataTransfer.files));

  $("btnToggleFilters").addEventListener("click", () => $("queueFilters").classList.toggle("hidden"));
  $("btnSelectAll").addEventListener("click", () => { allItems().filter((i) => i.canClean).forEach((i) => state.checked.add(i.id)); renderQueue(); });
  $("btnSelectNone").addEventListener("click", () => { state.checked.clear(); renderQueue(); });
  $("btnClear").addEventListener("click", () => {
    if (state.cleaning) return showToast("Wait for current batch to finish.");
    allItems().forEach(revokeUrls);
    state.items.clear(); state.checked.clear(); state.order = [];
    state.selectedId = null; state.fullDetailsOpen = false;
    resetIdleDock();
    renderQueue();
  });
  $("btnClean").addEventListener("click", runClean);

  document.querySelectorAll("#filterPills .chip").forEach((b) => {
    b.addEventListener("click", () => {
      state.filter = b.dataset.filter;
      document.querySelectorAll("#filterPills .chip").forEach((x) => x.classList.toggle("active", x === b));
      renderQueue();
    });
  });
  $("searchInput").addEventListener("input", (e) => { state.search = e.target.value; renderQueue(); });

  renderQueue();
})();
