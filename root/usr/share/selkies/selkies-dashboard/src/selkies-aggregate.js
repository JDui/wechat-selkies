// The remote desktop owns the active mode. Only native, server-issued row
// identities are actionable. Search stays local to this browser tab.
(function () {
  "use strict";

  const apps = { wechat: "微信", qq: "QQ" };
  const paths = {
    search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2.2 5.3L21 21",
    pin: "M6 3h12l-2 3v5l3 3v1H5v-1l3-3V6ZM12 15v7",
    refresh: "M20 7v5h-5M4 17v-5h5M4.6 8a8.25 8.25 0 0 1 14-1.5L20 9m-16 6 1.4 2.5A8.25 8.25 0 0 0 19.4 16",
    enter: "M10 8V5a2 2 0 0 1 2-2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-3 M3 9a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v11H3Z M7 8v12",
    mail: "M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z M3 7l8 6a1.7 1.7 0 0 0 2 0l8-6",
    next: "m5 6 7 7 7-7M5 12l7 7 7-7",
    copy: "M9 9h12v12H9ZM5 15H3V3h12v2",
    chat: "M3 4h18v13H9l-6 4ZM7 9h10M7 13h6",
    settings: "M9 4l.8-2h4.4l.8 2 1.8 1 2.3-.3 2.1 3.7-1.4 1.9v3.4l1.4 1.9-2.1 3.7-2.3-.3-1.8 1-.8 2H9.8L9 20l-1.8-1-2.3.3-2.1-3.7 1.4-1.9v-3.4L2.8 8.4l2.1-3.7 2.3.3Z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
    fold: "M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM9 3v18m7-12-3 3 3 3",
    expand: "M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM9 3v18m4-12 3 3-3 3"
  };
  const errors = {
    conversation_gone: "会话已变化，请刷新后重新选择",
    ambiguous: "无法区分同名会话，请点微信或 QQ 在原生列表中确认",
    open_failed: "未确认切换，正在重新同步会话",
    locate_failed: "暂时没找到这条会话，可以点上方的微信或 QQ 在原生列表中打开",
    interrupted: "已停止查找，可重新点选会话或打开微信、QQ 原生列表",
    not_ready: "正在同步会话，请稍后重试",
    not_enabled: "已返回桌面，请重新进入聚合模式",
    window_unavailable: "未找到主窗口，请先启动应用",
    already_running: "应用正在运行，请从桌面恢复主窗口",
    focus_failed: "未能切换窗口，请先处理应用弹窗",
    launch_failed: "启动失败，请在桌面检查应用",
    x11_unavailable: "桌面暂时不可用，请稍后重试",
    layout_failed: "未能调整布局，请稍后重试",
    restore_failed: "桌面布局未能恢复，请重试返回桌面"
  };
  const sourceLabels = {
    absent: "启动", starting: "启动中", loading: "同步中", partial: "部分会话",
    no_list: "打开会话页", unavailable: "未读取", timeout: "超时"
  };
  const svg = name => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + paths[name] + '"/></svg>';
  const button = (action, label, content) =>
    '<button type="button" data-aggregate-action="' + action + '" aria-label="' + label +
    '" title="' + label + '">' + content + '</button>';

  let hooks, shell, rail, backdrop, modeButton, search, list, empty, scroll, stack, body, resume, edgePlate;
  let frame, sweep, menu, menuTarget;
  let state = { enabled: false, active: "other", available: [], launching: [], revision: -1 };
  let visible = false, drawer = false, busy = false, queued = null;
  let navigation = null, openingId = "", pendingAction = "";
  let needPictures = false;
  let railGeometry = "", listRevision = -1, observedSurface, resizeObserver;
  let unread = { wechat: false, qq: false };
  let indexedUnread = new Set(), quietUnread = new Set();
  let dragging = false, deferredSnapshot = null;
  let revealTimer, coveredAt = 0, edgeMotion;
  let returnPosition = null;
  const rows = new Map();
  let renderedOrder = [];
  let selectedId = "";
  const iconRetries = new Map();
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const moving = new Map();
  const ease = "cubic-bezier(.2,.76,.22,1)";

  // Animate the local presentation only. Never sample the stream, resize
  // the remote client per frame, or defer an input until an effect finishes.
  function glide(node, frames, duration, easing = ease) {
    if (typeof node?.animate !== "function" || document.hidden || reduceMotion?.matches) return;
    moving.get(node)?.cancel();
    const motion = node.animate(frames, { duration, easing });
    moving.set(node, motion);
    motion.onfinish = motion.oncancel = () => {
      if (moving.get(node) === motion) moving.delete(node);
    };
  }

  function endMotion() {
    for (const motion of moving.values()) motion.cancel();
    moving.clear();
    clearTimeout(revealTimer);
    if (sweep) reveal();
  }
  reduceMotion?.addEventListener?.("change", endMotion);

  function sweepChat(app) {
    if (!app || frame.hidden || document.hidden || reduceMotion?.matches) return;
    clearTimeout(revealTimer);
    sweep.dataset.app = app;
    coveredAt = performance.now();
    // Crossfade tint layers on rapid switches without rewinding the reflection.
    if (!sweep.dataset.cover) {
      sweep.dataset.cover = "1";
      const shine = sweep.firstElementChild;
      if (!moving.has(shine)) glide(shine, [
        { transform: "translate3d(-104%,0,0)" },
        { transform: "translate3d(104%,0,0)" }
      ], 485, "cubic-bezier(.32,.02,.22,1)");
    }
    revealTimer = setTimeout(reveal, 720);
  }

  function reveal() {
    delete sweep.dataset.cover;
    coveredAt = 0;
  }

  function finishSweep() {
    if (!coveredAt) return;
    clearTimeout(revealTimer);
    revealTimer = setTimeout(reveal, Math.max(55, 172 - (performance.now() - coveredAt)));
  }

  function paintedWidth(box) {
    const progress = edgeMotion?.effect.getComputedTiming().progress;
    return progress == null ? box.width : edgeMotion.start + progress * (edgeMotion.end - edgeMotion.start);
  }

  // The rail itself is always the confirmed width. In particular, the
  // browser's drop target and the mask over native lists never interpolate.
  function moveRail(previous, overlay, folded) {
    if (!previous || document.hidden || reduceMotion?.matches || !stack.animate) return;
    moving.get(edgePlate)?.cancel();
    moving.get(stack)?.cancel();
    moving.get(list)?.cancel();
    const next = stack.getBoundingClientRect();
    if (!next.width || !previous.box.width) return;
    const delta = next.width - previous.width;
    if (!folded) {
      const top = Math.max(0, previous.box.top - next.top);
      const bottom = Math.max(0, next.bottom - previous.box.bottom);
      glide(stack, [
        { clipPath: "inset(" + top + "px " + Math.max(0, delta) + "px " + bottom + "px 0 round 0 21px 21px 0)" },
        { clipPath: "inset(0 0px 0 0 round 0 21px 21px 0)" }
      ], 245, "cubic-bezier(.18,.78,.24,1)");
    } else if (delta < 0) {
      // Only a solid, noninteractive backing trails the closing edge. No
      // duplicate controls, chat content, focus targets or old click targets.
      const box = previous.box;
      Object.assign(edgePlate.style, { top: box.top + "px", left: box.left + "px",
        width: previous.width + "px", height: box.height + "px" });
      glide(edgePlate, [
        { opacity: 1, transform: "translate3d(0,0,0)" },
        { opacity: 0, transform: "translate3d(" + delta + "px,0,0)" }
      ], 218);
    }
    edgeMotion = moving.get(folded ? edgePlate : stack);
    if (edgeMotion) Object.assign(edgeMotion, { start: previous.width, end: next.width });
    // Keep avatars in place relative to the scrolling content, even if the
    // settings button moves to a second row. Only one transform per list.
    if (!overlay && previous.listTop) {
      const dy = previous.listTop - list.getBoundingClientRect().top;
      if (dy) glide(list, [{ transform: "translateY(" + dy + "px)" }, { transform: "none" }], 193);
    }
  }

  function label(node, text) {
    node.title = text;
    node.setAttribute("aria-label", text);
  }

  // A reconnect can briefly return the PIN page in place of a local icon.
  // Coalesce retries by platform, even if hundreds of rows were mounted.
  // Never request an external portrait URL or retry a malformed data URI.
  function retryPlatformIcon(event) {
    const image = event.target;
    if (image.tagName !== "IMG" || !image.matches(".aggregate-platform, .aggregate-sources img")) return;
    const src = image.getAttribute("src");
    const match = /^(?:wechat|qq)-icon\.png(?:\?retry=([123]))?$/.exec(src);
    if (!match) return;
    image.dataset.unavailable = "1";
    const attempt = Number(match[1] || 0);
    if (attempt >= 3 || iconRetries.has(src)) return;
    const timer = window.setTimeout(() => {
      iconRetries.delete(src);
      if (!state.enabled || document.hidden) return;
      for (const icon of rail.querySelectorAll('img[data-unavailable="1"]')) {
        if (icon.getAttribute("src") === src) icon.src = src.split("?")[0] + "?retry=" + (attempt + 1);
      }
    }, [800, 2200, 6000][attempt]);
    iconRetries.set(src, timer);
  }

  function restorePlatformIcons() {
    if (!state.enabled || document.hidden) return;
    // Retry only broken badges on an explicit recovery event. A failed
    // automatic retry must never start a timer loop in a disconnected tab.
    for (const icon of rail.querySelectorAll('img[data-unavailable="1"]')) {
      if (!icon.complete) continue;
      delete icon.dataset.unavailable;
      const src = icon.getAttribute("src")?.replace(/\?retry=[123]$/, "");
      if (!icon.naturalWidth && /^(wechat|qq)-icon\.png$/.test(src)) icon.src = src;
    }
  }

  function createRow(item) {
    const node = document.createElement("button");
    node.type = "button";
    node.dataset.aggregateAction = "open";
    node.dataset.conversation = item.id;
    node.className = "aggregate-chat";
    node.innerHTML =
      '<span class="aggregate-avatar" aria-hidden="true"><span class="aggregate-initial"></span>' +
      '<img class="aggregate-portrait" alt="" draggable="false" hidden>' +
      '<img class="aggregate-platform" alt="" draggable="false">' +
      '<span class="aggregate-pin" hidden>' + svg("pin") + '</span></span>' +
      '<span class="aggregate-caption">' +
      '<span class="aggregate-line"><span class="aggregate-chat-title" dir="auto"></span>' +
      '<span class="aggregate-time"></span></span>' +
      '<span class="aggregate-line"><span class="aggregate-preview" dir="auto"></span>' +
      '<span class="aggregate-muted" hidden>免打扰</span></span></span>' +
      '<span class="aggregate-unread" hidden></span>';
    return node;
  }

  // Keep one decoded image on screen until the replacement is usable. A
  // failed or out-of-order decode cannot erase a more recent portrait.
  const pendingPortraits = new WeakMap();
  function updatePortrait(node, item, last, fallback) {
    const portrait = node.querySelector(".aggregate-portrait");
    const same = last && last.id === item.id && last.app === item.app && last.title === item.title;
    const src = item.avatar;
    if (!same || src === null) {
      pendingPortraits.delete(node);
      portrait.removeAttribute("src");
      portrait.hidden = true;
      fallback.hidden = false;
    }
    if (src === undefined || src === null) return;
    if (pendingPortraits.get(node)?.src === src) return;
    pendingPortraits.delete(node);
    if (portrait.getAttribute("src") === src || typeof src !== "string" ||
        !/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/i.test(src)) return;
    const next = new Image();
    next.alt = "";
    next.draggable = false;
    next.className = "aggregate-portrait";
    pendingPortraits.set(node, next);
    next.onload = next.onerror = () => {
      if (pendingPortraits.get(node) !== next) return;
      pendingPortraits.delete(node);
      next.onload = next.onerror = null;
      if (next.naturalWidth && next.naturalHeight) {
        fallback.hidden = true;
        const initial = portrait.hidden;
        portrait.replaceWith(next);
        if (initial && listRevision > 0) glide(next, [{ opacity: .56 }, { opacity: 1 }], 155);
      }
    };
    next.src = src;
  }

  // Highlight client markers and explicit actions, not arbitrary mentions
  // of a name or words like 红包 in ordinary message text.
  const important = new RegExp([
    /[\[【](?:有人\s*)?[@＠]\s*了?\s*(?:我|你|所有人|全体成员)[\]】]/,
    /有人\s*[@＠]\s*了?\s*[我你]|[@＠](?:所有人|全体成员)/,
    /[\[【](?:(?:微信|QQ|群|专属|拼手气|口令)?红包|(?:有新|新)?群公告|有新公告)[\]】]/,
    /(?:(?:有人发|发来|发送)了?|发了)(?:一个|个|一份)?(?:微信|QQ|专属|拼手气|口令)?红包/,
    /(?:发布|更新)了?(?:一条)?(?:新的?)?群公告|有新的?群公告/
  ].map(pattern => pattern.source).join("|"), "gi");
  function renderPreview(node, text) {
    node.replaceChildren();
    let offset = 0;
    for (const match of text.matchAll(important)) {
      const mark = document.createElement("strong");
      mark.textContent = match[0];
      node.append(text.slice(offset, match.index), mark);
      offset = match.index + match[0].length;
    }
    node.append(text.slice(offset));
  }

  function updateRow(node, item, last) {
    const platform = apps[item.app];
    const count = Math.max(0, Number(item.unread) || 0);
    const muted = Boolean(item.muted);
    label(node, [platform, item.title, item.pinned ? "置顶" : "", count ? count + " 条未读" : "", muted ? "免打扰" : "",
      item.supplemental ? "自动补读的会话，打开时需在原生列表中定位" : ""]
      .filter(Boolean).join(" · "));
    node.dataset.app = item.app;
    node.dataset.pinned = item.pinned ? "1" : "0";
    node.querySelector(".aggregate-pin").hidden = !item.pinned;
    node.dataset.muted = muted ? "1" : "0";
    node.dataset.supplemental = item.supplemental ? "1" : "0";
    const initial = Array.from(item.title.trim())[0] || platform[0];
    const fallback = node.querySelector(".aggregate-initial");
    fallback.textContent = initial;
    node.querySelector(".aggregate-avatar").dataset.tone = initial.codePointAt(0) % 6;
    const icon = node.querySelector(".aggregate-platform");
    if (!last || item.app !== last.app) icon.src = item.app + "-icon.png";
    updatePortrait(node, item, last, fallback);
    node.querySelector(".aggregate-chat-title").textContent = item.title;
    node.querySelector(".aggregate-time").textContent = item.time || "";
    if (!last || item.preview !== last.preview) renderPreview(node.querySelector(".aggregate-preview"), item.preview || "");
    node.querySelector(".aggregate-muted").hidden = !muted || count > 0;
    const badge = node.querySelector(".aggregate-unread");
    badge.hidden = !count;
    badge.textContent = count > 99 ? "99+" : count || "";
  }

  function sourceStatus(app) {
    if (state.launching.includes(app)) return "starting";
    if (!state.available.includes(app)) return "absent";
    return state.sources?.[app] || "loading";
  }

  function renderSource(app) {
    const node = rail.querySelector('[data-aggregate-action="' + app + '"]');
    const status = sourceStatus(app);
    const available = status !== "absent" && status !== "starting";
    const coverage = state.coverage?.[app];
    const kind = available && coverage ? coverage.kind : status;
    const read = Number.isSafeInteger(coverage?.read) ? coverage.read : 0;
    const total = Number.isSafeInteger(coverage?.total) ? coverage.total : null;
    // Older bridges can only focus their main window. Never invent a total
    // from the number of rendered rows or describe a source as exhaustive.
    node.hidden = !state.coverage && status === "ready";
    node.disabled = status === "starting";
    node.dataset.app = app;
    node.dataset.status = status;
    node.dataset.coverage = kind;
    node.dataset.unread = unread[app] ? "1" : "0";
    node.dataset.quiet = quietUnread.has(app) ? "1" : "0";
    let text = sourceLabels[kind] || sourceLabels.unavailable;
    let detail = text;
    const unverified = available && (kind === "unavailable" || status === "unavailable" || status === "no_list" ||
      status === "timeout" || status === "empty" || (coverage && kind !== "loading" && read === 0));
    node.dataset.needsNative = unverified ? "1" : "0";
    if (unverified) {
      text = status === "timeout" ? "已超时" : "未同步";
      detail = status === "no_list" ? "请登录或切到会话页" :
        status === "timeout" ? "会话读取超时" : "暂未同步到会话";
      if (total && total > 0) detail += "，客户端列表声明 " + total + " 项";
    } else if (coverage && (kind === "reported" || kind === "unknown" || kind === "partial")) {
      // Chromium may synthesize setsize from visible children alone.
      // A matching total is not evidence of a complete conversation list.
      const gap = kind === "partial" && total !== null && total > read;
      text = gap ? read + "/" + total : read + " 项";
      if (kind === "partial" && !gap) text = read + " · 部分";
      detail = "当前列表可读 " + read + " 项";
      if (gap) detail += "，客户端列表声明 " + total + " 项";
      if (kind === "unknown") detail += "，总数未知";
      detail += kind === "partial" ? "，部分会话未同步" : "，可能还有其他会话";
    }
    const found = Number.isSafeInteger(coverage?.found) && coverage.found >= 0 ?
      "，已核对 " + coverage.found + " 项" : "";
    const backfill = available ? coverage?.backfill : "";
    if (backfill === "running") detail += " · 正在自动补读" + found;
    if (backfill === "supplemented") detail += " · 已自动补读原生列表中的其他会话" + found;
    if (backfill === "partial") detail += " · 自动补读尚未完成" + found;
    if (backfill === "paused") detail += " · 自动补读已暂停" + found;
    if (backfill === "unsupported") detail += " · 当前列表不支持自动补读";
    // Background progress belongs in the tooltip, never in a live region
    // or a changing counter that draws attention away from the active chat.
    const count = node.querySelector("small");
    const holdCount = !unverified && backfill === "running" && /^\d/.test(count.textContent);
    if (!holdCount && count.textContent !== text) count.textContent = text;
    const action = available ? (state.coverage ? "点击打开原生会话列表" : "点击切换到客户端") : "";
    label(node, [apps[app], detail, action].filter(Boolean).join(" · "));
  }

  function filterRows() {
    // A folded rail has no search field. Show all avatars until re-expanded.
    const query = rail.dataset.folded === "1" ? "" : search.value.trim().toLowerCase();
    let matches = 0;
    for (const { node, text } of rows.values()) {
      const hidden = Boolean(query && !text.includes(query));
      if (node.hidden !== hidden) node.hidden = hidden;
      if (!hidden) matches++;
    }
    const sources = Object.keys(apps).map(sourceStatus);
    empty.hidden = matches !== 0;
    const inClient = state.coverage ? "点击上方微信或 QQ，打开原生会话列表。" : "请打开客户端的会话页。";
    const message = matches ? "" : query ? "已同步的会话中没有匹配项。" + inClient :
      sources.some(s => s === "loading" || s === "starting") ? "正在同步会话…" :
      sources.every(s => s === "absent") ? "启动微信或 QQ 后即可同步会话。" :
      "暂未同步到会话。" + inClient;
    if (empty.textContent !== message) empty.textContent = message;
  }

  // Keep the first visible row at its pixel offset when a batch is merged.
  // Record a couple of neighbours in case that row was removed or recycled.
  // An unscrolled list should instead show new arrivals at the top.
  function captureAnchor() {
    if (!scroll.scrollTop || !scroll.clientHeight) return [];
    const top = scroll.getBoundingClientRect().top;
    return Array.from(visibleRows(3), ([node, rect]) => ({ node, offset: rect.top - top }));
  }

  // Measure only the visible slice, even with thousands of indexed rows.
  function visibleRows(limit = 64) {
    const result = new Map();
    if (!scroll?.clientHeight || rail.hidden) return result;
    const box = scroll.getBoundingClientRect();
    const buttons = list.querySelectorAll("button:not([hidden])");
    let low = 0, high = buttons.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      if (buttons[mid].getBoundingClientRect().bottom <= box.top) low = mid + 1;
      else high = mid;
    }
    for (let i = low; i < buttons.length && result.size < limit; i++) {
      const rect = buttons[i].getBoundingClientRect();
      if (rect.top >= box.bottom) break;
      result.set(buttons[i], rect);
    }
    return result;
  }

  function animateOrder(previous) {
    if (!previous?.size) return;
    for (const [button, rect] of visibleRows()) {
      const dy = previous.get(button)?.top - rect.top;
      if (Math.abs(dy) > .5 && Math.abs(dy) < 260) {
        glide(button, [{ transform: "translate3d(0," + dy + "px,0)" },
          { transform: "translate3d(0,0,0)" }], 225);
      } else if (!previous.has(button)) {
        glide(button, [{ opacity: .58 }, { opacity: 1 }], 174);
      }
    }
  }

  function restoreAnchor(anchor) {
    const entry = anchor.find(({ node }) => node.isConnected && !node.hidden);
    if (!entry || !scroll.clientHeight) return;
    const offset = entry.node.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
    if (Math.abs(offset - entry.offset) > 0.5) scroll.scrollTop += offset - entry.offset;
  }

  function renderChats() {
    if (listRevision === state.revision) return;
    listRevision = state.revision;
    const entries = state.enabled ? state.conversations || [] : [];
    const reordered = entries.length !== renderedOrder.length ||
      entries.some((item, i) => item.id !== renderedOrder[i]);
    const prior = reordered && renderedOrder.length && !document.hidden && !dragging &&
      !reduceMotion?.matches && !returnPosition ? visibleRows() : null;
    if (prior) for (const button of prior.keys()) moving.get(button)?.cancel();
    const ids = reordered ? new Set(entries.map(item => item.id)) : null;
    const focused = document.activeElement;
    const fromList = list.contains(focused);
    const anchor = reordered && state.enabled && !returnPosition ? captureAnchor() : [];
    if (reordered) for (const [id, row] of rows) {
      if (!ids.has(id)) {
        row.node.remove();
        rows.delete(id);
      }
    }
    if (reordered) renderedOrder = entries.map(item => item.id);
    if (selectedId && selectedId !== state.active_conversation) {
      rows.get(selectedId)?.node.setAttribute("aria-pressed", "false");
    }
    selectedId = state.active_conversation;
    // Reuse buttons while updates move rows to the top. Focus, pointer
    // targets and the scroll position shouldn't reset on each snapshot.
    let previous = null;
    for (const item of entries) {
      if (!Object.hasOwn(apps, item.app) || !item.id || !item.title) continue;
      let row = rows.get(item.id);
      if (!row) {
        row = { node: createRow(item) };
        rows.set(item.id, row);
      }
      const node = row.node;
      const last = row.item;
      if (!last || ["app", "title", "preview", "time", "unread", "muted", "avatar", "supplemental", "pinned"]
        .some(key => last[key] !== item[key])) {
        updateRow(node, item, last);
        row.item = item;
        row.text = [apps[item.app], item.title, item.preview].join(" ").toLowerCase();
      }
      if (!last || item.id === selectedId) node.setAttribute("aria-pressed", String(item.id === selectedId));
      if (reordered || !last) {
        const before = previous ? previous.nextElementSibling : list.firstElementChild;
        if (node !== before) list.insertBefore(node, before);
      }
      previous = node;
    }
    if (!state.enabled) {
      search.value = "";
      scroll.scrollTop = 0;
    }
    filterRows();
    restoreAnchor(anchor);
    animateOrder(prior);
    if (fromList && document.activeElement !== focused && state.enabled && focused.isConnected && !focused.hidden) {
      focused.focus({ preventScroll: true });
    }
  }

  function positionRail() {
    if (!rail || rail.hidden || state.native) return;
    const surface = document.getElementById("videoCanvas") || document.getElementById("video") ||
      document.getElementById("stream");
    if (resizeObserver && surface && observedSurface !== surface) {
      resizeObserver.disconnect();
      resizeObserver.observe(surface);
      observedSurface = surface;
    }
    const rect = surface && surface.getBoundingClientRect();
    const width = rect && rect.width ? rect.width : window.innerWidth;
    const reserved = Math.round(width * (state.inset || 0));
    // The client may leave enough room only for avatars. Expand locally
    // over the stream in that case; the desktop geometry remains untouched.
    if (reserved >= 188 && window.innerWidth >= 560) drawer = false;
    const edge = reserved < 65 || window.innerWidth < 560;
    const overlay = edge || drawer;
    const compact = !overlay && reserved < 188;
    const oldFolded = rail.dataset.folded;
    const folded = overlay ? !drawer : compact;
    const changing = oldFolded !== undefined && (oldFolded === "1") !== folded;
    const previous = changing && railGeometry && !reduceMotion?.matches && stack.animate ?
      { box: stack.getBoundingClientRect(), listTop: list.getBoundingClientRect().top } : null;
    if (previous) previous.width = paintedWidth(previous.box);
    rail.dataset.overlay = overlay ? "1" : "0";
    rail.dataset.edge = edge ? "1" : "0";
    rail.dataset.folded = folded ? "1" : "0";
    backdrop.hidden = !drawer;
    rail.style.setProperty("--rail-width", overlay ? "min(300px, 100vw - 36px)" : reserved + "px");
    rail.style.setProperty("--rail-left", (edge ? 0 : Math.max(0, rect?.left || 0)) + "px");
    // This is a visual cutout only. Neither the canvas nor Selkies' input
    // overlay is transformed. Never cover a viewer, dialog or sign-in page.
    frame.hidden = !Object.hasOwn(apps, state.active) || !sourceHasChats(state.active);
    if (!frame.hidden) {
      const offset = edge ? 0 : reserved;
      Object.assign(frame.style, {
        left: ((rect?.left || 0) + offset) + "px",
        top: (rect?.top || 0) + "px",
        width: Math.max(0, width - offset) + "px",
        height: (rect?.height || window.innerHeight) + "px"
      });
    }
    const fold = rail.querySelector('[data-aggregate-action="fold"]');
    const expand = rail.querySelector('[data-aggregate-action="expand"]');
    const focused = document.activeElement;
    const movingFocus = oldFolded !== rail.dataset.folded && rail.contains(focused) &&
      (focused === expand || focused === fold || (rail.dataset.folded === "1" && (focused === search || overlay)));
    fold.hidden = rail.dataset.folded === "1";
    expand.hidden = !fold.hidden;
    if (movingFocus) (expand.hidden ? fold : expand).focus({ preventScroll: true });
    if (oldFolded !== rail.dataset.folded) {
      filterRows();
      moveRail(previous, overlay, folded);
    }
    const geometry = [reserved, rail.dataset.folded, rail.dataset.overlay, width, rect?.left].join("/");
    if (geometry !== railGeometry) {
      railGeometry = geometry;
      window.dispatchEvent(new Event("selkies-aggregate-geometry"));
    }
  }

  function sourceHasChats(app) {
    return state.coverage?.[app]?.read > 0 || (state.conversations || []).some(item => item.app === app);
  }

  function nextUnread() {
    const entries = state.conversations || [];
    const active = entries.findIndex(item => item.id === state.active_conversation);
    // If the only unread is the selected row (e.g. an unfocused tab),
    // allow explicit activation to acknowledge it instead of looping.
    for (let step = 1; step <= entries.length; step++) {
      const item = entries[(active + step) % entries.length];
      if (item.unread > 0 && !item.muted) return item;
    }
  }

  function render() {
    if (!shell) return;
    const enabled = state.enabled;
    shell.dataset.aggregate = enabled ? "1" : "0";
    // Move the actual dock, including its live stats, clipboard controls and
    // download receiver. Desktop collapse/position preferences stay intact.
    if (enabled && !rail.contains(shell)) {
      rail.querySelector(".aggregate-dock-slot").appendChild(shell);
    } else if (!enabled && rail.contains(shell)) {
      document.body.appendChild(shell);
      railGeometry = "";
      window.dispatchEvent(new Event("selkies-aggregate-geometry"));
    }
    modeButton.hidden = enabled;
    modeButton.disabled = state.revision < 0 || busy;
    rail.hidden = !(visible && enabled);
    rail.setAttribute("aria-busy", String(busy));
    const native = enabled && Object.hasOwn(apps, state.native) ? state.native : "";
    if (native || rail.hidden) {
      frame.hidden = backdrop.hidden = true;
      closeMenu();
    }
    if (native && !rail.dataset.native) {
      // Do not turn a temporary native visit into a folded-rail preference.
      // Preserve the local drawer and filter even across background pulls.
      returnPosition = { top: scroll.scrollTop, stackTop: stack.scrollTop, bodyTop: body.scrollTop,
        app: native, anchor: captureAnchor() };
      const fromKeyboard = rail.contains(document.activeElement) && document.activeElement.matches(":focus-visible");
      rail.dataset.overlay = rail.dataset.folded = "1";
      rail.querySelector('[data-aggregate-action="expand"]').hidden = true;
      stack.hidden = true;
      resume.hidden = false;
      glide(resume, [{ opacity: .35, translate: "-12px 0" }, { opacity: 1, translate: "0 0" }], 175);
      railGeometry = "";
      if (fromKeyboard) resume.focus({ preventScroll: true });
      window.dispatchEvent(new Event("selkies-aggregate-geometry"));
    }
    rail.dataset.native = native;
    if (native) return;
    const restoreFocus = document.activeElement === resume;
    resume.hidden = true;
    stack.hidden = false;
    positionRail();
    renderChats();
    if (menuTarget && !menuTarget.isConnected) closeMenu();
    Object.keys(apps).forEach(renderSource);
    if (returnPosition && (!enabled || visible)) {
      if (enabled) {
        glide(stack, [{ opacity: .6, translate: "-12px 0" }, { opacity: 1, translate: "0 0" }], 185);
        scroll.scrollTop = returnPosition.top;
        stack.scrollTop = returnPosition.stackTop;
        body.scrollTop = returnPosition.bodyTop;
        restoreAnchor(returnPosition.anchor);
        if (restoreFocus) {
          const app = rail.dataset.overlay === "1" && rail.dataset.folded === "1" ? "expand" : returnPosition.app;
          rail.querySelector('[data-aggregate-action="' + app + '"]').focus({ preventScroll: true });
        }
      }
      returnPosition = null;
    }
    renderAlerts();
  }

  function renderAlerts() {
    if (!rail) return;
    const hasUnread = Boolean(unread.wechat || unread.qq || indexedUnread.size);
    rail.querySelector('[data-aggregate-action="next"]').disabled = !hasUnread;
    const expand = rail.querySelector('[data-aggregate-action="expand"]');
    expand.dataset.unread = hasUnread ? "1" : "0";
    expand.dataset.quiet = quietUnread.size ? "1" : "0";
  }

  function sync(next) {
    if (!next || typeof next.enabled !== "boolean" || !Array.isArray(next.available) ||
        !Number.isSafeInteger(next.revision) || next.revision <= state.revision) return;
    // Keep the recipient still under a held drag. Avatar deltas are relative
    // to the last rendered revision until release.
    if (dragging && next.enabled && !next.native && !state.native && state.enabled &&
        state.inset === next.inset) {
      if (!deferredSnapshot || next.revision > deferredSnapshot.revision) deferredSnapshot = next;
      return;
    }
    // A true avatar marker confirms that this exact image has remained
    // current since our request. Use the snapshot even during a native
    // visit, when the rendered DOM deliberately trails the server state.
    let prior;
    for (const item of next.conversations || []) {
      if (item.avatar !== true) continue;
      prior ||= new Map((state.conversations || []).map(row => [row.id, row]));
      const known = prior.get(item.id);
      if (!known || known.app !== item.app || typeof known.avatar !== "string") {
        // Ask for a complete snapshot next poll. Never fill a gap by name.
        needPictures = true;
        return;
      }
      item.avatar = known.avatar;
    }
    needPictures = false;
    const changed = state.revision < 0 || next.enabled !== state.enabled;
    const wasReady = state.revision >= 0;
    if (changed) drawer = false;
    const missing = state.launching.filter(app => next.enabled && !next.available.includes(app) &&
      !(next.launching || []).includes(app));
    state = { ...next, launching: next.launching || [] };
    const alerts = new Set((state.conversations || []).filter(item => item.unread > 0 && !item.muted)
      .map(item => item.app));
    const alertsChanged = changed || Object.keys(apps).some(app => alerts.has(app) !== indexedUnread.has(app));
    indexedUnread = alerts;
    quietUnread = new Set((state.conversations || []).filter(item => item.muted && item.unread > 0)
      .map(item => item.app));
    render();
    if (alertsChanged) hooks?.unreadChanged?.();
    if (changed && next.enabled) restorePlatformIcons();
    if (changed && wasReady && visible) {
      endMotion();
      glide(next.enabled ? stack : shell.querySelector("#selkies-bottom-action-dock"),
        [{ opacity: .35, translate: next.enabled ? "-15px 0" : "0 7px" },
         { opacity: 1, translate: "0 0" }], 197);
    }
    if (changed && hooks) hooks.changed();
    if (missing.length && hooks) hooks.notice("未找到" + apps[missing[0]] + "主窗口，请在桌面检查应用", true);
  }

  // A slow, explicit page search must yield if the user returns to typing
  // or chooses a different destination. Aborting fetch alone leaves a live
  // server-side search that could otherwise steal focus several seconds later.
  function cancelNavigation() {
    if (!navigation || navigation.cancelled) return;
    navigation.cancelled = true;
    window.fetch(hooks.url, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      signal: AbortSignal.timeout(2500),
      body: JSON.stringify({ action: "cancel_open", id: navigation.id })
    }).catch(() => {});
  }

  // Serialize mutations. During a round trip retain only the latest choice,
  // but don't let a trailing interaction override an explicit exit request.
  async function send(command) {
    if (busy) {
      if (pendingAction === "leave" || queued?.action === "leave") return;
      if (command.action === "open" && command.id === openingId && !navigation?.cancelled) {
        if (queued?.action === "open") queued = null;
        return;
      }
      if (navigation && command.id !== navigation.id) cancelNavigation();
      queued = command;
      if (command.action === "leave") {
        render();
        hooks.changed();
      }
      return;
    }
    if (dragging) window.selkiesAggregate.setDragging(false);
    busy = true;
    pendingAction = command.action;
    openingId = command.action === "open" ? command.id : "";
    hooks.before(command.action);
    if (openingId) rail.setAttribute("aria-busy", "true");
    else render();
    const pending = command.action === "open" && rows.get(command.id);
    const destination = pending?.item?.app || command.app;
    const switching = pending && command.id !== state.active_conversation;
    if (pending) pending.node.dataset.opening = "1";
    const locating = pending && (pending.item.supplemental ||
      state.coverage?.[pending.item.app]?.backfill === "running");
    // Off-screen searches may take seconds. Give those exactly one sweep
    // on verified arrival, and start fast transitions with the dispatch.
    const sweepOnArrival = locating || frame.hidden;
    if (switching && !sweepOnArrival) sweepChat(destination);
    if (locating) {
      navigation = { id: command.id, cancelled: false };
      pending.node.setAttribute("aria-busy", "true");
      // A quick jump should keep the original preview in place.
      navigation.timer = window.setTimeout(() => pending.node.dataset.locating = "1", 550);
    }
    try {
      const response = await window.fetch(hooks.url, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest",
          ...(!needPictures && state.enabled ? { "X-Selkies-Avatar-Revision": String(state.revision) } : {}) },
        signal: AbortSignal.timeout(locating ? 25000 : 6500), body: JSON.stringify(command)
      });
      const result = await response.json();
      sync(result.aggregate);
      if (navigation?.cancelled && result.error === "interrupted") return;
      if (!response.ok || !result.ok || !result.aggregate) {
        const recoverable = ["locate_failed", "interrupted", "open_failed", "conversation_gone"].includes(result.error);
        hooks.notice(errors[result.error] || "无法切换模式，请检查服务端版本后重试", !recoverable);
      } else if (["open", "focus", "native", "launch"].includes(command.action)) {
        if (command.action !== "launch" && result.aggregate.active === destination &&
            (command.action !== "open" || result.aggregate.active_conversation === command.id)) {
          hooks.acknowledge?.(destination, result.read_through);
          if (switching && sweepOnArrival && !queued &&
              state.active_conversation === command.id) sweepChat(destination);
        }
        drawer = false;
        if (command.action === "launch" && state.launching.includes(command.app)) {
          hooks.notice("正在启动" + apps[command.app]);
        }
      } else if (command.action === "enter" || command.action === "leave") {
        if (state.enabled === (command.action === "enter")) {
          const text = state.enabled ? "已进入聚合模式" : "已返回桌面模式";
          hooks.notice(text + (result.aggregate.persistence_error === true ? "，偏好暂未保存" : ""));
        }
      } else if (command.action === "refresh") {
        hooks.notice("已请求刷新会话");
      }
    } catch (error) {
      cancelNavigation();
      if (locating && error?.name === "TimeoutError") hooks.notice(errors.locate_failed);
      else hooks.notice("暂时无法确认窗口状态，请检查连接后重试", true);
    } finally {
      if (pending) delete pending.node.dataset.opening;
      if (locating) {
        window.clearTimeout(navigation.timer);
        pending.node.removeAttribute("aria-busy");
        delete pending.node.dataset.locating;
      }
      openingId = "";
      pendingAction = "";
      navigation = null;
      busy = false;
      const followup = queued;
      queued = null;
      if (followup && (state.enabled || followup.action === "enter")) send(followup);
      else {
        finishSweep();
        if (command.action === "open" && rail.dataset.overlay === "0") rail.setAttribute("aria-busy", "false");
        else render();
        hooks.changed(command.action);
      }
    }
  }

  function setMode(enabled) {
    if (!hooks || state.revision < 0 || enabled === state.enabled ||
        (busy && (enabled || pendingAction === "enter"))) return;
    return send({ action: enabled ? "enter" : "leave" });
  }

  function toggle() {
    return setMode(!state.enabled);
  }

  function select(app, launch) {
    if (state.launching.includes(app)) return;
    // An app-only alert cannot identify a missing row. Make the real list
    // visible instead of focusing a window whose navigation is covered.
    if (state.coverage && state.available.includes(app)) return send({ action: "native", app });
    return send({ action: launch && !state.available.includes(app) ? "launch" : "focus", app });
  }

  function dismissDrawer() {
    if (backdrop.hidden) return;
    drawer = false;
    render();
    rail.querySelector('[data-aggregate-action="expand"]').focus({ preventScroll: true });
  }

  function closeMenu(restore = false) {
    if (!menuTarget) return;
    const target = menuTarget;
    menuTarget = null;
    target.removeAttribute("data-menu");
    menu.hidden = true;
    menu.replaceChildren();
    if (restore && target.isConnected) target.focus({ preventScroll: true });
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      hooks.notice("已复制");
    } catch {
      hooks.notice("浏览器未允许写入剪贴板", true);
    }
  }

  function showMenu(event, keyboard = false) {
    if (!visible || !state.enabled || event.isComposing) return;
    const target = event.target;
    // Selkies already sends the physical button to X11. Suppress the
    // browser menu there without issuing another click or covering the
    // client's own menu. Preserve native editing in other form controls.
    if (target.closest("#overlayInput,#videoCanvas,#stream,#video,.video-container,#keyboard-input-assist")) {
      if (!keyboard) event.preventDefault();
      closeMenu();
      return;
    }
    if (target !== search && target.closest('input,textarea,select,[contenteditable="true"]')) return;
    if (target.closest(".sidebar.is-open")) return;
    event.preventDefault();
    event.stopPropagation();
    if (menu.contains(target)) return;
    closeMenu();
    const row = target.closest(".aggregate-chat");
    const item = rows.get(row?.dataset.conversation)?.item;
    menuTarget = row || target.closest("button,a,input") || rail;
    menuTarget.dataset.menu = "1";
    const add = (icon, title, action, disabled = false) => {
      const choice = document.createElement("button");
      choice.type = "button";
      choice.tabIndex = -1;
      choice.setAttribute("role", "menuitem");
      choice.disabled = disabled;
      choice.innerHTML = svg(icon);
      choice.append(title);
      choice.onclick = () => {
        closeMenu(true);
        action();
      };
      menu.appendChild(choice);
    };
    const run = name => rail.querySelector('[data-aggregate-action="' + name + '"]').click();
    if (target === search) {
      const start = search.selectionStart, end = search.selectionEnd;
      add("copy", "复制", () => copyText(search.value.slice(start, end)), start === end);
      add("enter", "粘贴", async () => {
        try {
          const text = await window.__selkiesWithClientClipboardRead(() => navigator.clipboard.readText());
          if (document.activeElement !== search) return;
          search.setRangeText(text, start, end, "end");
          search.dispatchEvent(new Event("input"));
        } catch {
          hooks.notice("浏览器未允许读取剪贴板", true);
        }
      });
      add("search", "全选", () => search.select(), !search.value);
      add("refresh", "清空搜索", () => {
        search.value = "";
        search.dispatchEvent(new Event("input"));
      }, !search.value);
    } else if (state.native) {
      add("fold", "返回聚合", () => run("resume"));
    } else {
      if (item) {
        add("chat", item.unread ? "打开并阅读" : "打开会话", () => send({ action: "open", id: item.id }));
        add("copy", "复制会话名称", () => copyText(item.title));
        add("copy", "复制消息摘要", () => copyText(item.preview), !item.preview);
        add("enter", "打开" + apps[item.app] + "原生列表", () => select(item.app, false));
        menu.appendChild(document.createElement("hr"));
      }
      add("next", "下一条未读", () => run("next"), !unread.wechat && !unread.qq && !nextUnread());
      add("refresh", "刷新会话", () => run("refresh"));
      if (!item) add("settings", "妙妙小工具", () => run("settings"));
    }
    menu.hidden = false;
    const rect = menuTarget.getBoundingClientRect();
    const x = keyboard ? rect.left + 12 : event.clientX;
    const y = keyboard ? rect.bottom : event.clientY;
    menu.style.left = Math.max(6, Math.min(x, window.innerWidth - menu.offsetWidth - 6)) + "px";
    menu.style.top = Math.max(6, Math.min(y, window.innerHeight - menu.offsetHeight - 6)) + "px";
    menu.querySelector("button:enabled").focus({ preventScroll: true });
  }

  function mountMenu() {
    menu = document.createElement("div");
    menu.id = "selkies-aggregate-menu";
    menu.className = "allow-native-input";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", "聚合快捷操作");
    menu.hidden = true;
    document.body.appendChild(menu);
    window.addEventListener("contextmenu", event => showMenu(event), true);
    window.addEventListener("keydown", event => {
      if ((event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) &&
          rail.contains(event.target)) return showMenu(event, true);
      if (!menuTarget) return;
      if (event.key === "Escape" || event.key === "Tab") {
        event.preventDefault();
        event.stopImmediatePropagation();
        closeMenu(true);
      } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        const buttons = Array.from(menu.querySelectorAll("button:enabled"));
        const offset = event.key === "ArrowUp" ? -1 : 1;
        const index = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 :
          (buttons.indexOf(document.activeElement) + offset + buttons.length) % buttons.length;
        buttons[index].focus();
      }
    }, true);
    for (const type of ["pointerdown", "focusin", "scroll"]) {
      window.addEventListener(type, event => {
        if (menuTarget && !menu.contains(event.target)) closeMenu();
      }, true);
    }
    for (const type of ["resize", "blur"]) window.addEventListener(type, () => closeMenu());
  }

  function handleClick(event) {
    const target = event.target.closest("[data-aggregate-action]");
    if (!target) return;
    event.stopPropagation();
    const action = target.dataset.aggregateAction;
    // Let the original gesture open exactly one tab, including in a WebView.
    if (action === "mail") return;
    if (action === "resume") {
      if (!busy) send({ action });
    } else if (action === "expand" || action === "fold") {
      if (rail.dataset.overlay === "1" || (action === "expand" && state.expanded)) {
        drawer = action === "expand";
        render();
      } else {
        send({ action: "sidebar", expanded: action === "expand" });
      }
    } else if (action === "open") {
      send({ action, id: target.dataset.conversation });
    } else if (action === "settings") {
      drawer = false;
      render();
      if (hooks.settings(target) === false) hooks.notice("暂时无法打开妙妙小工具，请稍后重试", true);
    } else if (action === "refresh") {
      restorePlatformIcons();
      send({ action });
    } else if (action === "next") {
      const row = nextUnread();
      if (row) {
        search.value = "";
        filterRows();
        rows.get(row.id)?.node.scrollIntoView({ block: "nearest" });
        send({ action: "open", id: row.id });
      } else {
        const pending = Object.keys(apps).filter(app => unread[app]);
        const app = pending.find(app => state.active !== app) || pending[0];
        if (app) select(app, false);
      }
    } else if (Object.hasOwn(apps, action)) {
      select(action, true);
    }
  }

  function handleKeys(event) {
    event.stopPropagation();
    if (event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey ||
        event.metaKey || event.shiftKey) return;
    if (state.native) {
      if (event.key === "Escape" && !busy) send({ action: "resume" });
      return;
    }
    const searching = event.target === search;
    if (event.key === "Escape") {
      if (search.value && rail.dataset.folded !== "1") {
        search.value = "";
        filterRows();
        search.focus();
      } else if (drawer) dismissDrawer();
      else event.target.blur();
      return;
    }
    if (!searching && !list.contains(event.target)) return;
    const entries = Array.from(list.querySelectorAll("button:not([hidden])"));
    if (!entries.length) return;
    if (searching && event.key === "Enter") {
      event.preventDefault();
      entries[0].click();
      return;
    }
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    if (searching && (event.key === "Home" || event.key === "End")) return;
    event.preventDefault();
    const index = entries.indexOf(event.target);
    const next = event.key === "Home" || (searching && event.key === "ArrowDown") ? 0 :
      event.key === "End" || searching ? entries.length - 1 :
      (index + (event.key === "ArrowDown" ? 1 : -1) + entries.length) % entries.length;
    entries[next].focus();
  }

  function init(dock, callbacks) {
    if (shell) return;
    shell = dock;
    hooks = callbacks;
    modeButton = shell.querySelector('[data-dock-action="aggregate-toggle"]');
    modeButton.innerHTML = svg("enter") + "<span>聚合</span>";
    label(modeButton, "进入聚合模式");
    modeButton.hidden = false;
    frame = document.createElement("div");
    frame.id = "selkies-aggregate-frame";
    frame.hidden = true;
    frame.setAttribute("aria-hidden", "true");
    sweep = document.createElement("div");
    sweep.appendChild(document.createElement("i"));
    frame.appendChild(sweep);
    for (let i = 0; i < 4; i++) frame.appendChild(document.createElement("span"));
    document.body.appendChild(frame);
    backdrop = document.createElement("div");
    backdrop.id = "selkies-aggregate-backdrop";
    backdrop.className = "allow-native-input";
    backdrop.hidden = true;
    backdrop.setAttribute("aria-hidden", "true");
    backdrop.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      dismissDrawer();
    });
    // Keep the hit target alive until click so the closing gesture never
    // reaches the native window underneath it, including on touch screens.
    for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "wheel", "touchstart", "touchend"]) {
      backdrop.addEventListener(type, event => event.stopPropagation(), { passive: true });
    }
    document.body.appendChild(backdrop);
    edgePlate = document.createElement("div");
    edgePlate.id = "selkies-aggregate-edge-plate";
    edgePlate.setAttribute("aria-hidden", "true");
    document.body.appendChild(edgePlate);
    rail = document.createElement("nav");
    rail.id = "selkies-aggregate-rail";
    rail.className = "allow-native-input";
    rail.setAttribute("aria-label", "聚合会话");
    rail.innerHTML = button("resume", "返回聚合", "返回聚合") + '<div class="aggregate-stack">' +
      '<header>' + button("fold", "收起侧栏", svg("fold")) + button("expand", "展开侧栏", svg("expand")) +
      '<label class="aggregate-search-field">' + svg("search") +
      '<input class="aggregate-search allow-native-input" type="search" placeholder="搜索" ' +
      'autocomplete="off" autocorrect="off" spellcheck="false" aria-label="搜索会话"></label>' +
      button("settings", "打开妙妙小工具", svg("settings")) + '</header>' +
      '<div class="aggregate-body">' +
      '<div class="aggregate-sources" role="group" aria-label="来源与原生会话列表">' +
      Object.keys(apps).map(app => button(app, apps[app],
        '<img alt="" src="' + app + '-icon.png" draggable="false">' +
        '<span class="aggregate-caption"><span>' + apps[app] + '</span> <small></small></span>')).join("") +
      '</div><div class="aggregate-list">' +
      '<div class="aggregate-chats" role="group" aria-label="会话列表"></div>' +
      '<p class="aggregate-help" role="status"></p></div>' +
      '<footer><div class="aggregate-utilities"><div class="aggregate-dock-slot"></div>' +
      '<a data-aggregate-action="mail" href="https://mail.qq.com/" target="_blank" rel="noopener noreferrer" ' +
      'referrerpolicy="no-referrer" draggable="false" aria-label="打开 QQ 邮箱网页版（新窗口）" title="打开 QQ 邮箱网页版（新窗口）">' +
      svg("mail") + '</a>' +
      button("next", "下一个未读会话或应用提醒", svg("next")) +
      button("refresh", "刷新会话", svg("refresh")) + '</div>' +
      '<div id="selkies-aggregate-health" role="img" aria-label="传输、节流和画面状态">' +
      '<span class="selkies-stream-health-dot selkies-stream-health-drop"></span><i></i>' +
      '<span class="selkies-stream-health-dot selkies-stream-health-stall"></span></div></footer></div></div>';
    stack = rail.querySelector(".aggregate-stack");
    body = rail.querySelector(".aggregate-body");
    resume = rail.querySelector('[data-aggregate-action="resume"]');
    search = rail.querySelector(".aggregate-search");
    scroll = rail.querySelector(".aggregate-list");
    list = rail.querySelector(".aggregate-chats");
    empty = rail.querySelector(".aggregate-help");
    mountMenu();
    search.addEventListener("input", () => {
      filterRows();
      scroll.scrollTop = 0;
    });
    rail.addEventListener("click", handleClick);
    rail.addEventListener("error", retryPlatformIcon, true);
    rail.addEventListener("load", event => {
      if (event.target.dataset?.unavailable) delete event.target.dataset.unavailable;
    }, true);
    rail.addEventListener("keydown", handleKeys);
    window.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing || event.keyCode === 229 || event.defaultPrevented ||
          event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || backdrop.hidden ||
          rail.contains(event.target) || document.querySelector(".sidebar.is-open")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      dismissDrawer();
    }, true);
    for (const type of ["pointerdown", "keydown", "compositionstart", "wheel"]) {
      window.addEventListener(type, event => {
        if ((!rail.contains(event.target) || event.key === "Escape") && (navigation || queued)) {
          if (queued?.action === "open") queued = null;
          cancelNavigation();
        }
      }, { capture: true, passive: true });
    }
    window.addEventListener("online", restorePlatformIcons);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        closeMenu();
        endMotion();
        cancelNavigation();
      } else {
        restorePlatformIcons();
      }
    });
    // Native input must stay in the browser, including Chinese IME preedit.
    for (const type of ["keyup", "keypress", "beforeinput", "input", "paste", "compositionstart",
      "compositionupdate", "compositionend", "wheel", "touchstart", "touchmove", "touchend"]) {
      rail.addEventListener(type, event => event.stopPropagation(), { passive: true });
    }
    if (window.ResizeObserver) resizeObserver = new ResizeObserver(positionRail);
    window.addEventListener("resize", positionRail);
    document.body.appendChild(rail);
    render();
  }

  window.selkiesAggregate = {
    init, sync, toggle, setMode, select,
    get ready() { return !!hooks && state.revision >= 0; },
    get enabled() { return state.enabled; },
    get busy() { return busy; },
    get canLeave() {
      return state.enabled && pendingAction !== "enter" && pendingAction !== "leave" && queued?.action !== "leave";
    },
    get covered() {
      // A drawer or a missing viewer cannot safely conceal the native list.
      return visible && !busy && !document.hidden && state.enabled && !state.native &&
        rail && !rail.hidden && rail.dataset.overlay === "0" &&
        rail.getBoundingClientRect().width >= 65 ? state.active : "";
    },
    get revision() { return needPictures ? -1 : state.revision; },
    visibleRows,
    setDragging(active) {
      if (active === dragging) return;
      dragging = active;
      if (active) {
        closeMenu();
        for (const [node, motion] of moving) {
          if (list?.contains(node)) motion.cancel();
        }
      } else if (deferredSnapshot) {
        const next = deferredSnapshot;
        deferredSnapshot = null;
        sync(next);
      }
    },
    isMutedEvent(event) {
      if (!state.enabled || !event) return false;
      if (typeof event.muted === "boolean") return event.muted;
      if (!event.title || event.title === apps[event.app]) return false;
      const matches = (state.conversations || []).filter(row => row.app === event.app && row.title === event.title);
      return matches.length === 1 && !!matches[0].muted;
    },
    hasUnread(app) { return state.enabled && indexedUnread.has(app); },
    setVisible(value) {
      if (visible === value) return;
      visible = value;
      render();
      if (state.enabled && !value) {
        railGeometry = "";
        window.dispatchEvent(new Event("selkies-aggregate-geometry"));
      }
    },
    setUnread(wechat, qq) {
      if (unread.wechat === wechat && unread.qq === qq) return;
      unread = { wechat, qq };
      if (rail && !state.native) {
        Object.keys(apps).forEach(renderSource);
        renderAlerts();
      }
    }
  };
})();
