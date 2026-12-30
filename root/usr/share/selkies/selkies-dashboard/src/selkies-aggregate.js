// The remote desktop owns the active mode. Only native, server-issued row
// identities are actionable. Search stays local to this browser tab.
(function () {
  "use strict";

  const apps = { wechat: "微信", qq: "QQ" };
  const paths = {
    back: "m14.5 5-7 7 7 7",
    forward: "m9.5 5 7 7-7 7",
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
  };
  const errors = {
    group_unavailable: "暂时读不到组内列表，可点组名右侧的图标查看原生列表",
    group_back_failed: "未能确认返回，请点组名右侧的图标打开原生列表",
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
    absent: "启动", starting: "启动中", loading: "同步中", partial: "会话",
    no_list: "打开会话页", unavailable: "未读取", timeout: "超时"
  };
  const svg = name => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + paths[name] + '"/></svg>';
  // Centre the painted weight of the two bubbles, including the mirrored state.
  const snsbox = '<svg class="aggregate-brand" aria-hidden="true" viewBox="-0.65 -0.5 24 24">' +
    '<path d="M7 6.5V6a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3h-1" stroke="#6992ee"/>' +
    '<path d="M5.5 6.5h9a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3h-6L4 21v-3a3 3 0 0 1-1.5-2.5v-6a3 3 0 0 1 3-3Z" fill="#e5eeff"/>' +
    '<path d="m11.25 10-2.6 2.5 2.6 2.5" stroke="#3565d7" stroke-width="2"/></svg>';
  const button = (action, label, content) =>
    '<button type="button" data-aggregate-action="' + action + '" aria-label="' + label +
    '" title="' + label + '">' + content + '</button>';

  let hooks, shell, rail, backdrop, modeButton, search, list, empty, scroll, stack, body, resume, edgePlate;
  let frame, sweep, menu, menuTarget;
  let state = { enabled: false, active: "other", available: [], launching: [], revision: -1 };
  let visible = false, drawer = false, busy = false, queued = null, queuedAt = 0;
  let navigation = null, openingId = "", pendingAction = "";
  let needPictures = false;
  let railGeometry = "", railLayout = "", listRevision = -1, observedSurface, resizeObserver;
  let unread = { wechat: false, qq: false };
  let indexedUnread = new Set(), quietUnread = new Set();
  let dragging = false, deferredSnapshot = null;
  let edgeMotion, queuedPoint, ringTexture;
  const ringSize = 640;
  const waveDuration = 390;
  // Width is reported in stream pixels. A 68px inset becomes 54 CSS
  // pixels at 125% scaling, including the gutter next to the chat.
  const minRailWidth = 48;
  let returnPosition = null;
  let groupBar, sources, groupOrigin, groupRestore, outgoing, groupMotion;
  let childTokens = new Map();
  const entriesInView = () => state.group?.rows || state.conversations || [];
  const rows = new Map();
  let filtered = [], firstMounted = 0, pitch = 58, filterKey = "";
  let selectedId = "", byToken = new Map(), visibleHeight = 0, visibleWidth = 0;
  const searchable = new WeakMap();
  const spareRows = new Map();
  const overscan = 7;
  let mountedEnd = 0;
  const samples = { open: [], sync: [], full: 0, delta: 0, resync: 0, skipped: 0, server: {} };
  function record(name, start) {
    const times = samples[name];
    if (times.length >= 80) times.shift();
    times.push(performance.now() - start);
  }
  function metrics() {
    const timing = times => {
      const sorted = times.slice().sort((a, b) => a - b);
      const percentile = fraction => sorted.length ?
        Math.round(sorted[Math.ceil(sorted.length * fraction) - 1] * 10) / 10 : null;
      return { count: sorted.length, p50: percentile(.5), p95: percentile(.95) };
    };
    return { open: timing(samples.open), sync: timing(samples.sync), mounted: rows.size,
      total: byToken.size, full: samples.full, delta: samples.delta, resync: samples.resync,
      skipped: samples.skipped, server: { ...samples.server } };
  }
  const iconRetries = new Map();
  const platformIcons = new Map();
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const moving = new Map();
  const ease = "cubic-bezier(.2,.76,.22,1)";

  // Animate the local presentation only. Never sample the stream or resize
  // the remote client per frame. Only chat selection waits for the grid.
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
    finishGroupMotion();
    for (const motion of moving.values()) motion.cancel();
    moving.clear();
    if (sweep) delete sweep.dataset.cover;
  }
  reduceMotion?.addEventListener?.("change", endMotion);

  // Cache the colour ramp and polar coordinates independently of the stream.
  // One soft trough and one iridescent crest, transparent on both sides.
  function ringPattern() {
    const canvas = document.createElement("canvas");
    const size = canvas.width = canvas.height = ringSize;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    const image = ctx.createImageData(size, size);
    const pixels = new Uint32Array(image.data.buffer);
    const ramp = new Uint8ClampedArray(4096 * 4);
    const colors = new Uint32Array(ramp.buffer);
    const tau = 2 * Math.PI;
    // White-light interference sampled at red, green and blue wavelengths.
    // Keep the first amber/violet/blue transition and let the next order
    // lose contrast in the grey highlight, without adding a second ripple.
    const wavelengths = [625, 535, 455];
    for (let i = 0; i < colors.length; i++) {
      const distance = (Math.sqrt(i / colors.length) - .79) / 2.2;
      const trough = Math.exp(-((distance + .038) ** 2) / .0026);
      const crest = Math.exp(-((distance - .016) ** 2) / .00088);
      const gray = 207 - 83 * trough + 43 * crest;
      const order = 1.24 + 21 * distance;
      const contrast = 73 * Math.exp(-(((distance + .006) / .032) ** 2));
      for (let c = 0; c < 3; c++) {
        ramp[i * 4 + c] = gray - contrast * Math.cos(tau * order * 550 / wavelengths[c]);
      }
      ramp[i * 4 + 3] = 146 * trough + 206 * crest;
    }
    // Keep the centre stationary. Travelling angular waves deform the
    // crest independently of its outward scale. Trigonometry is confined
    // to a narrow angular lookup table while the transition is running.
    const angles = new Uint16Array(pixels.length);
    const radii = new Uint16Array(pixels.length);
    const profile = new Float32Array(1024);
    const dispersion = new Float32Array(profile.length);
    const fringe = new Float32Array(profile.length);
    const centre = .79 * .79 * colors.length;
    for (let y = 0, i = 0; y < size; y++) {
      const dy = (y + .5) * 2 / size - 1;
      for (let x = 0; x < size; x++, i++) {
        const dx = (x + .5) * 2 / size - 1;
        radii[i] = (dx * dx + dy * dy) * colors.length;
        angles[i] = Math.floor((Math.atan2(dy, dx) / tau + .5) * profile.length) % profile.length;
      }
    }
    function paint(progress) {
      const phase = progress * tau;
      for (let i = 0; i < profile.length; i++) {
        const a = i * tau / profile.length;
        profile[i] = 1 + .063 * Math.sin(4 * a - phase) +
          .034 * Math.sin(7 * a + 1.35 * phase) + .014 * Math.cos(11 * a - 1.7 * phase);
        // Independently stretch the inside of the band and shift its
        // optical phase. Keep both perturbations local to the spectrum.
        dispersion[i] = .16 * Math.sin(9 * a + 1.6 * phase) + .09 * Math.cos(17 * a - phase);
        fringe[i] = 44 * Math.sin(13 * a - 1.3 * phase) + 22 * Math.sin(23 * a + 1.9 * phase);
      }
      for (let i = 0; i < pixels.length; i++) {
        const angle = angles[i];
        let k = radii[i] * profile[angle];
        const offset = k - centre;
        const weight = 1 - Math.abs(offset) / 600;
        if (weight > 0) k += weight * (fringe[angle] + offset * dispersion[angle]);
        pixels[i] = k < colors.length ? colors[Math.floor(k)] : 0;
      }
      ctx.putImageData(image, 0, 0);
    }
    paint(0);
    // Stream recovery and file drops look for the largest document canvas.
    // Keep this decorative bitmap out of that search and out of input routing.
    const layer = document.createElement("span");
    layer.attachShadow({ mode: "open" }).appendChild(canvas);
    layer.style.width = layer.style.height = size + "px";
    // Store the time each screen-space dot was crossed. Its ink stays
    // behind the moving spectrum and decays in place, even as the ring warps.
    const screen = document.createElement("div");
    const dots = document.createElement("canvas");
    const ink = dots.getContext("2d");
    screen.attachShadow({ mode: "open" }).appendChild(dots);
    layer.screen = screen;
    layer.follow = (motion, box, point, start, end) => {
      const density = Math.min(window.devicePixelRatio || 1, 2, 1920 / box.width, 1200 / box.height);
      dots.width = Math.max(1, Math.round(box.width * density));
      dots.height = Math.max(1, Math.round(box.height * density));
      dots.style.width = dots.style.height = "100%";
      screen.hidden = false;
      const cx = point.x - box.left, cy = point.y - box.top;
      const pitch = Math.max(7, box.width / 235, box.height / 165);
      const columns = Math.ceil(box.width / pitch);
      const count = columns * Math.ceil(box.height / pitch);
      const angleAt = new Uint16Array(count);
      const distanceAt = new Float32Array(count);
      const crossed = new Float32Array(count).fill(-1);
      for (let i = 0; i < count; i++) {
        const row = Math.floor(i / columns);
        const dx = (i % columns + (row % 2 ? .75 : .25)) * pitch - cx;
        const dy = (row + .5) * pitch - cy;
        angleAt[i] = Math.floor((Math.atan2(dy, dx) / tau + .5) * profile.length) % profile.length;
        distanceAt[i] = dx * dx + dy * dy;
      }
      let previousTime = 0, previousEdge = 0;
      const previousProfile = new Float32Array(profile.length).fill(1);
      function halftone(progress) {
        if (!ink) return;
        ink.setTransform(density, 0, 0, density, 0, 0);
        ink.clearRect(0, 0, box.width, box.height);
        const now = motion.currentTime;
        const edge = ((start + (end - start) * progress) * .72) ** 2;
        ink.fillStyle = "rgba(47,51,67,.32)";
        ink.beginPath();
        for (let i = 0; i < count; i++) {
          if (crossed[i] < 0) {
            const angle = angleAt[i];
            const after = edge - distanceAt[i] * profile[angle];
            if (after < 0) continue;
            // Interpolate the crossing between paints so a slow frame
            // doesn't stamp an entire strip of equally dark dots.
            const before = Math.max(0, distanceAt[i] * previousProfile[angle] - previousEdge);
            crossed[i] = previousTime + (now - previousTime) * before / (before + after || 1);
          }
          const age = now - crossed[i];
          if (age >= 120) continue;
          const row = Math.floor(i / columns);
          const x = (i % columns + (row % 2 ? .75 : .25)) * pitch;
          const y = (row + .5) * pitch;
          const r = 1.65 * Math.min(1, (age + 4) / 20) * (1 - age / 120);
          if (r < .25) continue;
          ink.moveTo(x + r, y);
          ink.arc(x, y, r, 0, tau);
        }
        ink.fill();
        previousTime = now;
        previousEdge = edge;
        previousProfile.set(profile);
      }
      let last = -1;
      function update() {
        if (moving.get(layer) !== motion || document.hidden || reduceMotion?.matches ||
            motion.playState === "idle" || motion.playState === "finished") return;
        const progress = motion.effect.getComputedTiming().progress;
        if (progress !== null && progress !== last) {
          paint(progress);
          halftone(progress);
          last = progress;
        }
        requestAnimationFrame(update);
      }
      requestAnimationFrame(update);
    };
    return layer;
  }

  function clickPoint(event, target) {
    if (event?.detail) return { x: event.clientX, y: event.clientY };
    const rect = target.getBoundingClientRect();
    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
  }

  async function coverChat(app, point) {
    const current = sweep.dataset.cover ? Number(getComputedStyle(sweep).opacity) : 0;
    moving.get(sweep)?.cancel();
    if (ringTexture) {
      moving.get(ringTexture)?.cancel();
      ringTexture.screen.hidden = true;
    }
    sweep.dataset.app = app;
    sweep.dataset.cover = "1";
    // Start on the click, before either the grid paint or the round trip.
    startWave(point);
    if (current === 1) return;
    // CSS keeps the grid opaque after the short animation and for the
    // entire request, including a slow native list search. Give the browser
    // an opaque paint before the remote client can receive the selection.
    glide(sweep, [{ opacity: current }, { opacity: 1 }], 18, "ease-out");
    const intro = moving.get(sweep);
    try {
      await intro.finished;
    } catch {
      return; // A hidden view or a motion preference change cancelled it.
    }
    if (!sweep.dataset.cover || document.hidden) return;
    await new Promise(resolve => {
      const done = () => {
        document.removeEventListener("visibilitychange", done);
        resolve();
      };
      document.addEventListener("visibilitychange", done, { once: true });
      requestAnimationFrame(() => requestAnimationFrame(done));
    });
  }

  function revealChat() {
    // Fit the fade into the running wave. If the native request took
    // longer, release only the grid; never replay or freeze the ripple.
    const elapsed = moving.get(ringTexture)?.currentTime ?? waveDuration;
    const duration = Math.max(110, waveDuration - elapsed);
    // The grid's opacity falls quadratically. The wave keeps accelerating
    // through the final frame instead of easing to a stop at the far edge.
    const accelerate = "cubic-bezier(.3333,0,.6667,.3333)";
    glide(sweep, [
      { opacity: 1 },
      { opacity: 1, offset: .25, easing: accelerate },
      { opacity: 0 }
    ], duration, "linear");
    const motion = moving.get(sweep);
    motion.finished.then(() => {
      if (!moving.has(sweep) || moving.get(sweep) === motion) delete sweep.dataset.cover;
    }, () => {}); // A new click owns the layer after cancellation.
  }

  function startWave(point) {
    ringTexture ||= ringPattern();
    if (!ringTexture) return;
    if (!ringTexture.isConnected) sweep.append(ringTexture, ringTexture.screen);
    const box = frame.getBoundingClientRect();
    // The optical centre stays under the pointer, even outside the clip.
    // Only the portion that reaches the remote chat pane can be painted.
    const radius = Math.hypot(Math.max(Math.abs(point.x - box.left), Math.abs(box.right - point.x)),
                              Math.max(Math.abs(point.y - box.top), Math.abs(box.bottom - point.y)));
    ringTexture.style.left = (point.x - box.left - ringSize / 2) + "px";
    ringTexture.style.top = (point.y - box.top - ringSize / 2) + "px";
    // The centre is under the pointer in the rail. Start with the crest
    // just inside the clip so there is visible movement on the first paint.
    const gap = Math.hypot(Math.max(0, box.left - point.x, point.x - box.right),
                           Math.max(0, box.top - point.y, point.y - box.bottom));
    const start = (gap + 12) / .79;
    const end = Math.max(radius * 1.52, start + 1);
    const scale = extent => "scale(" + (extent * 2 / ringSize) + ")";
    glide(ringTexture, [
      { transform: scale(start), opacity: 1 },
      { transform: scale(end), opacity: 1 }
    ], waveDuration, "cubic-bezier(.3333,.20,.6667,.5333)");
    const wave = moving.get(ringTexture);
    ringTexture.follow(wave, box, point, start, end);
    wave.finished.then(() => {
      if (!moving.has(ringTexture) || moving.get(ringTexture) === wave) ringTexture.screen.hidden = true;
    }, () => {});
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
        { clipPath: "inset(" + top + "px " + Math.max(0, delta) + "px " + bottom + "px 0 round 21px)" },
        { clipPath: "inset(0 0px 0 0 round 21px)" }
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
    if (node.title === text && node.getAttribute("aria-label") === text) return;
    node.title = text;
    node.setAttribute("aria-label", text);
  }

  // A reconnect can briefly return the PIN page in place of a local icon.
  // Coalesce retries by platform, even if hundreds of rows were mounted.
  // Never request an external portrait URL or retry a malformed data URI.
  function rememberPlatformIcon(event) {
    const icon = event.target;
    if (icon.tagName !== "IMG" || !icon.matches(".aggregate-platform, .aggregate-sources img")) return;
    delete icon.dataset.unavailable;
    const platform = /^(qq|wechat)-icon\.png(?:\?retry=[123])?$/.exec(icon.getAttribute("src"))?.[1];
    if (!platform || platformIcons.has(platform) || !icon.naturalWidth) return;
    // Two bundled badges only. Keep a decoded copy across re-authentication
    // and virtual row mounts, without caching any contact image by name.
    try {
      const stamp = document.createElement("canvas");
      stamp.width = stamp.height = 48;
      stamp.getContext("2d").drawImage(icon, 0, 0, 48, 48);
      const png = stamp.toDataURL("image/png");
      platformIcons.set(platform, png);
      for (const other of rail.querySelectorAll('img[data-unavailable="1"]')) {
        if (other.getAttribute("src")?.startsWith(platform + "-icon.png")) other.src = png;
      }
    } catch { /* The original local asset and bounded retries remain available. */ }
  }

  function retryPlatformIcon(event) {
    const image = event.target;
    if (image.tagName !== "IMG" || !image.matches(".aggregate-platform, .aggregate-sources img")) return;
    const src = image.getAttribute("src");
    const match = /^(?:wechat|qq)-icon\.png(?:\?retry=([123]))?$/.exec(src);
    if (!match) return;
    const cached = platformIcons.get(src.split("-")[0]);
    if (cached) {
      image.src = cached;
      return;
    }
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
      '<span class="aggregate-time"></span><span class="aggregate-chevron" aria-hidden="true" hidden>' +
      svg("forward") + '</span></span>' +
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
    const dot = count > 0 && !!item.unread_dot;
    const countText = count > 99 ? "99+" : count && item.unread_plus ? count + "+" : count || "";
    const muted = Boolean(item.muted);
    if (!last || item.preview !== last.preview) renderPreview(node.querySelector(".aggregate-preview"), item.preview || "");
    if (!last || item.time !== last.time) node.querySelector(".aggregate-time").textContent = item.time || "";
    if (last && item.title === last.title && item.app === last.app && item.avatar === last.avatar &&
        item.unread === last.unread && item.unread_dot === last.unread_dot && item.unread_plus === last.unread_plus &&
        item.muted === last.muted && item.pinned === last.pinned &&
        item.supplemental === last.supplemental && last.collection === item.collection) return;
    node.querySelector(".aggregate-chevron").hidden = !item.collection;
    label(node, [platform, item.title, item.collection ? "原生入口" : "", item.pinned ? "置顶" : "", dot ? "有未读消息" : count ? countText + " 条未读" : "", muted ? "免打扰" : "",
      item.supplemental ? "自动补读的会话，打开时需在原生列表中定位" : ""]
      .filter(Boolean).join(" · "));
    node.dataset.app = item.app;
    node.dataset.pinned = item.pinned ? "1" : "0";
    node.querySelector(".aggregate-pin").hidden = !item.pinned;
    node.dataset.muted = muted ? "1" : "0";
    node.dataset.supplemental = item.supplemental ? "1" : "0";
    const fallback = node.querySelector(".aggregate-initial");
    if (!last || last.title !== item.title || last.app !== item.app) {
      const initial = Array.from(item.title.trim())[0] || platform[0];
      fallback.textContent = initial;
      node.querySelector(".aggregate-avatar").dataset.tone = initial.codePointAt(0) % 6;
      node.querySelector(".aggregate-chat-title").textContent = item.title;
    }
    const icon = node.querySelector(".aggregate-platform");
    if (!last || item.app !== last.app) icon.src = platformIcons.get(item.app) || item.app + "-icon.png";
    updatePortrait(node, item, last, fallback);
    node.querySelector(".aggregate-muted").hidden = !muted || count > 0;
    const badge = node.querySelector(".aggregate-unread");
    badge.hidden = !count;
    badge.dataset.dot = dot ? "1" : "0";
    badge.textContent = dot ? "" : countText;
  }

  function sourceStatus(app) {
    if (state.launching.includes(app)) return "starting";
    if (!state.available.includes(app)) return "absent";
    return state.sources?.[app] || "loading";
  }

  const sourceDisplay = new Map();
  function renderSource(app) {
    const node = rail.querySelector('[data-aggregate-action="' + app + '"]');
    const status = sourceStatus(app);
    const available = status !== "absent" && status !== "starting";
    const coverage = state.coverage?.[app];
    const kind = available && coverage ? coverage.kind : status;
    const read = Number.isSafeInteger(coverage?.read) ? coverage.read : 0;
    const total = Number.isSafeInteger(coverage?.total) ? coverage.total : null;
    const signature = [status, kind, !!state.coverage, !!coverage, read, total, coverage?.found,
      coverage?.backfill, unread[app], quietUnread.has(app)].join("/");
    if (sourceDisplay.get(app) === signature) return;
    sourceDisplay.set(app, signature);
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
      detail = "当前列表可读 " + read + " 项";
      if (gap) detail += "，客户端列表声明 " + total + " 项";
      if (kind === "unknown") detail += "，总数未知";
      detail += "，可能还有其他会话";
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

  function matchesQuery(item) {
    let text = searchable.get(item);
    if (text === undefined) {
      text = [apps[item.app], item.title, item.preview].join(" ").toLowerCase();
      searchable.set(item, text);
    }
    return text.includes(filterKey);
  }

  function filterRows() {
    renderChats("filter");
  }

  function showEmpty(matches) {
    const sources = Object.keys(apps).map(sourceStatus);
    empty.hidden = matches !== 0;
    const inClient = state.coverage ? "点击上方微信或 QQ，打开原生会话列表。" : "请打开客户端的会话页。";
    const message = matches ? "" : state.group ?
      (filterKey ? "组内没有匹配的会话。" : state.group.loading ? "正在读取组内会话…" : state.group.partial ?
        "暂未读到组内会话，可刷新或打开原生列表。" : "组内暂无会话。") :
      filterKey ? "已同步的会话中没有匹配项。" + inClient :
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

  // A row always occupies its button plus bottom margin. The folded
  // avatar can shrink in a narrow viewport, so use the actual inner width.
  function rowPitch() {
    return rail.dataset.folded === "1" && list.clientWidth ? Math.min(44, list.clientWidth) + 3 : 58;
  }

  function retain(row) {
    const node = row.node;
    moving.get(node)?.cancel();
    if (menuTarget === node) closeMenu();
    node.remove();
    // Reuse recently decoded portraits when scrolling back. Never reuse a
    // node across recipients, account changes, or a discarded snapshot.
    if (byToken.get(row.item.id) === row.item) spareRows.set(row.item.id, row);
    if (spareRows.size > 32) spareRows.delete(spareRows.keys().next().value);
  }

  function renderWindow(top, animate = false, force = false) {
    const count = filtered.length;
    const height = visibleHeight || scroll.clientHeight || 580;
    const start = Math.max(0, Math.min(count, Math.floor(top / pitch)));
    const end = Math.min(count, Math.ceil((top + height) / pitch));
    if (!force && start >= firstMounted && end <= mountedEnd &&
        (firstMounted === 0 || start - firstMounted >= 3) &&
        (mountedEnd === count || mountedEnd - end >= 3)) return;
    const size = Math.max(24, Math.ceil(height / pitch) + overscan * 2 + 1);
    const fits = count <= size + 3;
    const left = fits ? 0 : Math.max(0, Math.min(count - size, start - overscan));
    const right = fits ? count : Math.min(count, left + size);
    const windowRows = filtered.slice(left, right);
    const ids = new Set(windowRows.map(item => item.id));
    const prior = animate && rows.size && !document.hidden && !dragging &&
      !reduceMotion?.matches && !returnPosition ? visibleRows() : null;
    if (prior) for (const button of prior.keys()) moving.get(button)?.cancel();
    const focused = document.activeElement;
    const fromList = focused !== document.body && list.contains(focused);
    for (const [id, row] of rows) {
      if (!ids.has(id)) {
        retain(row);
        rows.delete(id);
      }
    }
    firstMounted = left;
    mountedEnd = right;
    list.style.paddingTop = (left * pitch) + "px";
    list.style.paddingBottom = ((count - right) * pitch) + "px";
    let before = list.firstElementChild;
    for (const item of windowRows) {
      let row = rows.get(item.id);
      if (!row) {
        row = spareRows.get(item.id) || { node: createRow(item) };
        spareRows.delete(item.id);
        rows.set(item.id, row);
      }
      const { node, item: last } = row;
      if (item !== last) {
        if (!last || ["app", "title", "preview", "time", "unread", "unread_dot", "unread_plus", "muted", "avatar", "supplemental", "pinned", "collection"]
          .some(key => last[key] !== item[key])) updateRow(node, item, last);
        row.item = item;
      }
      const pressed = String(item.id === selectedId);
      if (node.getAttribute("aria-pressed") !== pressed) node.setAttribute("aria-pressed", pressed);
      if (openingId === item.id) node.dataset.opening = "1";
      else if (node.dataset.opening) delete node.dataset.opening;
      if (node !== before) list.insertBefore(node, before);
      before = node.nextElementSibling;
    }
    // All spacer and button mutations happen before changing the scrollbar.
    if (scroll.scrollTop !== top) scroll.scrollTop = top;
    if (fromList && focused.isConnected && document.activeElement !== focused) {
      focused.focus({ preventScroll: true });
    } else if (fromList && !focused.isConnected && state.enabled && !rail.hidden) {
      scroll.focus({ preventScroll: true });
    }
    animateOrder(prior);
  }

  function markSelected(id) {
    if (selectedId === id) return;
    rows.get(selectedId)?.node.setAttribute("aria-pressed", "false");
    rows.get(id)?.node.setAttribute("aria-pressed", "true");
    selectedId = id;
  }

  function renderChats(reason) {
    const query = rail.dataset.folded === "1" ? "" : search.value.trim().toLowerCase();
    if (!reason && listRevision === state.revision && query === filterKey) return;
    const nextSelected = state.active_conversation;
    if (!reason && state.enabled && !query && !filterKey && filtered === entriesInView()) {
      listRevision = state.revision;
      markSelected(nextSelected);
      showEmpty(filtered.length);
      return;
    }
    selectedId = nextSelected;
    const previous = filtered, oldPitch = pitch;
    let top = groupRestore?.top ?? returnPosition?.top ?? scroll.scrollTop;
    const index = Math.floor(top / oldPitch);
    const filtering = query !== filterKey;
    filterKey = query;
    listRevision = state.revision;
    const entries = state.enabled ? entriesInView() : [];
    filtered = query ? entries.filter(matchesQuery) : entries;
    const reordered = previous !== filtered && (previous.length !== filtered.length ||
      filtered.some((item, i) => item.id !== previous[i].id));
    if (reason || !visibleHeight) pitch = rowPitch();
    if (groupRestore) {
      pitch = rowPitch();
      for (const anchor of groupRestore.anchors) {
        const at = filtered.findIndex(item => item.id === anchor.id);
        if (at >= 0) {
          top = at * pitch + anchor.offset;
          break;
        }
      }
      top = Math.max(0, Math.min(top, filtered.length * pitch - scroll.clientHeight));
    } else if (!state.enabled || filtering && reason === "search") {
      if (!state.enabled) search.value = "";
      top = 0;
    } else if (top && !filtering && (reordered || oldPitch !== pitch)) {
      // Restore by token, not DOM identity. A batch can move a row farther
      // than the overscan, and the former anchor may no longer be mounted.
      for (let i = index; i < Math.min(index + 3, previous.length); i++) {
        const found = filtered.findIndex(item => item.id === previous[i].id);
        if (found >= 0) {
          top = Math.max(0, found * pitch + top - i * oldPitch);
          break;
        }
      }
    }
    showEmpty(filtered.length);
    renderWindow(top, reordered && !filtering && !groupRestore, true);
    if (returnPosition) returnPosition.top = top;
  }

  function revealRow(index) {
    if (!filtered[index]) return null;
    const top = index * pitch;
    const destination = Math.max(0, Math.min(top, Math.max(scroll.scrollTop,
      top + pitch - scroll.clientHeight)));
    renderWindow(destination, false, true);
    const node = rows.get(filtered[index].id)?.node;
    node?.scrollIntoView({ block: "nearest" });
    return node;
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
    const edge = reserved < minRailWidth || window.innerWidth < 560;
    const overlay = edge || drawer;
    const compact = !overlay && reserved < 188;
    const oldFolded = rail.dataset.folded;
    const folded = overlay ? !drawer : compact;
    const showFrame = Object.hasOwn(apps, state.active) && sourceHasChats(state.active);
    const layout = [reserved, folded, overlay, edge, drawer, width, rect?.left, rect?.top,
      rect?.height || window.innerHeight, showFrame].join("/");
    if (railLayout === layout && railGeometry && frame.hidden === !showFrame &&
        oldFolded === (folded ? "1" : "0") && backdrop.hidden === !drawer) return;
    railLayout = layout;
    const changing = oldFolded !== undefined && (oldFolded === "1") !== folded;
    const previous = changing && railGeometry && !reduceMotion?.matches && stack.animate ?
      { box: stack.getBoundingClientRect(), listTop: list.getBoundingClientRect().top } : null;
    if (previous) previous.width = paintedWidth(previous.box);
    rail.dataset.overlay = overlay ? "1" : "0";
    rail.dataset.edge = edge ? "1" : "0";
    rail.dataset.folded = folded ? "1" : "0";
    backdrop.hidden = !drawer;
    rail.style.setProperty("--rail-width", overlay ? "min(300px, 100vw - 36px)" : reserved + "px");
    // Keep the noninteractive status socket on the folded column axis
    // even when the stream is scaled independently of the WebView.
    const foldedWidth = compact ? reserved : Math.round(reserved * 68 / 300);
    rail.style.setProperty("--status-x", Math.min(32, Math.max(25, (foldedWidth - 4) / 2)) + "px");
    rail.style.setProperty("--rail-left", (edge ? 0 : Math.max(0, rect?.left || 0)) + "px");
    // This is a visual cutout only. Neither the canvas nor Selkies' input
    // overlay is transformed. Never cover a viewer, dialog or sign-in page.
    frame.hidden = !showFrame;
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
    const entries = entriesInView();
    const active = entries.findIndex(item => item.id === state.active_conversation);
    // If the only unread is the selected row (e.g. an unfocused tab),
    // allow explicit activation to acknowledge it instead of looping.
    for (let step = 1; step <= entries.length; step++) {
      const item = entries[(active + step) % entries.length];
      if (item.unread > 0 && !item.muted) return item;
    }
  }

  function finishGroupMotion() {
    groupMotion?.cancel();
    outgoing?.remove();
    outgoing = groupMotion = null;
    if (scroll) moving.get(scroll)?.cancel();
  }

  function groupPosition() {
    const top = scroll.scrollTop, index = Math.floor(top / pitch);
    return { query: search.value, top, bodyTop: body.scrollTop, stackTop: stack.scrollTop,
      anchors: top ? filtered.slice(index, index + 3).map((item, i) =>
        ({ id: item.id, offset: top - (index + i) * pitch })) : [] };
  }

  function changeLevel(next) {
    finishGroupMotion();
    closeMenu();
    const entering = !!next.group;
    if (entering && !state.group) groupOrigin = groupPosition();
    const place = !entering && next.enabled && groupOrigin;
    groupRestore = place || { top: 0, anchors: [] };
    groupRestore.focus = rail.contains(document.activeElement) && document.activeElement.matches(":focus-visible");
    groupRestore.parent = state.group?.parent;
    search.value = place?.query || "";
    search.placeholder = entering ? "搜索组内会话" : "搜索";
    search.setAttribute("aria-label", entering ? "搜索组内会话" : "搜索会话");
    if (!entering) groupOrigin = null;
    if (returnPosition) returnPosition = null;
    if (!next.enabled || !state.enabled || next.native || state.native || !visible ||
        !scroll.clientHeight || !scroll.animate || document.hidden || reduceMotion?.matches) return;
    // Only the bounded virtual window is copied. Never duplicate actionable
    // row IDs, focus targets, drag geometry or the live dock.
    const ghost = scroll.cloneNode(true);
    ghost.inert = true;
    ghost.className = "aggregate-outgoing";
    ghost.setAttribute("aria-hidden", "true");
    for (const button of ghost.querySelectorAll("button")) {
      delete button.dataset.conversation;
      delete button.dataset.aggregateAction;
      delete button.dataset.opening;
    }
    scroll.parentNode.appendChild(ghost);
    ghost.scrollTop = scroll.scrollTop;
    outgoing = ghost;
  }

  function finishLevel() {
    const group = state.group;
    stack.scrollTop = groupRestore.stackTop || 0;
    body.scrollTop = groupRestore.bodyTop || 0;
    if (groupRestore.focus) {
      const target = group ? groupBar.querySelector("button") : rows.get(groupRestore.parent)?.node;
      (target || scroll).focus({ preventScroll: true });
    }
    groupRestore = null;
    if (!outgoing) return;
    const ghost = outgoing, sign = group ? 1 : -1;
    const curve = "cubic-bezier(.18,.78,.21,1)";
    groupMotion = ghost.animate([
      { transform: "translate3d(0,0,0)", opacity: 1 },
      { transform: "translate3d(" + (-sign * 32) + "%,0,0)", opacity: 0 }
    ], { duration: 220, easing: curve, fill: "forwards" });
    groupMotion.onfinish = groupMotion.oncancel = () => {
      ghost.remove();
      if (outgoing === ghost) outgoing = groupMotion = null;
    };
    glide(scroll, [
      { transform: "translate3d(" + (sign * 42) + "%,0,0)", opacity: 0 },
      { opacity: .88, offset: .56 },
      { transform: "translate3d(0,0,0)", opacity: 1 }
    ], 285, curve);
    glide(group ? groupBar : sources, [
      { transform: "translate3d(" + sign * 16 + "px,0,0)", opacity: .35 },
      { transform: "translate3d(0,0,0)", opacity: 1 }
    ], 220, curve);
    window.dispatchEvent(new Event("selkies-aggregate-geometry"));
  }

  function renderGroup() {
    const group = state.group;
    if (!group && groupBar.hidden) return;
    sources.hidden = !!group;
    groupBar.hidden = !group;
    list.setAttribute("aria-label", group ? group.title + "内的会话" : "会话列表");
    if (!group) return;
    groupBar.dataset.app = group.app;
    const title = groupBar.querySelector("strong"), status = groupBar.querySelector("small");
    const count = group.loading ? "" : String(group.rows.length);
    if (title.textContent !== group.title) title.textContent = group.title;
    if (status.textContent !== count) status.textContent = count;
    const back = groupBar.querySelector("button");
    label(back, "返回会话列表");
    const platform = groupBar.querySelector('[data-aggregate-action="group_native"]');
    label(platform, "打开" + apps[group.app] + "原生列表");
    const icon = platform.querySelector("img");
    const src = group.app + "-icon.png";
    if (icon.getAttribute("src") !== src) icon.src = src;
  }

  function render() {
    if (!shell) return;
    const enabled = state.enabled;
    if (shell.dataset.aggregate !== (enabled ? "1" : "0")) shell.dataset.aggregate = enabled ? "1" : "0";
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
      moving.get(sweep)?.cancel();
      if (ringTexture) moving.get(ringTexture)?.cancel();
      delete sweep.dataset.cover;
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
    if (rail.dataset.native !== native) rail.dataset.native = native;
    if (native) return;
    const restoreFocus = document.activeElement === resume;
    resume.hidden = true;
    stack.hidden = false;
    renderGroup();
    positionRail();
    renderChats(groupRestore ? "level" : undefined);
    if (groupRestore) finishLevel();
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
          const focusTarget = state.group && app !== "expand" ? "group_native" : app;
          rail.querySelector('[data-aggregate-action="' + focusTarget + '"]').focus({ preventScroll: true });
        }
      }
      returnPosition = null;
    }
    renderAlerts();
  }

  function renderAlerts() {
    if (!rail) return;
    const hasUnread = Boolean(unread.wechat || unread.qq || indexedUnread.size);
    rail.querySelector('[data-aggregate-action="next"]').disabled = state.group ? !nextUnread() : !hasUnread;
    const expand = rail.querySelector('[data-aggregate-action="expand"]');
    expand.dataset.unread = hasUnread ? "1" : "0";
    expand.dataset.quiet = quietUnread.size ? "1" : "0";
  }

  // A delta is relative to exactly one acknowledged snapshot. Reconstruct
  // separately before publishing, including when a poll races a click.
  function mergeDelta(delta, base, tokens) {
    if (delta.base !== base.revision || !Array.isArray(delta.rows)) return null;
    const before = base.conversations || [];
    if (!delta.order && !delta.rows.length) return before;
    const changes = new Map();
    for (const item of delta.rows) {
      if (!item?.id || !item.title || !Object.hasOwn(apps, item.app) || changes.has(item.id)) return null;
      changes.set(item.id, item);
    }
    if (!delta.order) {
      if (delta.rows.some(row => !tokens.has(row.id))) return null;
      return before.map(item => changes.get(item.id) || item);
    }
    if (!Array.isArray(delta.order)) return null;
    const merged = [], seen = new Set();
    for (const span of delta.order) {
      if (typeof span === "string") {
        if (!changes.has(span) || seen.has(span)) return null;
        seen.add(span);
        merged.push(changes.get(span));
      } else {
        if (!Array.isArray(span) || span.length !== 2 || !span.every(Number.isSafeInteger) ||
            span[0] < 0 || span[1] < 1 || span[0] + span[1] > before.length) return null;
        for (let i = span[0]; i < span[0] + span[1]; i++) {
          const item = before[i];
          if (seen.has(item.id)) return null;
          seen.add(item.id);
          merged.push(changes.get(item.id) || item);
        }
      }
    }
    return delta.rows.every(item => seen.has(item.id)) ? merged : null;
  }

  function requireSnapshot() {
    needPictures = true;
    samples.resync++;
  }

  function receiver() {
    // Poll and command responses can arrive in either order. Keep only the
    // in-flight request's immutable base, never a history of chat data.
    const base = state, tokens = byToken;
    return next => sync(next, base, tokens);
  }

  function sync(next, base = state, tokens = byToken) {
    if (!next || typeof next.enabled !== "boolean" || !Array.isArray(next.available) ||
        !Number.isSafeInteger(next.revision) || next.revision <= state.revision) return;
    // Keep the recipient still under a held drag. Avatar deltas are relative
    // to the last rendered revision until release.
    if (dragging && next.enabled && !next.native && !state.native && state.enabled &&
        state.inset === next.inset) {
      if (!deferredSnapshot || next.revision > deferredSnapshot.next.revision) {
        deferredSnapshot = { next, base, tokens };
        // Dwell navigation updates selection without moving the drop zones.
        if (typeof next.active_conversation === "string") markSelected(next.active_conversation);
      }
      return;
    }
    const started = performance.now();
    const delta = next.delta;
    if (delta) {
      const conversations = mergeDelta(delta, base, tokens);
      if (!conversations) return requireSnapshot();
      next = { ...next, conversations };
      delete next.delta;
    }
    // Markers are relative to a verified token. Never restore by title.
    for (const item of delta?.rows || next.conversations || []) {
      if (item.avatar !== true) continue;
      const known = tokens.get(item.id);
      if (!known || known.app !== item.app || typeof known.avatar !== "string") return requireSnapshot();
      item.avatar = known.avatar;
    }
    if (next.group?.reuse === true) {
      if (!delta || !base.group || next.group.id !== base.group.id) return requireSnapshot();
      next.group = base.group;
    }
    if (next.group && (!Array.isArray(next.group.rows) || !Object.hasOwn(apps, next.group.app) ||
        !next.group.id || !next.group.title || next.group.rows.some(row => !row?.id || row.app !== next.group.app))) {
      return requireSnapshot();
    }
    if (delta) samples.delta++;
    else samples.full++;
    const listChanged = next.conversations !== state.conversations;
    if (listChanged) {
      byToken = new Map((next.conversations || []).map(item => [item.id, item]));
      for (const [id, row] of spareRows) if (byToken.get(id) !== row.item) spareRows.delete(id);
    }
    needPictures = false;
    if (next.group?.id !== state.group?.id && shell) changeLevel(next);
    if (next.group?.rows !== state.group?.rows) {
      childTokens = new Map((next.group?.rows || []).map(item => [item.id, item]));
    }
    const changed = state.revision < 0 || next.enabled !== state.enabled;
    const wasReady = state.revision >= 0;
    if (changed) drawer = false;
    const missing = state.launching.filter(app => next.enabled && !next.available.includes(app) &&
      !(next.launching || []).includes(app));
    state = { ...next, launching: next.launching || [] };
    const alerts = listChanged ? new Set() : indexedUnread;
    if (listChanged) {
      quietUnread = new Set();
      for (const item of state.conversations || []) {
        if (item.unread > 0) (item.muted ? quietUnread : alerts).add(item.app);
      }
    }
    const alertsChanged = changed || Object.keys(apps).some(app => alerts.has(app) !== indexedUnread.has(app));
    indexedUnread = alerts;
    render();
    record("sync", started);
    if (alertsChanged) hooks?.unreadChanged?.();
    if (changed && next.enabled) {
      restorePlatformIcons();
      if (!ringTexture && !reduceMotion?.matches) window.requestIdleCallback?.(() => {
        if (state.enabled && !document.hidden && !reduceMotion?.matches) ringTexture ||= ringPattern();
      });
    }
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
  let viewer = "", sequence = 0, interaction = 0;
  function cancelNavigation() {
    if (!navigation || navigation.cancelled) return;
    navigation.cancelled = true;
    if (navigation.controller) navigation.controller.abort();
    window.fetch(hooks.url, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      signal: AbortSignal.timeout(2500),
      body: JSON.stringify({ action: "cancel_open", id: navigation.id, ...navigation.identity })
    }).catch(() => {});
  }

  // Serialize mutations. During a round trip retain only the latest choice,
  // but don't let a trailing interaction override an explicit exit request.
  async function send(command, point = null, requested = performance.now()) {
    if (busy) {
      if (pendingAction === "leave" || queued?.action === "leave") return;
      if (command.action === "open" && command.id === openingId && !navigation?.cancelled) {
        if (queued?.action === "open") queued = null;
        clearTimeout(navigation?.preempt);
        if (navigation) navigation.preempt = 0;
        return;
      }
      if (navigation && command.id !== navigation.id) {
        if (command.action === "open" && navigation.controller) {
          // Coalesce a burst locally. The next sequence also supersedes the
          // old intent server-side, even if it arrives before the first one.
          const prior = navigation;
          prior.preempt ||= setTimeout(() => {
            if (navigation !== prior || queued?.action !== "open") return;
            prior.cancelled = true;
            prior.controller.abort();
            samples.skipped++;
          }, prior.sent && !prior.locating ? 125 : 44);
        } else cancelNavigation();
      }
      queued = command;
      queuedAt = requested;
      queuedPoint = point;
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
    const gesture = interaction;
    const item = openingId && (state.group ? childTokens : byToken).get(openingId);
    const pending = item && rows.get(openingId);
    const destination = item?.app || command.app;
    const switching = item && (command.id !== state.active_conversation || sweep.dataset.cover === "1");
    if (pending) pending.node.dataset.opening = "1";
    const locating = item && !state.group && (item.supplemental ||
      state.coverage?.[item.app]?.backfill === "running");
    const modern = state.protocol === 2;
    if (openingId && modern) {
      viewer ||= Array.from(crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, "0")).join("");
      navigation = { id: command.id, identity: { viewer, seq: ++sequence },
        controller: new AbortController() };
    }
    const cover = switching && point && !frame.hidden && !document.hidden &&
      !reduceMotion?.matches && typeof sweep.animate === "function";
    if (openingId && !cover && !moving.has(sweep)) delete sweep.dataset.cover;
    let reveal = false;

    if (locating && pending) {
      navigation ||= { id: command.id, cancelled: false };
      pending.node.setAttribute("aria-busy", "true");
      // A quick jump should keep the original preview in place.
      navigation.timer = window.setTimeout(() => pending.node.dataset.locating = "1", 550);
    }
    const operation = navigation;
    const timeout = AbortSignal.timeout(locating ? 25000 : 6500);
    const expire = () => operation.controller.abort();
    if (operation?.controller) timeout.addEventListener("abort", expire, { once: true });
    try {
      if (cover) {
        await coverChat(destination, point);
        // A newer choice during the cover has not sent a native click yet.
        if (operation?.cancelled) return;
        if (queued?.action === "open") {
          samples.skipped++;
          return;
        }
      }
      const receive = receiver();
      if (operation) {
        operation.sent = true;
        operation.locating = locating;
      }
      const response = await window.fetch(hooks.url, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest",
          ...(modern ? { "X-Selkies-Delta": "2" } : {}),
          ...(!needPictures && state.enabled ? { "X-Selkies-Avatar-Revision": String(state.revision) } : {}) },
        signal: operation?.controller?.signal || timeout,
        body: JSON.stringify(operation?.identity ?
          { ...command, ...operation.identity, focus_input: true } : command)
      });
      const result = await response.json();
      if (operation?.cancelled) return;
      // A delayed response from an intermediate row must not re-order
      // the rail or steal editor focus before the last choice runs.
      if (command.action === "open" && queued?.action === "open" &&
          !result.native_only && !result.opened_page) return;
      receive(result.aggregate);
      if (queued && !result.ok) return;
      if (!response.ok || !result.ok || !result.aggregate) {
        const recoverable = ["locate_failed", "interrupted", "open_failed", "conversation_gone"].includes(result.error);
        hooks.notice(errors[result.error] || "无法切换模式，请检查服务端版本后重试", !recoverable);
      } else if (["open", "focus", "native", "launch"].includes(command.action)) {
        const openedPage = command.action === "open" && (result.opened_page === true || result.native_only === true);
        if (result.native_only) hooks.notice("会话入口已变化，已打开原生窗口，请在客户端中选择。");
        const arrived = result.aggregate.active === destination && (command.action !== "open" ||
          openedPage || result.aggregate.active_conversation === command.id);
        if (arrived && !openedPage && command.action !== "launch") {
          hooks.acknowledge?.(destination, result.read_through);
          if (openingId && !queued && state.active_conversation === openingId && state.active === destination &&
              !state.native && !document.hidden && visible && !dragging && !needPictures && gesture === interaction) {
            record("open", requested);
            hooks.focusInput?.();
          }
        }
        reveal = cover && arrived && (openedPage || state.active_conversation === command.id);
        if (!openedPage || !state.group) drawer = false;
        if (command.action === "launch" && state.launching.includes(command.app)) {
          hooks.notice("正在启动" + apps[command.app]);
        }
      } else if (command.action === "enter" || command.action === "leave") {
        if (state.enabled === (command.action === "enter")) {
          const text = state.enabled ? "已进入聚合模式" : "已返回桌面模式";
          hooks.notice(text + (result.aggregate.persistence_error === true ? "，偏好暂未保存" : ""));
        }
      } else if (command.action === "refresh" || command.action === "group_refresh") {
        hooks.notice("已请求刷新会话");
      }
    } catch (error) {
      if (operation?.cancelled || queued?.action === "open") return;
      cancelNavigation();
      if (locating && (timeout.aborted || error?.name === "TimeoutError")) hooks.notice(errors.locate_failed);
      else hooks.notice("暂时无法确认窗口状态，请检查连接后重试", true);
    } finally {
      if (operation?.controller) timeout.removeEventListener("abort", expire);
      clearTimeout(operation?.preempt);
      if (pending) delete pending.node.dataset.opening;
      const current = rows.get(openingId);
      if (current && current !== pending) delete current.node.dataset.opening;
      if (locating && pending) {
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
      if (cover && sweep.dataset.cover) {
        if (reveal && !followup && !frame.hidden && !document.hidden && !reduceMotion?.matches) {
          revealChat();
        } else if (followup?.action !== "open") {
          delete sweep.dataset.cover;
        }
      }
      if (followup && (state.enabled || followup.action === "enter")) send(followup, queuedPoint, queuedAt);
      else {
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
      choice.onclick = event => {
        const point = clickPoint(event, choice);
        closeMenu(true);
        action(point);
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
        add("chat", item.collection ? "打开原生页面" : item.unread ? "打开并阅读" : "打开会话", point => send({ action: "open", id: item.id }, point));
        add("copy", "复制会话名称", () => copyText(item.title));
        add("copy", "复制消息摘要", () => copyText(item.preview), !item.preview);
        add("enter", "打开" + apps[item.app] + "原生列表", () => select(item.app, false));
        menu.appendChild(document.createElement("hr"));
      }
      if (state.group) add("back", "返回会话列表", () => run("group_back"));
      add("next", "下一条未读", () => run("next"), state.group ? !nextUnread() :
        !unread.wechat && !unread.qq && !nextUnread());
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
      send({ action, id: target.dataset.conversation }, clickPoint(event, target));
    } else if (action === "group_back") {
      backToChats();
    } else if (action === "group_native" && state.group) {
      select(state.group.app, false);
    } else if (action === "settings") {
      drawer = false;
      render();
      if (hooks.settings(target) === false) hooks.notice("暂时无法打开妙妙小工具，请稍后重试", true);
    } else if (action === "refresh") {
      restorePlatformIcons();
      send(state.group ? { action: "group_refresh", id: state.group.id } : { action });
    } else if (action === "next") {
      const row = nextUnread();
      if (row) {
        search.value = "";
        filterRows();
        revealRow(filtered.indexOf(row));
        send({ action: "open", id: row.id }, clickPoint(event, target));
      } else if (!state.group) {
        const pending = Object.keys(apps).filter(app => unread[app]);
        const app = pending.find(app => state.active !== app) || pending[0];
        if (app) select(app, false);
      }
    } else if (Object.hasOwn(apps, action)) {
      select(action, true);
    }
  }

  function backToChats() {
    if (state.group && !state.native && pendingAction !== "group_back") {
      send({ action: "group_back", id: state.group.id });
    }
  }

  function handleKeys(event) {
    event.stopPropagation();
    if (state.group && event.altKey && event.key === "ArrowLeft" && !event.isComposing &&
        !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      backToChats();
      return;
    }
    if (event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey ||
        event.metaKey || event.shiftKey && event.key !== "Tab") return;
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
      } else if (state.group) backToChats();
      else if (drawer) dismissDrawer();
      else event.target.blur();
      return;
    }
    if (!searching && event.target !== scroll && !list.contains(event.target)) return;
    const entries = filtered;
    if (!entries.length) return;
    if (searching && event.key === "Enter") {
      event.preventDefault();
      revealRow(0)?.click();
      return;
    }
    if (!["ArrowUp", "ArrowDown", "Home", "End", "Tab"].includes(event.key)) return;
    if (event.key === "Tab") {
      const edge = event.shiftKey ? list.firstElementChild : list.lastElementChild;
      if (event.target !== edge || (event.shiftKey ? !firstMounted : mountedEnd === entries.length)) return;
    }
    if (searching && (event.key === "Home" || event.key === "End")) return;
    event.preventDefault();
    const index = entries.findIndex(item => item.id === event.target.dataset.conversation);
    const next = event.key === "Home" || (searching && event.key === "ArrowDown") ? 0 :
      event.key === "End" || searching ? entries.length - 1 :
      event.target === scroll ? Math.min(entries.length - 1, Math.ceil(scroll.scrollTop / pitch)) :
      (index + (event.key === "ArrowUp" || event.shiftKey ? -1 : 1) + entries.length) % entries.length;
    revealRow(next)?.focus({ preventScroll: true });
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
    sweep.id = "selkies-aggregate-ripple";
    sweep.setAttribute("aria-hidden", "true");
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
    // A held remote drag must never turn a row, label or avatar into
    // a second, local HTML drag source.
    rail.addEventListener("dragstart", event => {
      if (event.target.closest?.(".aggregate-chat")) event.preventDefault();
    }, true);
    rail.className = "allow-native-input";
    rail.setAttribute("aria-label", "聚合会话");
    rail.innerHTML = button("resume", "返回聚合", "返回聚合") + '<div class="aggregate-stack">' +
      '<span class="aggregate-status-slot" aria-hidden="true"></span>' +
      '<header>' + button("fold", "SNSBOX · 收起侧栏", snsbox) + button("expand", "展开侧栏", snsbox) +
      '<label class="aggregate-search-field">' + svg("search") +
      '<input class="aggregate-search allow-native-input" type="search" placeholder="搜索" ' +
      'autocomplete="off" autocorrect="off" spellcheck="false" aria-label="搜索会话"></label>' +
      button("settings", "打开妙妙小工具", svg("settings")) + '</header>' +
      '<div class="aggregate-body">' +
      '<div class="aggregate-sources" role="group" aria-label="来源与原生会话列表">' +
      Object.keys(apps).map(app => button(app, apps[app],
        '<img alt="" src="' + app + '-icon.png" draggable="false">' +
        '<span class="aggregate-caption"><span>' + apps[app] + '</span> <small></small></span>')).join("") +
      '</div><div class="aggregate-groupbar" hidden>' +
      button("group_back", "返回会话列表", svg("back") + "<strong></strong><small></small>") +
      button("group_native", "打开原生列表", '<img alt="" draggable="false">') +
      '</div><div class="aggregate-pages"><div class="aggregate-list">' +
      '<div class="aggregate-chats" role="group" aria-label="会话列表"></div>' +
      '<p class="aggregate-help" role="status"></p></div></div>' +
      '<footer><div class="aggregate-utilities"><div class="aggregate-dock-slot"></div>' +
      '<a data-aggregate-action="mail" href="https://mail.qq.com/" target="_blank" rel="noopener noreferrer" ' +
      'referrerpolicy="no-referrer" draggable="false" aria-label="打开 QQ 邮箱网页版（新窗口）" title="打开 QQ 邮箱网页版（新窗口）">' +
      svg("mail") + '</a>' +
      button("next", "下一个未读会话或应用提醒", svg("next")) +
      button("refresh", "刷新会话", svg("refresh")) + '</div>' +
      '<div id="selkies-aggregate-health" role="img" aria-label="传输、节流和画面状态">' +
      '<span class="selkies-stream-health-dot selkies-stream-health-drop"></span><i></i>' +
      '<span class="selkies-stream-health-dot selkies-stream-health-stall"></span></div></footer></div></div>';
    sources = rail.querySelector(".aggregate-sources");
    groupBar = rail.querySelector(".aggregate-groupbar");
    stack = rail.querySelector(".aggregate-stack");
    body = rail.querySelector(".aggregate-body");
    resume = rail.querySelector('[data-aggregate-action="resume"]');
    search = rail.querySelector(".aggregate-search");
    scroll = rail.querySelector(".aggregate-list");
    scroll.tabIndex = -1;
    list = rail.querySelector(".aggregate-chats");
    empty = rail.querySelector(".aggregate-help");
    mountMenu();
    search.addEventListener("input", () => renderChats("search"));
    scroll.addEventListener("scroll", () => {
      if (!rail.hidden && !state.native) renderWindow(scroll.scrollTop);
    }, { passive: true });
    if (window.ResizeObserver) {
      new ResizeObserver(([entry]) => {
        const { width, height } = entry.contentRect;
        if (!width || !height || width === visibleWidth && height === visibleHeight) return;
        visibleWidth = width;
        visibleHeight = height;
        if (state.enabled && !state.native) renderChats("resize");
      }).observe(scroll);
    }
    rail.addEventListener("click", handleClick);
    rail.addEventListener("error", retryPlatformIcon, true);
    rail.addEventListener("load", rememberPlatformIcon, true);
    rail.addEventListener("keydown", handleKeys);
    // Intercept the browser Back button only inside an active collection.
    // Keep the corresponding release local even if a fast reply already arrived.
    let sideBack = false;
    for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "auxclick"]) {
      window.addEventListener(type, event => {
        if (event.button !== 3) return;
        if (type === "pointerdown" || type === "mousedown") {
          sideBack = !!(state.group && visible && !state.native && !document.querySelector(".sidebar.is-open"));
        }
        if (!sideBack) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (type === "pointerup" || type === "mouseup") backToChats();
        if (type === "auxclick") sideBack = false;
      }, true);
    }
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
        // A keystroke on the row while it is still opening must not leave
        // focus stuck there. Never forward it to the previously active chat.
        if (type === "keydown" && openingId && event.target?.dataset?.conversation === openingId &&
            (event.key?.length === 1 || event.isComposing)) return;
        interaction++;
        if ((!rail.contains(event.target) || event.key === "Escape" || event.target === search) && (navigation || queued)) {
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
        interaction++;
        if (queued?.action === "open") queued = null;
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
    init, sync, receiver, toggle, setMode, select, metrics,
    get protocol() { return state.protocol; },
    serverMetrics(value) { if (value) samples.server = value; },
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
        rail.getBoundingClientRect().width >= minRailWidth ? state.active : "";
    },
    get revision() { return needPictures ? -1 : state.revision; },
    visibleRows(limit) {
      // Folders can be opened but cannot receive forwarded files.
      const targets = visibleRows(limit);
      for (const node of targets.keys()) {
        if (rows.get(node.dataset.conversation)?.item.collection) targets.delete(node);
      }
      return targets;
    },
    setDragging(active) {
      if (active === dragging) return;
      dragging = active;
      if (active) {
        finishGroupMotion();
        closeMenu();
        for (const [node, motion] of moving) {
          if (list?.contains(node)) motion.cancel();
        }
      } else if (deferredSnapshot) {
        const { next, base, tokens } = deferredSnapshot;
        deferredSnapshot = null;
        sync(next, base, tokens);
      }
    },
    isMutedEvent(event) {
      if (!state.enabled || !event) return false;
      if (typeof event.muted === "boolean") return event.muted;
      if (!event.title || event.title === apps[event.app]) return false;
      const match = row => row.app === event.app && row.title === event.title;
      const matches = (state.conversations || []).filter(match);
      if (state.group?.app === event.app) matches.push(...state.group.rows.filter(match));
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
