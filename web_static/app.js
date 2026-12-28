(() => {
  "use strict";

  const TOKEN = window.__API_TOKEN__ || "";
  const REDUCED_MOTION = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const state = {
    items: new Map(),
    order: [],
    checked: new Set(),
    selectedId: null,
    filter: "all",
    search: "",
    tagTab: "before",
    previewSide: "before",
    fullDetailsOpen: false,
    drawerOpen: false,
    activeJob: null,
    pollTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  // --- Interruptible velocity-aware spring solver (zero deps) ---
  function createSpring({ value = 0, damping = 0.8, response = 0.3, onUpdate, onRest }) {
    let pos = value;
    let vel = 0;
    let target = value;
    let raf = 0;
    let last = 0;

    function tick(now) {
      let rem = Math.min(0.05, Math.max(0.001, (now - last) / 1000));
      last = now;
      const omega = (2 * Math.PI) / response;
      const k = omega * omega;
      const c = 2 * damping * omega;
      // Substep at <=1/120s so explicit Euler never diverges after dropped frames.
      while (rem > 0) {
        const step = Math.min(rem, 1 / 120);
        const acc = k * (target - pos) - c * vel;
        vel += acc * step;
        pos += vel * step;
        rem -= step;
      }
      onUpdate(pos);
      if (Math.abs(target - pos) < 0.0015 && Math.abs(vel) < 0.01) {
        pos = target;
        vel = 0;
        onUpdate(pos);
        raf = 0;
        if (onRest) onRest(pos);
        return;
      }
      raf = requestAnimationFrame(tick);
    }

    return {
      get value() { return pos; },
      get velocity() { return vel; },
      stop() {
        if (raf) cancelAnimationFrame(raf);
        raf = 0;
      },
      set(next) {
        this.stop();
        pos = next;
        target = next;
        vel = 0;
        onUpdate(pos);
      },
      to(next, { initialVelocity, damping: d, response: r } = {}) {
        if (typeof d === "number") damping = d;
        if (typeof r === "number") response = r;
        target = next;
        if (typeof initialVelocity === "number") vel = initialVelocity;
        if (REDUCED_MOTION) {
          this.set(next);
          if (onRest) onRest(next);
          return;
        }
        if (!raf) {
          last = performance.now();
          raf = requestAnimationFrame(tick);
        }
      },
    };
  }

  // Exponential decay momentum projection + Apple-style rubber-banding
  const project = (v, decel = 0.998) => (v / 1000) * decel / (1 - decel);
  const rubberBand = (offset, dim, c = 0.55) => (offset * dim * c) / (dim + c * Math.abs(offset));

  // Drawer spring: 0 = open, 1 = closed offscreen right
  const drawerEl = $("drawerSheet");
  const scrimEl = $("drawerScrim");
  const drawerSpring = createSpring({
    value: 1,
    damping: 0.85,
    response: 0.32,
    onUpdate(p) {
      const clampedScrim = Math.max(0, Math.min(1, 1 - p));
      const tx = p * 108;
      drawerEl.style.transform = `translate3d(${tx}%, 0, 0)`;
      scrimEl.style.opacity = String(clampedScrim);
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

  drawerEl.inert = true;

  function setDrawerOpen(open, { velocity = 0, bounce = false } = {}) {
    state.drawerOpen = open;
    $("btnToggleMode").setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      scrimEl.classList.remove("hidden");
      drawerEl.classList.add("is-open");
      drawerEl.setAttribute("aria-hidden", "false");
      drawerEl.inert = false;
    }
    drawerSpring.to(open ? 0 : 1, {
      initialVelocity: velocity,
      damping: bounce ? 0.78 : 0.96,
      response: open ? 0.34 : 0.28,
    });
  }

  // 1:1 Pointer Event drag-to-dismiss on drawer with pointer capture, ~10px hysteresis, velocity handoff
  let drag = null;
  drawerEl.addEventListener("pointerdown", (e) => {
    if (!state.drawerOpen) return;
    if (e.target.closest("input, select, textarea, button, video, a, .tag-table-wrap")) return;
    if (!e.target.closest("#drawerHandle") && e.clientX > drawerEl.getBoundingClientRect().left + 36) return;
    drag = {
      id: e.pointerId,
      startX: e.clientX,
      grabOffset: drawerSpring.value * (drawerEl.offsetWidth || 480),
      lastX: e.clientX,
      lastT: performance.now(),
      vx: 0,
      locked: false,
      width: drawerEl.offsetWidth || 480,
    };
    drawerEl.setPointerCapture(e.pointerId);
  });

  drawerEl.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.startX;
    if (!drag.locked) {
      if (Math.abs(dx) < 10) return;
      drag.locked = true;
      drawerSpring.stop();
    }
    const now = performance.now();
    const dt = Math.max(1, now - drag.lastT);
    drag.vx = 0.7 * ((e.clientX - drag.lastX) / dt) + 0.3 * drag.vx;
    drag.lastX = e.clientX;
    drag.lastT = now;

    const rawPx = drag.grabOffset + dx;
    const dispPx = rawPx < 0 ? rubberBand(rawPx, drag.width * 0.45) : rawPx;
    drawerSpring.set(dispPx / drag.width);
  });

  function endDrawerDrag(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag;
    drag = null;
    try { drawerEl.releasePointerCapture(e.pointerId); } catch {}
    if (!d.locked) return;
    const pxPerSec = d.vx * 1000;
    const projectedNorm = (drawerSpring.value * d.width + project(pxPerSec, 0.996)) / d.width;
    const shouldClose = projectedNorm > 0.38;
    const normVel = pxPerSec / d.width;
    setDrawerOpen(!shouldClose, { velocity: normVel, bounce: Math.abs(pxPerSec) > 350 });
  }
  drawerEl.addEventListener("pointerup", endDrawerDrag);
  drawerEl.addEventListener("pointercancel", endDrawerDrag);

  // Instant pointer-down press feedback (not waiting for click/release)
  document.addEventListener("pointerdown", (e) => {
    const target = e.target.closest(".btn, .pill-btn, .chip, .icon-btn, .full-toggle, .file-row");
    if (!target || target.disabled) return;
    target.classList.add("is-pressed");
    const clear = () => {
      target.classList.remove("is-pressed");
      window.removeEventListener("pointerup", clear);
      window.removeEventListener("pointercancel", clear);
      target.removeEventListener("pointerleave", clear);
    };
    window.addEventListener("pointerup", clear, { once: true });
    window.addEventListener("pointercancel", clear, { once: true });
    target.addEventListener("pointerleave", clear, { once: true });
  });

  // --- Helpers & API ---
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
    showToast._t = setTimeout(() => el.classList.add("hidden"), 5500);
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

  function allItems() {
    return state.order.map((id) => state.items.get(id)).filter(Boolean);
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
    return allItems().filter((it) => {
      if (state.filter === "ai" && !(it.ai_count > 0)) return false;
      if (state.filter === "image" && it.media_kind !== "image") return false;
      if (state.filter === "video" && it.media_kind !== "video") return false;
      if (state.filter === "issues" && !["error", "unsupported", "needs_exiftool"].includes(it.status)) return false;
      if (q && !(it._searchText || computeSearchText(it)).includes(q)) return false;
      return true;
    });
  }

  function makeBadge(text, clsSuffix) {
    return el("span", { class: `badge badge-${clsSuffix || "other"}`, text });
  }

  function updateSummaryAndChrome() {
    const items = allItems();
    const hasFiles = items.length > 0;
    $("dropzone").classList.toggle("compact", hasFiles);
    $("heroTitle").textContent = hasFiles ? "Drop more images or videos" : "Drop images or videos";
    $("queueSection").classList.toggle("hidden", !hasFiles);
    $("actionDock").classList.toggle("hidden", !hasFiles && !state.activeJob);

    const totalTags = items.reduce((s, it) => s + (it.before_count || 0), 0);
    const totalAi = items.reduce((s, it) => s + (it.ai_count || 0), 0);
    const cleaned = items.filter((it) => it.status === "cleaned" || it.status === "already_clean").length;

    $("statFiles").textContent = String(items.length);
    $("statTags").textContent = String(totalTags);
    $("statAi").textContent = String(totalAi);
    $("statCleaned").textContent = String(cleaned);

    const mini = $("miniStats");
    mini.classList.toggle("hidden", !hasFiles);
    mini.textContent = totalAi > 0 ? `${items.length} · ${totalAi} AI` : `${items.length} ${items.length === 1 ? "file" : "files"}`;

    const selCount = items.filter((it) => state.checked.has(it.id)).length;
    const running = state.activeJob && (state.activeJob.status === "running" || state.activeJob.status === "queued");
    $("queueHeading").textContent = `${items.length} ${items.length === 1 ? "file" : "files"}`;
    $("dockSummary").textContent = totalTags > 0 ? `${selCount} selected · ${totalTags} tags found` : `${selCount} selected`;
    $("btnClean").textContent = `Clean ${selCount}`;
    $("btnClean").disabled = selCount === 0 || running;
  }

  function buildInlineDetails(it) {
    const box = el("div", { class: "inline-details" });

    // Minimal summary strip directly under the selected file
    const thumbUrl = it.cleaned_preview_url || it.preview_url;
    const infoChildren = [];
    if (thumbUrl && it.media_kind === "image") {
      infoChildren.push(el("img", { class: "mini-thumb", src: thumbUrl, alt: it.name }));
    }

    const chips = [makeBadge(it.status.replace("_", " "), it.status)];
    const sizeText = it.bytes_after != null ? `${fmtBytes(it.bytes_before)} -> ${fmtBytes(it.bytes_after)}` : fmtBytes(it.bytes_before);
    chips.push(el("span", { text: sizeText }));
    chips.push(el("span", { text: `${(it.before_tags || []).length} tags` }));
    if (it.ai_count > 0) chips.push(makeBadge(`${it.ai_count} AI`, "c2pa"));
    if ((it.removed_tags || []).length > 0) chips.push(el("span", { text: `${it.removed_tags.length} removed` }));

    const sumCol = el("div", { class: "mini-summary" }, [el("div", { class: "mini-chips" }, chips)]);
    if (it.output_path && it.source === "local") {
      sumCol.appendChild(el("span", { class: "mono truncate", title: it.output_path, text: `Saved: ${it.output_path}` }));
    }
    infoChildren.push(sumCol);

    const toggleBtn = el("button", {
      type: "button",
      class: "full-toggle",
      "aria-expanded": state.fullDetailsOpen ? "true" : "false",
      text: state.fullDetailsOpen ? "Hide full details ▲" : "Full details ▼",
      onclick: (ev) => {
        ev.stopPropagation();
        state.fullDetailsOpen = !state.fullDetailsOpen;
        renderQueue();
      },
    });

    const rightActs = [];
    if (it.download_url) {
      rightActs.push(
        el("a", {
          class: "btn btn-primary btn-sm",
          href: it.download_url,
          text: "Download",
          onclick: (ev) => ev.stopPropagation(),
        })
      );
    }
    rightActs.push(toggleBtn);

    box.appendChild(
      el("div", { class: "mini-details-bar" }, [
        el("div", { class: "mini-details-info" }, infoChildren),
        el("div", { class: "mini-actions" }, rightActs),
      ])
    );

    const notes = [...(it.warnings || [])];
    if (it.error) notes.unshift(`Error: ${it.error}`);
    if (notes.length) {
      const warn = el("div", { class: "warnings-box" });
      notes.forEach((n) => warn.appendChild(el("div", { text: `! ${n}` })));
      box.appendChild(warn);
    }

    if (!state.fullDetailsOpen) return box;

    // Expanded full details dropdown: preview toggle + full tag table
    const full = el("div", { class: "full-details-body" });
    const previewCard = el("div", { class: "preview-card" });
    if (it.cleaned_preview_url) {
      const tb = el("div", { class: "preview-toolbar" }, [
        el("button", {
          type: "button",
          class: `chip${state.previewSide === "before" ? " active" : ""}`,
          text: "Original",
          onclick: () => { state.previewSide = "before"; renderQueue(); },
        }),
        el("button", {
          type: "button",
          class: `chip${state.previewSide === "after" ? " active" : ""}`,
          text: "Cleaned",
          onclick: () => { state.previewSide = "after"; renderQueue(); },
        }),
      ]);
      previewCard.appendChild(tb);
    } else {
      state.previewSide = "before";
    }

    const pUrl = state.previewSide === "after" && it.cleaned_preview_url ? it.cleaned_preview_url : it.preview_url;
    const stage = el("div", { class: "preview-stage" });
    if (pUrl && it.media_kind === "image") {
      stage.appendChild(el("img", { src: pUrl, alt: it.name }));
    } else if (pUrl && it.media_kind === "video") {
      stage.appendChild(el("video", { src: pUrl, controls: true, preload: "metadata" }));
    } else {
      stage.appendChild(el("span", { class: "muted", text: "No preview available." }));
    }
    previewCard.appendChild(stage);
    full.appendChild(previewCard);

    const tbody = el("tbody");
    function fillTagTable() {
      tbody.textContent = "";
      const rows =
        state.tagTab === "removed" ? (it.removed_tags || [])
          : state.tagTab === "remaining" ? (it.remaining_tags || [])
          : (it.before_tags || []);
      if (!rows.length) {
        tbody.appendChild(el("tr", {}, [el("td", { colspan: 4, class: "muted", text: "No tags." })]));
        return;
      }
      for (const t of rows) {
        tbody.appendChild(
          el("tr", {}, [
            el("td", {}, [makeBadge(t.category, t.category)]),
            el("td", { class: "mono", title: t.location, text: t.key }),
            el("td", { class: "mono", text: t.value_preview }),
            el("td", { text: t.removable ? "remove" : "keep" }),
          ])
        );
      }
    }

    const tabBtns = [];
    const tabs = el("div", { class: "tag-tabs" }, [
      ["before", `Before (${(it.before_tags || []).length})`],
      ["removed", `Removed (${(it.removed_tags || []).length})`],
      ["remaining", `Remaining (${(it.remaining_tags || []).length})`],
    ].map(([key, label]) => {
      const btn = el("button", {
        type: "button",
        class: `tag-tab${state.tagTab === key ? " active" : ""}`,
        text: label,
        onclick: () => {
          state.tagTab = key;
          tabBtns.forEach((entry) => entry.btn.classList.toggle("active", entry.key === key));
          fillTagTable();
        },
      });
      tabBtns.push({ key, btn });
      return btn;
    }));
    full.appendChild(tabs);
    fillTagTable();
    full.appendChild(
      el("div", { class: "tag-table-wrap" }, [
        el("table", { class: "tag-table" }, [
          el("thead", {}, [
            el("tr", {}, [
              el("th", { text: "Tag" }),
              el("th", { text: "Key" }),
              el("th", { text: "Value" }),
              el("th", { text: "State" }),
            ]),
          ]),
          tbody,
        ]),
      ])
    );

    box.appendChild(full);
    return box;
  }

  function renderQueue() {
    const list = $("queueList");
    list.textContent = "";
    const items = filteredItems();

    if (items.length === 0 && allItems().length > 0) {
      list.appendChild(el("div", { class: "empty-state muted", text: "No files match filter." }));
      updateSummaryAndChrome();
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
          updateSummaryAndChrome();
        },
      });

      const subParts = [el("span", { text: it.detected_format.toUpperCase() })];
      if (it.source === "local") subParts.push(makeBadge("Local", "encoder"));
      if (it.status === "cleaned" || it.status === "already_clean") {
        subParts.push(makeBadge(it.status.replace("_", " "), it.status));
        subParts.push(el("span", { text: `${it.before_count} -> ${it.remaining_removable_count}` }));
      } else if (it.status !== "inspected") {
        subParts.push(makeBadge(it.status.replace("_", " "), it.status));
      } else {
        subParts.push(el("span", { text: `${it.before_count} tags` }));
      }
      if (it.ai_count > 0) subParts.push(makeBadge(`${it.ai_count} AI`, "c2pa"));
      subParts.push(el("span", { text: fmtBytes(it.bytes_after ?? it.bytes_before) }));

      const rowActions = [];
      if (it.download_url) {
        rowActions.push(
          el("a", {
            class: "file-dl",
            href: it.download_url,
            title: "Download cleaned file",
            text: "Download",
            onclick: (ev) => ev.stopPropagation(),
          })
        );
      }
      rowActions.push(
        el("button", {
          type: "button",
          class: "file-remove",
          title: "Remove",
          text: "×",
          onclick: async (ev) => {
            ev.stopPropagation();
            try {
              await api(`/api/items/${it.id}`, { method: "DELETE" });
              state.items.delete(it.id);
              state.checked.delete(it.id);
              state.order = state.order.filter((x) => x !== it.id);
              if (state.selectedId === it.id) {
                state.selectedId = null;
                state.fullDetailsOpen = false;
              }
              if (state.items.size === 0 && !(state.activeJob && (state.activeJob.status === "running" || state.activeJob.status === "queued"))) {
                resetIdleDock();
              }
              renderQueue();
            } catch (err) {
              showToast(err.message);
            }
          },
        })
      );

      const isSelected = state.selectedId === it.id;
      const children = [
        el(
          "div",
          {
            class: "file-row",
            onclick: () => {
              if (isSelected) {
                state.selectedId = null;
                state.fullDetailsOpen = false;
              } else {
                state.selectedId = it.id;
                state.previewSide = it.has_output ? "after" : "before";
                state.fullDetailsOpen = false;
              }
              renderQueue();
            },
          },
          [
            cb,
            el("div", { class: "file-main" }, [
              el("div", { class: "file-name", title: it.name, text: it.name }),
              el("div", { class: "file-sub" }, subParts),
            ]),
            el("div", { class: "file-actions" }, rowActions),
          ]
        ),
      ];
      if (isSelected) children.push(buildInlineDetails(it));

      list.appendChild(el("div", { class: `file-item${isSelected ? " selected" : ""}` }, children));
    }
    updateSummaryAndChrome();
  }

  function addItem(item) {
    item._searchText = computeSearchText(item);
    state.items.set(item.id, item);
    if (!state.order.includes(item.id)) state.order.push(item.id);
    state.checked.add(item.id);
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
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
          headers: { "X-Tag-Remover-Token": TOKEN, "Content-Type": "application/octet-stream" },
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
    }

    fill.classList.remove("active");
    $("uploadLabel").textContent = `Added ${files.length} file(s)`;
    setTimeout(() => box.classList.add("hidden"), 1400);
  }

  async function scanLocal() {
    const path = $("localPath").value.trim();
    if (!path) return showToast("Enter a file or folder path.");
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
      if (!data.count) showToast("No files found at that path.");
      else setDrawerOpen(false);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Scan Path";
    }
  }

  function renderJob(job) {
    state.activeJob = job;
    $("actionDock").classList.remove("hidden");
    const running = job.status === "running" || job.status === "queued";
    $("dockIdle").classList.toggle("hidden", running);
    $("jobPanel").classList.remove("hidden");

    $("jobSpinner").classList.toggle("hidden", !running);
    $("btnCancelJob").classList.toggle("hidden", !running);
    $("jobStatusText").textContent =
      running ? `Cleaning ${job.completed}/${job.total}`
      : job.status === "cancelled" ? `Cancelled ${job.completed}/${job.total}`
      : `Done (${job.completed}/${job.total})`;
    $("jobCurrentFile").textContent = running ? (job.current_file || "") : "";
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
      dls.appendChild(el("a", { class: "btn btn-primary btn-sm", href: job.zip_url, text: "Download ZIP" }));
    }
    if (!running && job.report_url) {
      dls.appendChild(el("a", { class: "btn btn-ghost-glass btn-sm", href: job.report_url, text: "Report" }));
    }

    const outDirEl = $("jobOutDir");
    if (job.source_mode === "local" && job.output_dir) {
      outDirEl.textContent = `Saved to: ${job.output_dir}`;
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
        if (f.id === state.selectedId && existing.status !== f.status) selectedChanged = true;
        existing.status = f.status;
        if (f.error) existing.error = f.error;
      }
    }
    // Avoid resetting an open inline <video> on every poll tick while running.
    if (!running || selectedChanged || !(state.selectedId && state.fullDetailsOpen)) {
      renderQueue();
    } else {
      updateSummaryAndChrome();
    }
  }

  async function pollJob(jobId) {
    clearTimeout(state.pollTimer);
    try {
      const job = await api(`/api/jobs/${jobId}`);
      renderJob(job);
      if (job.status === "running" || job.status === "queued") {
        state.pollTimer = setTimeout(() => pollJob(jobId), 220);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  async function startClean() {
    const selected = allItems().filter((it) => state.checked.has(it.id));
    if (!selected.length) return;
    const sources = new Set(selected.map((it) => it.source));
    if (sources.size > 1) {
      showToast("Clean uploaded files and local-folder files separately.");
      return;
    }
    const source = selected[0].source;
    try {
      const job = await api("/api/clean", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          item_ids: selected.map((it) => it.id),
          ai_only: $("optMode").value === "ai",
          strip_color_profile: !$("optKeepColor").checked,
          strip_sei: $("optStripSei").checked,
          drop_subtitles: $("optDropSubs").checked,
          faststart: $("optFaststart").checked,
          recursive: $("optRecursive").checked,
          output_dir: source === "local" ? ($("localOutputDir").value.trim() || null) : null,
          jobs: Number($("optJobs").value) || 2,
        }),
      });
      renderJob(job);
      pollJob(job.job_id);
    } catch (err) {
      showToast(err.message);
    }
  }

  // --- Wire events ---
  $("btnToggleMode").addEventListener("click", () => setDrawerOpen(!state.drawerOpen));
  $("btnOpenLocalPath").addEventListener("click", () => setDrawerOpen(true));
  $("btnCloseDrawer").addEventListener("click", () => setDrawerOpen(false));
  scrimEl.addEventListener("click", () => setDrawerOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.drawerOpen) setDrawerOpen(false); });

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

  $("btnToggleFilters").addEventListener("click", () => $("queueFilters").classList.toggle("hidden"));
  $("btnSelectAll").addEventListener("click", () => { allItems().forEach((it) => state.checked.add(it.id)); renderQueue(); });
  $("btnSelectNone").addEventListener("click", () => { state.checked.clear(); renderQueue(); });
  function resetIdleDock() {
    state.activeJob = null;
    clearTimeout(state.pollTimer);
    $("jobPanel").classList.add("hidden");
    $("dockIdle").classList.remove("hidden");
  }

  $("btnClear").addEventListener("click", async () => {
    try {
      await api("/api/items/clear", { method: "POST" });
      state.items.clear();
      state.checked.clear();
      state.order = [];
      state.selectedId = null;
      state.fullDetailsOpen = false;
      resetIdleDock();
      renderQueue();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btnClean").addEventListener("click", startClean);
  $("btnCancelJob").addEventListener("click", async () => {
    if (!state.activeJob) return;
    try { await api(`/api/jobs/${state.activeJob.job_id}/cancel`, { method: "POST" }); } catch (err) { showToast(err.message); }
  });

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
