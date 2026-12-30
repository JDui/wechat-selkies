// Offline layout and interaction probe. Requires Playwright with Chromium.
// All network calls are intercepted. Never attaches to a live desktop.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const root = process.env.AGGREGATE_SOURCE_DIR || path.join(__dirname, "../root/usr/share/selkies/selkies-dashboard/src");
const bundle = fs.readFileSync(path.join(root, "../assets/index-CzFxBFXa.js"), "utf8");
const endInput = bundle.indexOf("class Ay{", bundle.indexOf("class iu{"));
assert(endInput > 0, "shipped input class not found");
const menu = "#selkies-aggregate-menu";
const action = name => '[data-aggregate-action="' + name + '"]';
const chat = id => '[data-conversation="' + id + '"]';
const icon = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 18 18"><rect width="18" height="18" rx="5" fill="COLOR"/><circle cx="9" cy="9" r="5" fill="white"/></svg>';
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<link rel="stylesheet" href="selkies-typography.css"><link rel="stylesheet" href="selkies-aggregate.css">
<style>body{margin:0} #videoCanvas,#overlayInput{position:absolute;inset:0;width:100%;height:100%;
box-sizing:border-box}#overlayInput{opacity:0}</style>
<script src="selkies-aggregate.js"></script>
<script>
  // The banner is shared with stream and browser diagnostics. Observe every
  // aggregate callback, even if another activity wins the next paint.
  window.aggregateEffects = [];
  const initializeAggregate = window.selkiesAggregate.init;
  window.selkiesAggregate.init = (dock, hooks) => {
    const observed = { ...hooks };
    for (const name of ["notice", "acknowledge", "focusInput"]) {
      observed[name] = (...args) => {
        window.aggregateEffects.push([name, ...args]);
        return hooks[name](...args);
      };
    }
    return initializeAggregate(dock, observed);
  };
