// Offline layout and interaction probe. Requires Playwright with Chromium.
// All network calls are intercepted. Never attaches to a live desktop.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const root = path.join(__dirname, "../root/usr/share/selkies/selkies-dashboard/src");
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
box-sizing:border-box}#videoCanvas{background:#fafafa}#overlayInput{opacity:0}</style>
<script src="selkies-aggregate.js"></script><script src="selkies-canvas-rendering.js"></script>
<script src="selkies-runtime-overrides.js"></script><script src="selkies-dock-download.js"></script>
</head><body><canvas id="videoCanvas" width="1280" height="720"></canvas><textarea id="overlayInput"></textarea><input id="keyboard-input-assist" hidden></body></html>`;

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
    const state = { enabled: true, revision: 1, inset: 300 / 1280, expanded: true, active: "wechat",
      active_conversation: "0", available: ["wechat", "qq"], launching: [], sources: { qq: "partial", wechat: "ready" },
      coverage: { qq: { read: 5, kind: "partial" }, wechat: { read: 4, kind: "unknown" } }, conversations: rows };
    let latest = 2;
    const events = [{ app: "wechat", id: 1 }, { app: "qq", id: 2 }];
    const commands = [];
    let rejectOpen = false;
    await page.route("**/*", async route => {
      const request = route.request(), url = new URL(request.url()), file = url.pathname.slice(1);
      if (!file) return route.fulfill({ contentType: "text/html", body: html });
      if (/^selkies-[a-z-]+\.(js|css)$/.test(file)) return route.fulfill({
        contentType: file.endsWith("js") ? "application/javascript" : "text/css",
        body: fs.readFileSync(path.join(root, file)) });
      if (file.endsWith("icon.png")) return route.fulfill({ contentType: "image/svg+xml",
        body: icon.replace("COLOR", file.startsWith("qq") ? "#2462dc" : "#00ae68") });
      if (file.endsWith("/aggregate")) {
        const cmd = request.postDataJSON();
        commands.push(cmd);
        if (cmd.action === "open" && rejectOpen) {
          return route.fulfill({ json: { ok: false, error: "open_failed", aggregate: state } });
        }
        if (cmd.action === "open") {
          const item = rows.find(row => row.id === cmd.id);
          item.unread = 0;
          state.active = item.app;
          state.active_conversation = item.id;
        }
        if (cmd.action === "sidebar") {
          state.expanded = cmd.expanded;
          state.inset = (cmd.expanded ? 300 : 88) / 1280;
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
      }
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
    await screenshot("wide");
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
    rejectOpen = false;
    await next.click();
    await page.waitForSelector(chat(1) + '[aria-pressed="true"]');
    assert.equal(await page.getAttribute(action("qq"), "data-unread"), "0");
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "1");
    assert.equal(await page.getAttribute("#selkies-aggregate-frame > div", "data-app"), "qq");
    await next.click();
    await page.waitForSelector(chat(2) + '[aria-pressed="true"]');
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "1");
    await next.click();
    await page.waitForFunction(() => !window.selkiesAggregate.busy);
    assert(await next.isDisabled());
    assert.equal(await page.getAttribute(action("wechat"), "data-unread"), "0");
    assert.deepEqual(commands.map(cmd => cmd.id), ["1", "1", "2", "0"]);
    assert(!/未读/.test(await page.title()));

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

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.click(chat(3));
    await page.waitForSelector(chat(3) + '[aria-pressed="true"]');
    assert.equal(await page.locator("#selkies-aggregate-frame > div").evaluate(node => node.getAnimations().length), 0);
    await page.click(action("qq"));
    await page.waitForSelector(action("resume"));
    assert(!await visible("#selkies-aggregate-frame"));
    await page.click(action("resume"));
    await page.waitForSelector(chat(1));
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await sync({ inset: 88 / 1280, expanded: false });
    assert((await layout()).lines);
    await screenshot("folded");
    await sync({ active: "other", inset: 0 });
    assert(!await visible("#selkies-aggregate-frame"));
    await page.setViewportSize({ width: 360, height: 640 });
    await sync({ active: "wechat", inset: 0, expanded: true });
    await page.click(action("expand"));
    assert(await visible(chat(1)));
    await screenshot("drawer");
    await page.keyboard.press("Escape");
    assert(!await visible(chat(1)));
    assert.deepEqual(errors, []);
    console.log("Aggregate browser probe passed", browser.version(), { initial, narrow });
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
