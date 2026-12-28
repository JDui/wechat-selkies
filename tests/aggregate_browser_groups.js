// Synthetic native responses. Both levels exercise the shipped virtual list.
"use strict";
const assert = require("node:assert/strict");

async function exerciseGroups({ page, sync, state, chat, commands }) {
  const back = '[data-aggregate-action="group_back"]';
  const scroller = page.locator(".aggregate-list");
  const query = page.locator(".aggregate-search");
  const pageId = "folder-101";
  const items = Array.from({ length: 320 }, (_, i) => ({
    id: "folder-" + i, app: "qq", title: i === 101 ? "群助手" : "群聊 " + i,
    collection: i === 101, preview: "家人", time: "10:20", unread: 0
  }));
  let seq = 0;
  const idle = () => page.waitForFunction(() => !window.selkiesAggregate.busy);
  const settled = () => page.waitForFunction(() => !document.querySelector(".aggregate-outgoing") &&
    !document.querySelector(".aggregate-list").getAnimations().length);
  const group = () => ({
    id: "group-" + ++seq, app: "qq", parent: pageId, title: "群助手", active: "", partial: true,
    rows: Array.from({ length: 170 }, (_, i) => ({
      id: "kid-" + seq + "-" + i, app: "qq", title: "收纳 " + i, preview: "预览 " + i, time: "10:15",
      muted: i === 1, unread: i === 0 || i === 1 ? 3 : 0
    }))
  });
  const handler = async route => {
    const cmd = route.request().postDataJSON();
    commands.push(cmd);
    const entering = cmd.action === "open" && cmd.id === pageId;
    if (entering) {
      state.group = group();
      state.active = "qq";
      state.active_conversation = "";
    } else if (cmd.action === "open") {
      const row = state.group.rows.find(row => row.id === cmd.id);
      assert(row, "nested click must address a child token");
      state.active_conversation = state.group.active = row.id;
      row.unread = 0;
    } else if (cmd.action === "group_back") {
      assert.equal(cmd.id, state.group.id);
      state.group = null;
      state.active_conversation = "";
    } else if (cmd.action === "group_refresh") {
      assert.equal(cmd.id, state.group.id);
      state.group.rows[0].preview = "已更新";
    } else return route.fallback();
    state.revision++;
    return route.fulfill({ json: { ok: true, opened_page: entering, aggregate: state } });
  };
  await page.route("**/aggregate", handler);
  state.revision = await page.evaluate(() => window.selkiesAggregate.revision);
  await sync({ conversations: items, active_conversation: "", group: null, protocol: 2,
    expanded: true, inset: 300 / 1280, active: "qq" });
  await query.fill("家人");
  await scroller.evaluate(el => { el.scrollTop = 98 * 58 + 11; });
  await page.waitForSelector(chat(pageId));
  const top = () => scroller.evaluate(el => el.scrollTop);
  const before = await top();
  const anchor = await page.locator(chat("folder-98")).boundingBox();
  const targets = () => page.evaluate(() => Array.from(window.selkiesAggregate.visibleRows().keys(),
    node => node.dataset.conversation));
  assert(!(await targets()).includes(pageId));
  assert((await targets()).includes("folder-99"));
  await page.evaluate(() => {
    const viewport = document.querySelector(".aggregate-pages");
    window.levelEffects = [];
    window.levelIntervals = [];
    const animate = Element.prototype.animate;
    Element.prototype.animate = function(frames, timing) {
      if (viewport.contains(this) && this.matches(".aggregate-outgoing,.aggregate-list")) {
        window.levelEffects.push({ frames, timing, ghost: this.inert, count: this.querySelectorAll("button").length });
      }
      const effect = animate.call(this, frames, timing);
      if (this.matches(".aggregate-list")) {
        let last;
        const sample = now => {
          if (effect.playState !== "running") return;
          if (last) window.levelIntervals.push(now - last);
          last = now;
          requestAnimationFrame(sample);
        };
        requestAnimationFrame(sample);
      }
      return effect;
    };
    window.restoreGroupAnimation = () => { Element.prototype.animate = animate; };
  });
  await page.click(chat(pageId));
  await page.waitForSelector(back);
  assert(await page.locator(".aggregate-groupbar").innerText().then(s => s.includes("群助手")));
  assert.equal(await query.inputValue(), "");
  assert((await targets()).includes("kid-1-0"));
  assert.equal(await top(), 0);
  assert(!await page.locator(chat(pageId)).count());
  assert(await page.locator(".aggregate-list .aggregate-chat").count() <= 32);
  await settled();
  assert.equal(await page.locator(".aggregate-outgoing").count(), 0);
  assert(await page.evaluate(() => window.selkiesAggregate.isMutedEvent({ app: "qq", title: "收纳 1" })));
  const base = state.revision++;
  await page.evaluate(value => window.selkiesAggregate.sync(value), {
    ...state, conversations: undefined, group: { id: state.group.id, reuse: true }, delta: { base, rows: [] }
  });
  assert.equal(await page.evaluate(() => window.selkiesAggregate.revision), state.revision);
  assert(await page.locator(chat("kid-1-0")).isVisible());
  await query.fill("不存在");
  assert.match(await page.locator(".aggregate-help:visible").textContent(), /组内没有匹配/);
  await query.press("Escape");
  await page.click('[data-aggregate-action="next"]');
  await idle();
  assert.equal(commands.at(-1).id, "kid-1-0");
  assert.equal(await page.getAttribute(chat("kid-1-0"), "aria-pressed"), "true");
  assert.equal(await page.evaluate(() => document.activeElement.id), "keyboard-input-assist");
  await page.click('[data-aggregate-action="refresh"]');
  await idle();
  assert.equal(commands.at(-1).action, "group_refresh");
  await page.waitForFunction(() => document.querySelector(".aggregate-preview").textContent === "已更新");
  await scroller.evaluate(el => { el.scrollTop = 78 * 58 + 8; });
  await page.waitForSelector(chat("kid-1-80"));
  await page.click(chat("kid-1-80"), { button: "right" });
  assert(await page.getByRole("menuitem", { name: "返回会话列表" }).isVisible());
  await page.keyboard.press("Escape");
  const saved = await top();
  await page.click('[data-aggregate-action="group_native"]');
  await idle();
  await page.click('[data-aggregate-action="resume"]');
  await idle();
  assert.equal(await top(), saved);
  await page.click(back);
  await idle();
  await settled();
  const effects = await page.evaluate(() => window.levelEffects);
  assert.equal(effects.length, 4);
  assert(effects[0].ghost && effects[2].ghost);
  assert(effects.every(e => e.count <= 32 && e.timing.easing.startsWith("cubic-bezier") &&
    e.frames.every(frame => Object.keys(frame).every(key => ["transform", "opacity", "offset"].includes(key)))));
  assert(effects[1].frames[0].transform.includes("(42%") && effects[3].frames[0].transform.includes("(-42%"));
  assert.equal(await query.inputValue(), "家人");
  assert.equal(await top(), before);
  assert.equal((await page.locator(chat("folder-98")).boundingBox()).y, anchor.y);
  await page.click(chat(pageId));
  await page.waitForSelector(back);
  // Insert a new arrival above the saved anchor while viewing children.
  await sync({ conversations: [{ ...items[0], id: "arrived" }, ...items] });
  await page.evaluate(() => {
    for (const type of ["mousedown", "mouseup", "auxclick"]) {
      const side = new MouseEvent(type, { button: 3, bubbles: true, cancelable: true });
      document.body.dispatchEvent(side);
      if (!side.defaultPrevented) throw Error("browser history received the back button");
    }
  });
  await idle();
  await settled();
  assert.equal(await top(), before + 58);
  assert.equal((await page.locator(chat("folder-98")).boundingBox()).y, anchor.y);
  assert.equal(commands.filter(cmd => cmd.action === "group_back").length, 2);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.click(chat(pageId));
  await page.waitForSelector(back);
  assert.equal(await page.locator(".aggregate-outgoing").count(), 0);
  assert.equal(await scroller.evaluate(el => el.getAnimations().length), 0);
  await page.focus(back);
  await page.keyboard.press("Escape");
  await idle();
  assert.equal(await top(), before + 58);
  assert.equal(await query.inputValue(), "家人");
  await query.fill("");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await sync({ group: { ...group(), app: "wechat", title: "折叠的群聊", rows: [], partial: false } });
  assert.match(await page.locator(".aggregate-help:visible").textContent(), /组内暂无会话/);
  assert(await page.locator('[data-aggregate-action="next"]').isDisabled());
  await page.locator(back).press("Alt+ArrowLeft");
  await idle();
  await settled();
  assert.equal(await page.locator(".aggregate-outgoing").count(), 0);
  await page.evaluate(() => window.restoreGroupAnimation());
  const samples = await page.evaluate(() => window.levelIntervals.sort((a, b) => a - b));
  if (samples.length) console.log("Nested navigation rAF intervals in ms", {
    samples: samples.length, p95: samples[Math.ceil(samples.length * .95) - 1].toFixed(1), max: samples.at(-1).toFixed(1)
  });
  await page.unroute("**/aggregate", handler);
  console.log("Aggregate nested navigation, search, focus and exact scroll restoration passed");
}

module.exports = { exerciseGroups };