</script>
<script src="selkies-canvas-rendering.js"></script>
<script src="selkies-runtime-overrides.js"></script><script src="selkies-dock-download.js"></script>
</head><body><canvas id="videoCanvas" width="1280" height="720"></canvas><textarea id="overlayInput"></textarea><input type="text" id="keyboard-input-assist" aria-hidden="true" style="position:absolute; left:-9999px; width:1px; height:1px; opacity:0"></body></html>`;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
    const errors = [];
    page.on("pageerror", error => { errors.push(error.message); console.error(error); });
    page.setDefaultTimeout(4000);
    await page.addInitScript(() => {
      window.selkiesPreferences = { load: async () => ({ bottom_action_clipboard_buttons_enabled: true }),
        save() {} };
      window.copied = "";
      Object.defineProperty(navigator, "clipboard", { value: {
        readText: async () => "工作室", writeText: async text => { window.copied = text; }
      } });
    });
    const rows = [
      ["wechat", "设计协作", "[有人@我] 林夏：样片到了", 2],
      ["qq", "星图工作室", "小满：[QQ红包] 恭喜", 1],
      ["wechat", "周末摄影", "[群公告] 集合时间", 1],
      ["qq", "阿远", "今天聊聊红包封面 <b>普通文字</b>", 0],
      ["qq", "小满", "收到", 9],
      ["wechat", "日落计划", "阿远：明天下午见", 0],
      ["qq", "素材共享", "林夏：[文件] 样片.zip", 0],
      ["wechat", "后期讨论组", "小满：调色完成了", 0],
      ["qq", "器材交流", "阿远：试了新镜头", 0]
    ].map(([app, title, preview, unread], index) => ({ id: String(index), title, preview,
      time: "10:" + (55 - index), app, unread, muted: index === 4 }));
    rows[1].unread_dot = true;
    rows[4].unread = 99;
    rows[4].unread_plus = true;
    const state = { enabled: true, revision: 1, inset: 300 / 1280, expanded: true, active: "wechat",
      active_conversation: "0", available: ["wechat", "qq"], launching: [], sources: { qq: "partial", wechat: "ready" },
      coverage: { qq: { read: 5, kind: "partial" }, wechat: { read: 4, kind: "unknown" } }, conversations: rows };
    let latest = 2;
    const events = [{ app: "wechat", id: 1 }, { app: "qq", id: 2 }];
    const commands = [];
    let rejectOpen = false, dock, dropState = {}, lag = 0;
    await page.route("**/*", async route => {
      const request = route.request(), url = new URL(request.url()), file = url.pathname.slice(1);
      if (!file) return route.fulfill({ contentType: "text/html", body: html });
      if (/^selkies-[a-z-]+\.(js|css)$/.test(file)) return route.fulfill({
        contentType: file.endsWith("js") ? "application/javascript" : "text/css",
        body: fs.readFileSync(path.join(root, file)) });
      if (file === "qq-icon.png" && url.searchParams.has("retry")) return route.fulfill({ status: 503, body: "" });
      if (file.endsWith("icon.png")) return route.fulfill({ contentType: "image/svg+xml",
        body: icon.replace("COLOR", file.startsWith("qq") ? "#2462dc" : "#00ae68") });
      if (file.endsWith("/dock-download/geometry")) {
        dock = request.postDataJSON();
        return route.fulfill({ json: { ok: true, ...dropState } });
      }
      if (file.endsWith("/aggregate")) {
        const cmd = request.postDataJSON();
        commands.push(cmd);
        if (cmd.action === "open" && rejectOpen) {
          return route.fulfill({ json: { ok: false, error: "open_failed", aggregate: state } });
        }
        if (cmd.action === "open") {
          if (lag) await new Promise(resolve => setTimeout(resolve, lag));
          const item = state.conversations.find(row => row.id === cmd.id);
          if (item.title === "群助手" || item.title === "公众号") {
            state.native = state.active = item.app;
            state.active_conversation = "";
            state.revision++;
            return route.fulfill({ json: { ok: true, opened_page: true, aggregate: state } });
          }
          item.unread = 0;
          state.active = item.app;
          state.active_conversation = item.id;
        }
        if (cmd.action === "sidebar") {
          state.expanded = cmd.expanded;
          state.inset = (cmd.expanded ? 300 : 68) / 1280;
        }
        if (cmd.action === "native") state.native = state.active = cmd.app;
        if (cmd.action === "resume") state.native = "";
        state.revision++;
        return route.fulfill({ json: { ok: true, aggregate: state, read_through: latest } });
      }
      if (file.endsWith("/pull") && file.includes("notifications")) {
        return route.fulfill({ json: { ok: true, aggregate: state, events: events.filter(e =>
          e.id > Number(url.searchParams.get("since"))), latest_id: latest } });
      }
      return route.fulfill({ json: { ok: true } });
    });
    await page.goto("http://localhost/");
    await page.waitForSelector(chat(0));
    async function sync(update) {
      Object.assign(state, update);
      state.revision++;
      await page.evaluate(value => window.selkiesAggregate.sync(value), state);
    }
    async function screenshot(name) {
      if (process.env.AGGREGATE_SCREENSHOTS) {
        await page.waitForTimeout(480);
        await page.screenshot({ path: path.join(process.env.AGGREGATE_SCREENSHOTS, name + ".png") });
        if (["forward", "bottom-drop", "expand-tab"].includes(name)) {
          await page.screenshot({ path: path.join(process.env.AGGREGATE_SCREENSHOTS, name + "-detail.png"),
            clip: name === "expand-tab" ? {x: 0, y: 0, width: 110, height: 132} :
              {x: 0, y: name === "forward" ? 100 : 633, width: 300, height: name === "forward" ? 122 : 87} });
        }
      }
    }
    const probe = require("./aggregate_browser_performance");
    const context = { page, sync, state, chat, commands, setLag(value) { lag = value; },
      setFailure(value) { rejectOpen = value; } };
    if (process.env.AGGREGATE_BENCHMARK === "1") {
      await probe.benchmark(context);
      assert.deepEqual(errors, []);
      return;
    }
    const visible = selector => page.locator(selector).isVisible();
    const markers = await page.locator(".aggregate-preview strong").allTextContents();
    assert.deepEqual(markers, ["[有人@我]", "[QQ红包]", "[群公告]"]);
    assert.equal(await page.locator(".aggregate-preview b").count(), 0);
    rows[3].preview = "今天聊聊红包封面";
    await sync({});
    const colors = await page.locator(".aggregate-chat-title").evaluateAll(nodes =>
      nodes.map(node => getComputedStyle(node).color));
    assert.notEqual(colors[0], colors[1]);
    const layout = () => page.evaluate(() => {
      const box = selector => document.querySelector(selector).getBoundingClientRect();
      const speed = box("[data-network=speed]"), rtt = box("[data-network=latency]");
      const field = box(".aggregate-search-field"), input = box(".aggregate-search");
      return { left: box(".aggregate-stack").left, padding: input.left - field.left,
        lines: speed.top === rtt.top, railWidth: box("#selkies-aggregate-rail").width,
        frame: box("#selkies-aggregate-frame").left, status: box("#selkies-aggregate-health").width,
        aligned: box('[data-dock-action="client-to-remote"]').top === box('[data-aggregate-action="refresh"]').top };
    });
    await page.mouse.move(100, 220);
    const initial = await layout();
    assert(initial.lines && initial.aligned && initial.status > 100 && initial.left === 0);
    assert.equal(initial.frame, initial.railWidth);
    const statusSlot = await page.locator(".aggregate-status-slot").boundingBox();
    const foldControl = await page.locator(action("fold")).boundingBox();
    const searchField = await page.locator(".aggregate-search-field").boundingBox();
    const leftGap = foldControl.x - (statusSlot.x + statusSlot.width);
    const rightGap = searchField.x - (foldControl.x + foldControl.width);
    assert(leftGap >= 2 && Math.abs(leftGap - rightGap) < .5);
    for (const selector of [action("fold") + " .aggregate-brand", ".aggregate-search-field", action("settings")]) {
      const bounds = await page.locator(selector).boundingBox();
      assert.equal(bounds.y + bounds.height / 2, statusSlot.y + statusSlot.height / 2);
    }
    const stack = page.locator("#selkies-aggregate-rail .aggregate-stack");
    assert.equal(await stack.evaluate(node => getComputedStyle(node).borderRadius), "21px");
    assert.equal(initial.frame - await stack.evaluate(node => node.getBoundingClientRect().right), 4);
    assert.equal(await page.textContent('.aggregate-sources [data-app="qq"] small'), "5 项");
    await screenshot("wide");
    const refreshDock = async () => {
      const pending = page.waitForResponse(response => response.url().endsWith("/dock-download/geometry"));
      await page.evaluate(() => window.dispatchEvent(new Event("selkies-aggregate-geometry")));
      await pending;
      await page.waitForFunction(() => document.querySelector(".aggregate-utilities").dataset.download !== undefined);
    };
    await refreshDock();
    const buttons = await page.locator(".aggregate-utilities :is(button,a):visible").evaluateAll(nodes =>
      nodes.map(n => { const b = n.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; }));
    const hit = (box, [x, y]) => box && x >= box[0] && x < box[0]+box[2] && y >= box[1] && y < box[1]+box[3];
    assert.equal(buttons.length, 5);
    assert(buttons.every(point => hit(dock.rect, point)));
    assert(dock.rect[3] <= 44 && dock.rect[1] > 600);
    assert(!hit(dock.rect, [130, 145]) && !hit(dock.rect, [130, 710]));
    const target = await page.locator(chat(1)).boundingBox();
    assert.equal(dock.forward.rows.length, 0, "idle pages must not lease stale recipients");
    const grid = await page.evaluate(() => [document.documentElement, document.body].map(
      node => getComputedStyle(node).backgroundImage));
    assert(grid.every(value => value.includes("linear-gradient")));
    const badgeColors = await page.locator(".aggregate-unread:visible").evaluateAll(nodes =>
      nodes.map(node => getComputedStyle(node).backgroundColor));
    assert.equal(badgeColors.at(-1), "rgb(119, 123, 130)");
    assert.equal(badgeColors[0], "rgb(216, 30, 71)");
    assert.equal(await page.getAttribute(action("qq"), "data-unread"), "1");
    const qqDot = page.locator(chat(1) + " .aggregate-unread");
    assert.equal(await qqDot.textContent(), "");
    assert.equal((await qqDot.boundingBox()).width, 8);
    assert.equal(await page.textContent(chat(4) + " .aggregate-unread"), "99+");
    assert.deepEqual(await page.evaluate(() => ["小满", "星图工作室", "QQ"].map(title =>
      window.selkiesAggregate.isMutedEvent({ app: "qq", title }))), [true, false, false]);

    // Simulate a physical drag on the real input layer. A change to the
    // conversation order must wait until the receiver's release grace ends.
    await page.mouse.move(756, 340);
    await page.mouse.down();
    dropState = { phase: "forward-target", target: "1", hover_state: "waiting", hover_ms: 960, hover_total_ms: 1200 };
    await page.mouse.move(target.x+26, target.y+24);
    await page.waitForSelector(chat(1) + '[data-drop="1"][data-dwell]');
    const progress = expected => page.waitForFunction(([selector, value]) => {
      const row = document.querySelector(selector);
      return row && Math.abs(parseFloat(row.style.getPropertyValue("--dwell-progress")) - value) < .001;
    }, [chat(1), expected]);
    await progress(.2);
    dropState.hover_ms = 360;
    await progress(.7);
    assert(!await page.locator(chat(1)).getAttribute("data-countdown"));
    assert(!await page.locator(chat(1) + " .aggregate-preview").getAttribute("data-drop-hint"));
    assert.equal(await page.locator(chat(1)).evaluate(row => getComputedStyle(row, "::after").content), '""');
    assert.equal(dock.forward.rows.find(row => hit(row, [target.x+22, target.y+22]))[4], "1");
    assert(!dock.forward.rows.some(row => buttons.some(point => hit(row, point))));
    const reordered = [rows[1], rows[0], ...rows.slice(2)];
    await sync({ conversations: reordered });
    assert.equal(await page.locator(".aggregate-chat").first().getAttribute("data-conversation"), "0");
    await screenshot("forward");
    dropState = { phase: "target" };
    await page.mouse.move(...buttons[2]);
    await page.waitForSelector('.aggregate-utilities[data-download="拖入以下载到本机"]');
    assert(!await visible(chat(1) + '[data-drop="1"]'));
    assert(!await visible("#selkies-dock-drop-label"));
    await screenshot("bottom-drop");
    dropState = {};
    await page.mouse.up();
    await page.waitForFunction(() => document.querySelector(".aggregate-chat").dataset.conversation === "1");
    await sync({ conversations: rows });
    await page.waitForFunction(() => !document.querySelector(".aggregate-chat").getAnimations().length);

    await sync({ inset: 200 / 1280 });
    const narrow = await layout();
    assert(narrow.padding >= 12 && narrow.lines && narrow.aligned);
    await screenshot("compact");
    await sync({ inset: 300 / 1280 });
    await page.click(chat(1), { button: "right", position: { x: 238, y: 38 } });
    assert(await visible(menu));
    assert.equal(commands.length, 0);
    await screenshot("menu");
    if (process.env.AGGREGATE_SCREENSHOTS) {
      await page.screenshot({ path: path.join(process.env.AGGREGATE_SCREENSHOTS, "aggregate-2124-menu.png"),
        clip: { x: 0, y: 0, width: 448, height: 720 } });
    }
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    assert.equal(await page.evaluate(() => window.copied), rows[1].title);
    await page.focus(chat(1));
    await page.keyboard.press("Shift+F10");
    assert(await visible(menu));
    await page.keyboard.press("Escape");
    assert(!await visible(menu));
    await page.click(".aggregate-search", { button: "right" });
    await page.getByRole("menuitem", { name: "粘贴" }).click();
    await page.waitForFunction(() => document.querySelector(".aggregate-search").value === "工作室");
    assert.equal(await page.locator(".aggregate-chat:visible").count(), 1);
    await page.keyboard.press("Escape");
    await page.click("#overlayInput", { button: "right" });
    assert(!await visible(menu));
    const next = page.locator(action("next"));
    rejectOpen = true;
    await next.click();
    await page.waitForFunction(() => !window.selkiesAggregate.busy);
    assert(await visible(chat(1) + " .aggregate-unread"));
    const failure = page.locator('#selkies-activity-banner[data-open="1"] .selkies-activity-banner-title')
      .filter({ hasText: /未确认切换|会话位置已变/ });
    await failure.waitFor({ state: "visible" });
    assert.match(await failure.textContent(), /未确认切换/);
    rejectOpen = false;
    await next.click();
    await page.waitForSelector(chat(1) + '[aria-pressed="true"]');
    assert.equal(await page.getAttribute(action("qq"), "data-unread"), "0");
    assert.equal(await page.getAttribute(action("qq"), "data-quiet"), "1");
    assert.equal(await page.locator(action("qq")).evaluate(node => getComputedStyle(node, "::after").backgroundColor),
      "rgb(133, 137, 144)");
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "1");
    assert.equal(await page.getAttribute("#selkies-aggregate-ripple", "data-app"), "qq");
    await next.click();
    await page.waitForSelector(chat(2) + '[aria-pressed="true"]');
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "1");
    await next.click();
    await page.waitForFunction(() => !window.selkiesAggregate.busy);
    assert(await next.isDisabled());
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "0");
    assert.deepEqual(commands.map(cmd => cmd.id), ["1", "1", "2", "0"]);
    assert(!/未读/.test(await page.title()));

    // A QQ page can open without selecting a conversation. Preserve the
    // unread badge, leave the keyboard alone and clear the pending indicator.
    const earlier = await page.evaluate(() => window.aggregateEffects.splice(0));
    assert(earlier.some(([name, message]) => name === "notice" && /未确认切换/.test(message)));
    assert(earlier.some(([name]) => name === "acknowledge"));
    for (const [title, row] of [["群助手", rows[1]], ["公众号", rows[0]]]) {
      await sync({ protocol: 2, conversations: [{ ...row, id: "page", title, unread: 3 }, ...rows] });
      await page.click(chat("page"));
      await page.waitForFunction(() => !window.selkiesAggregate.busy);
      assert.equal(commands.at(-1).id, "page");
      await page.waitForSelector(action("resume"));
      assert(!await visible("#selkies-aggregate-frame"));
      await page.click(action("resume"));
      await page.waitForSelector(chat("page"));
      assert.equal(await page.getAttribute(chat("page"), "data-opening"), null);
      assert.equal(await page.getAttribute(chat("page"), "aria-pressed"), "false");
      assert.equal(await page.textContent(chat("page") + " .aggregate-unread"), "3");
      assert.notEqual(await page.evaluate(() => document.activeElement.id), "keyboard-input-assist");
      assert.deepEqual(await page.evaluate(() => window.aggregateEffects), []);
      assert(!await failure.isVisible());
    }
    await sync({ conversations: rows, active: "wechat", active_conversation: "0", protocol: 1 });

    // Reconnecting can briefly serve a PIN page at the platform icon URL.
    // Reuse the already verified local badge even if its network retry fails.
    const badge = page.locator(chat(1) + " .aggregate-platform");
    await badge.evaluate(node => { node.src = "qq-icon.png?retry=3"; });
    await page.waitForFunction(selector => {
      const node = document.querySelector(selector);
      return node.src.startsWith("data:image/png") && node.naturalWidth === 48;
    }, chat(1) + " .aggregate-platform");

    // A recycled or broken picture must not replace a valid, decoded image.
    // Generate two synthetic data URIs locally, never contact an avatar host.
    const [first, second] = await page.evaluate(() => ["#183466", "#327456"].map(color => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 8;
      const context = canvas.getContext("2d");
      context.fillStyle = color;
      context.fillRect(0, 0, 8, 8);
      return canvas.toDataURL();
    }));
    const portrait = page.locator(chat(1) + " .aggregate-portrait");
    const expectImage = async src => page.waitForFunction(({ selector, src }) => {
      const image = document.querySelector(selector);
      return image.src === src && !image.hidden && image.naturalWidth > 0;
    }, { selector: chat(1) + " .aggregate-portrait", src });
    rows[1].avatar = first;
    await sync({});
    await expectImage(first);
    rows[1].avatar = true;
    rows[1].preview = "有人@了你，收到请回复";
    await sync({});
    await expectImage(first);
    assert.equal(await page.textContent(chat(1) + " strong"), "有人@了你");
    rows[1].avatar = "data:image/png;base64,AA==";
    await sync({});
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expectImage(first);
    rows[1].avatar = second;
    await sync({});
    await expectImage(second);
    rows[1].avatar = null;
    await sync({});
    assert(!await portrait.isVisible());
    assert(await visible(chat(1) + " .aggregate-initial"));

    // Test the two cursor modes used by Selkies. No simulated movement is
    // forwarded to the remote input by the local presentation code.
    await page.addScriptTag({ type: "module", content: bundle.slice(0, endInput) + "\nwindow.TestInput = iu;" });
    await page.waitForFunction(() => typeof window.TestInput === "function");
    await page.evaluate(async image => {
      window.sent = [];
      const input = window.streamInput = new window.TestInput(document.getElementById("overlayInput"),
        message => window.sent.push(message));
      input._cursorBase64Data = image.split(",")[1];
      input._cursorImageBitmap = await createImageBitmap(await (await fetch(image)).blob());
      input._rawHotspotX = 2.5;
      input._rawHotspotY = 3.5;
      input.attach_context();
    }, first);
    await page.mouse.move(100, 220);
    assert.deepEqual(await page.evaluate(() => {
      const canvas = window.streamInput.cursorDiv;
      return [getComputedStyle(document.querySelector(".aggregate-chat")).cursor,
        getComputedStyle(canvas).display, canvas.style.transform];
    }), ["none", "block", "translate(97.5px, 216.5px)"]);
    await page.evaluate(() => window.streamInput._drawAndScaleCursor());
    assert.equal(await page.evaluate(() => window.streamInput.cursorDiv.style.transform),
      "translate(97.5px, 216.5px)");
    await page.click(".aggregate-search");
    await page.click(chat(1), { button: "right" });
    assert.equal(await page.locator(menu).evaluate(node => getComputedStyle(node).cursor), "none");
    await page.keyboard.press("Escape");
    assert.deepEqual(await page.evaluate(() => window.sent.filter(message => message.startsWith("m,"))), []);
    await page.mouse.move(656, 370);
    await page.mouse.click(656, 370, { button: "right" });
    assert(!await visible(menu));
    assert(await page.evaluate(() => window.sent.some(message =>
      message.startsWith("m,") && Number(message.split(",")[3]) === 4)));
    assert.equal(await page.evaluate(() => document.documentElement.hasAttribute("data-selkies-pointer")), false);
    await page.evaluate(() => window.streamInput.setUseBrowserCursors(true));
    await page.mouse.move(100, 220);
    assert(await page.locator(".aggregate-search").evaluate(node => getComputedStyle(node).cursor.startsWith("url(")));
    await page.evaluate(() => {
      window.streamInput.detach_context();
      window.streamInput.cursorDiv.remove();
    });
    assert.equal(await page.evaluate(() => document.documentElement.hasAttribute("data-selkies-pointer")), false);

    // Check the actual dispatch boundary rather than a later network event.
    await page.evaluate(() => {
      const fetch = window.fetch;
      window.coverAtDispatch = [];
      window.fetch = function (url, options) {
        if (String(url).endsWith("/aggregate") && options?.body && JSON.parse(options.body).action === "open") {
          const veil = document.getElementById("selkies-aggregate-ripple");
          const wave = veil.querySelector("span")?.getAnimations()[0];
          window.coverAtDispatch.push(veil.getBoundingClientRect().width > 0 && getComputedStyle(veil).opacity === "1" &&
            wave?.effect.getTiming().duration === 390 && wave.playState === "running" &&
            !document.querySelector("#selkies-aggregate-exposure"));
        }
        return fetch.call(this, url, options);
      };
    });
    const burstStart = commands.length;
    lag = 105;
    await page.evaluate(() => {
      const frames = [];
      window.switchTimings = new Promise(resolve => {
        function observe(ts) {
          frames.push(ts);
          if (ts - frames[0] < 660) return requestAnimationFrame(observe);
          const times = frames.slice(1).map((v, i) => v - frames[i]).sort((a, b) => a - b);
          resolve({ samples: times.length, p95: times[Math.floor(times.length * .95)].toFixed(1),
            max: times.at(-1).toFixed(1) });
        }
        requestAnimationFrame(observe);
      });
      for (const id of [1, 2, 3, 2]) document.querySelector('[data-conversation="' + id + '"]').click();
    });
    await page.waitForSelector('#selkies-aggregate-ripple[data-cover][data-app="qq"]');
    await page.waitForSelector('#selkies-aggregate-ripple[data-cover][data-app="wechat"]');
    await page.waitForFunction(() => !window.selkiesAggregate.busy);
    assert.deepEqual(commands.slice(burstStart).map(c => c.id), ["2"]);
    assert.equal(await page.locator("#selkies-aggregate-ripple > span").count(), 1);
    assert(await visible(chat(2) + '[aria-pressed="true"]'));
    await page.waitForFunction(() => !document.querySelector("#selkies-aggregate-ripple").dataset.cover);
    const timings = await page.evaluate(() => window.switchTimings);
    console.log("Synthetic rapid-switch rAF intervals in ms", timings);
    // Unlike the synchronous burst above, return to the selected row
    // *after* the first request has left the browser. Only the last choice
    // should settle and the grid must not remain on screen.
    await sync({ protocol: 2 });
    assert.deepEqual(await page.evaluate(() => window.coverAtDispatch.splice(0)), [true]);
    const flight = commands.length;
    const sent = page.waitForRequest(req => req.url().endsWith("/aggregate") &&
      req.method() === "POST" && req.postDataJSON().id === "1");
    await page.locator(chat(1)).click();
    await sent;
    await page.evaluate(() => {
      for (const id of [3, 2]) document.querySelector('[data-conversation="' + id + '"]').click();
    });
    await page.waitForFunction(() => !window.selkiesAggregate.busy &&
      !document.querySelector("#selkies-aggregate-ripple").dataset.cover);
    assert.deepEqual(commands.slice(flight).filter(cmd => cmd.action === "open").map(c => c.id), ["1", "2"]);
    assert(await visible(chat(2) + '[aria-pressed="true"]'));
    assert.deepEqual(await page.evaluate(() => window.coverAtDispatch.splice(0)), [true, true]);
    lag = 0;
    // The clipped wave keeps its optical centre on the row while the grid
    // covers the chat and fades away. Neither layer may overlap the rail.
    for (const [id, dx, dy] of [[1, 36, 18], [2, 197, 32]]) {
      const rect = await page.locator(chat(id)).boundingBox();
      const x = Math.round(rect.x + dx), y = Math.round(rect.y + dy);
      await page.mouse.click(x, y);
      await page.waitForFunction(() => !window.selkiesAggregate.busy);
      const { dimensions, opacity, clipped, tiled, belowRail, bands } = await page.locator(
        "#selkies-aggregate-ripple > span").evaluate(node => {
        const veil = node.parentElement, frame = veil.parentElement;
        const rail = document.querySelector("#selkies-aggregate-rail");
        const [fade] = veil.getAnimations(), [motion] = node.getAnimations();
        fade.pause();
        motion.pause();
        const opacity = [];
        const dimensions = [.20, .39, .58, .77, .97].map(fraction => {
          fade.currentTime = fade.effect.getTiming().duration * fraction;
          motion.currentTime = motion.effect.getTiming().duration * fraction;
          opacity.push(Number(getComputedStyle(veil).opacity));
          const r = node.getBoundingClientRect();
          return [r.left + r.width / 2, r.top + r.height / 2, r.width, r.height];
        });
        const clip = veil.getBoundingClientRect(), bounds = frame.getBoundingClientRect();
        const clipped = frame.id === "selkies-aggregate-frame" && clip.left >= rail.getBoundingClientRect().right &&
          clip.left === bounds.left && clip.right === bounds.right && getComputedStyle(veil).overflow === "hidden";
        const belowRail = Number(getComputedStyle(frame).zIndex) < Number(getComputedStyle(rail).zIndex);
        const tiled = getComputedStyle(veil).backgroundImage === getComputedStyle(rail).backgroundImage &&
          getComputedStyle(veil).backgroundColor === getComputedStyle(rail).backgroundColor;
        const canvas = node.shadowRoot.querySelector("canvas"), mid = canvas.width / 2;
        const data = canvas.getContext("2d").getImageData(mid, mid, mid, 1).data;
        let bands = 0, visible = false;
        for (let i = 3; i < data.length; i += 4) {
          if (!visible && data[i] > 8) bands++;
          visible = data[i] > 8;
        }
        motion.finish();
        fade.finish();
        return { dimensions, opacity, clipped, tiled, belowRail, bands };
      });
      assert(clipped && belowRail && tiled);
      assert.equal(bands, 1);
      assert.equal(opacity[0], 1);
      assert(opacity[4] < .11);
      for (let i = 2; i < opacity.length; i++) {
        assert(opacity[i - 1] - opacity[i] > opacity[i - 2] - opacity[i - 1]);
        assert(dimensions[i][2] - dimensions[i - 1][2] > dimensions[i - 1][2] - dimensions[i - 2][2]);
      }
      let previous = 0;
      for (const [cx, cy, width, height] of dimensions) {
        assert(Math.abs(cx - x) < 1 && Math.abs(cy - y) < 1);
        assert(Math.abs(width - height) < 1 && width > previous);
        previous = width;
      }
      await page.waitForSelector(chat(id) + '[aria-pressed="true"]');
      await page.waitForFunction(() => !window.selkiesAggregate.busy);
    }
    assert.deepEqual(await page.evaluate(() => window.coverAtDispatch), [true, true]);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.click(chat(3));
    await page.waitForSelector(chat(3) + '[aria-pressed="true"]');
    assert.equal(await page.locator("#selkies-aggregate-ripple").evaluate(node => node.getAnimations({ subtree: true }).length), 0);
    await page.click(action("qq"));
    await page.waitForSelector(action("resume"));
    assert(!await visible("#selkies-aggregate-frame"));
    await page.click(action("resume"));
    await page.waitForSelector(chat(1));
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await sync({ inset: 68 / 1280, expanded: false });
    assert((await layout()).lines);
    assert((await page.locator(action("expand")).boundingBox()).y >= 46);
    await page.waitForFunction(() => !document.querySelector(".aggregate-stack").getAnimations().length);
    for (const selector of [".aggregate-status-slot", action("expand"), action("settings"), chat(0) + " .aggregate-avatar", action("refresh")]) {
      const b = await page.locator(selector).boundingBox();
      assert(Math.abs(b.x + b.width / 2 - 32) < .6, selector + " off folded axis");
    }
    assert.equal((await page.locator(chat(1)).boundingBox()).y - (await page.locator(chat(0)).boundingBox()).y, 47);
    await screenshot("folded");
    await sync({ active: "other", inset: 0 });
    assert(!await visible("#selkies-aggregate-frame"));
    await page.setViewportSize({ width: 360, height: 640 });
    await sync({ active: "wechat", inset: 0, expanded: true });
    assert((await page.locator(action("expand")).boundingBox()).y >= 46);
    await refreshDock();
    assert.equal(dock.rect, null);
    assert.equal(dock.forward, undefined);
    await screenshot("expand-tab");
    await page.click(action("expand"));
    assert(await visible(chat(1)));
    await screenshot("drawer");
    await page.keyboard.press("Escape");
    assert(!await visible(chat(1)));
    await probe.exercise(context);
    await require("./aggregate_browser_groups").exerciseGroups(context);
    assert.deepEqual(errors, []);
    console.log("Aggregate browser probe passed", browser.version(), { initial, narrow });
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
