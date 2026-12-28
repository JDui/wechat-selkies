// Reuse the offline Chromium harness. No native input or account data.
"use strict";
const assert = require("node:assert/strict");

function chats(count) {
  return Array.from({ length: count }, (_, i) => ({
    id: String(i), title: "会话 " + i, preview: "交流组：今天下午见", time: "10:35",
    app: i % 2 ? "qq" : "wechat", unread: i === count - 1 ? 3 : 0, pinned: false,
    muted: false, updated_at: 1700000000000 - i * 1000
  }));
}

async function exercise({ page, sync, state, chat, commands, setLag, setFailure }) {
  const focused = () => page.evaluate(() => document.activeElement.id);
  const idle = () => page.waitForFunction(() => !window.selkiesAggregate.busy);
  await page.setViewportSize({ width: 1280, height: 720 });
  await sync({ active: "wechat", active_conversation: "0", inset: 300 / 1280,
    expanded: true, protocol: 2 });
  await page.click(chat(1));
  await idle();
  assert.equal(await focused(), "keyboard-input-assist");
  assert.equal(commands.at(-1).focus_input, true);
  await page.click(chat(2));
  await idle();
  assert.equal(await focused(), "keyboard-input-assist");
  setLag(125);
  await page.click(chat(1));
  await page.keyboard.press("a");
  await idle();
  assert.equal(await focused(), "keyboard-input-assist");
  setLag(0);
  setFailure(true);
  await page.click(chat(3));
  await idle();
  assert.notEqual(await focused(), "keyboard-input-assist");
  setFailure(false);
  setLag(200);
  await page.click(chat(3));
  await page.click(".aggregate-search");
  await idle();
  await page.waitForTimeout(220);
  assert(await page.locator(".aggregate-search").evaluate(n => n === document.activeElement));
  setLag(250);
  const beforeBurst = commands.length;
  await page.evaluate(() => {
    for (const id of [2, 3, 4, 5]) document.querySelector('[data-conversation="' + id + '"]').click();
  });
  await idle();
  const recent = commands.slice(beforeBurst).filter(c => c.action === "open");
  assert.deepEqual(recent.map(c => c.id), ["5"]);
  const previous = commands.slice(0, beforeBurst).filter(c => c.action === "open").at(-1);
  assert(recent[0].seq > previous.seq && recent[0].viewer === previous.viewer);
  assert.equal(await focused(), "keyboard-input-assist");
  assert.equal(await page.getAttribute(chat(5), "aria-pressed"), "true");
  setLag(0);

  const records = chats(1000);
  await sync({ conversations: records, active_conversation: "0", active: "wechat" });
  const list = page.locator(".aggregate-list");
  const count = await page.locator(".aggregate-chat").count();
  assert(count >= 10 && count <= 32);
  assert.equal(await list.evaluate(n => n.scrollHeight), 58000);
  await page.focus(chat(0));
  await page.keyboard.press("End");
  assert(await page.locator(chat(999)).evaluate(n => n === document.activeElement));
  await page.keyboard.press("Home");
  assert(await page.locator(chat(0)).evaluate(n => n === document.activeElement));
  await list.evaluate(n => n.scrollTop = 58 * 500 + 6);
  await page.waitForSelector(chat(500));
  const first = await page.locator(chat(500)).boundingBox();
  // Stable anchors must survive moves much larger than the DOM window.
  const incoming = chats(50).map((r, i) => ({ ...r, id: "new" + i }));
  await sync({ conversations: [...incoming, ...records] });
  await page.waitForTimeout(260);
  const restored = await page.locator(chat(500)).boundingBox();
  assert(Math.abs(first.y - restored.y) <= 1, "anchor jumped after insertion");
  await page.fill(".aggregate-search", "会话 986");
  assert.equal(await page.locator(".aggregate-chat:visible").count(), 1);
  await page.keyboard.press("Escape");
  await sync({ conversations: records, expanded: false, inset: 68 / 1280 });
  await list.evaluate(n => n.scrollTop = n.scrollHeight);
  await page.waitForSelector(chat(999));
  const last = await page.locator(chat(999)).boundingBox();
  const box = await list.boundingBox();
  assert(last.y >= box.y && last.y + last.height <= box.y + box.height + 1);
  await sync({ expanded: true, inset: 300 / 1280 });
  await list.evaluate(n => n.scrollTop = 0);
  await page.waitForSelector(chat(0));
  await page.click('[data-aggregate-action="next"]');
  await idle();
  assert.equal(commands.at(-1).id, "999");
  assert.equal(await focused(), "keyboard-input-assist");

  // A real request can return a revision newer than a simultaneous poll.
  // Apply a compact move, then make sure a mismatched base asks for a reset.
  await sync({ conversations: records, active: "wechat", active_conversation: "0" });
  const result = await page.evaluate(({ conversations, ...snapshot }) => {
    const api = window.selkiesAggregate;
    const list = document.querySelector(".aggregate-list");
    list.scrollTop = 0;
    const head = { ...conversations.at(-1), preview: "新的预览" };
    api.sync({ ...snapshot, revision: snapshot.revision + 1, delta: {
      base: snapshot.revision, rows: [head], order: [[999, 1], [0, 999]] } });
    const atHead = document.querySelector(".aggregate-chat");
    const found = atHead?.dataset.conversation === "999" &&
      atHead.querySelector(".aggregate-preview").textContent === head.preview;
    api.sync({ ...snapshot, revision: snapshot.revision + 2,
      delta: { base: snapshot.revision, rows: [] } });
    return { found, metrics: api.metrics(), revision: api.revision };
  }, state);
  assert(result.found);
  assert(result.metrics.delta > 0 && result.metrics.resync > 0 && result.metrics.skipped > 0);
  assert.equal(result.revision, -1);
  state.revision += 2;
  await sync({ conversations: records });
  assert.equal(await page.evaluate(() => window.selkiesAggregate.revision), state.revision);

  const race = await page.evaluate(({ conversations, ...snapshot }) => {
    const api = window.selkiesAggregate;
    const pull = api.receiver(), command = api.receiver();
    const old = snapshot.revision;
    pull({ ...snapshot, revision: old + 1, delta: {
      base: old, rows: [], order: [[999, 1], [0, 999]] } });
    command({ ...snapshot, revision: old + 2, active_conversation: "4",
      delta: { base: old, rows: [{ ...conversations[0], preview: "确认最新状态" }] } });
    return [api.revision, document.querySelector(".aggregate-chat").dataset.conversation,
      document.querySelector(".aggregate-preview").textContent];
  }, state);
  assert.deepEqual(race, [state.revision + 2, "0", "确认最新状态"]);
}

async function benchmark({ page, state, sync, setLag }) {
  await sync({ protocol: 2 });
  const switchTimes = [];
  setLag(300);
  for (let i = 0; i < 5; i++) {
    switchTimes.push(await page.evaluate(async i => {
      const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
      const ids = i % 2 ? [2, 3, 1] : [1, 2, 3];
      let start;
      for (const id of ids) {
        start = performance.now();
        document.querySelector('[data-conversation="' + id + '"]').click();
        if (id !== ids.at(-1)) await delay(40);
      }
      while (window.selkiesAggregate.busy && performance.now() - start < 5000) await delay(2);
      const active = document.querySelector('.aggregate-chat[aria-pressed="true"]');
      if (active?.dataset.conversation !== String(ids.at(-1))) throw Error("wrong destination");
      return performance.now() - start;
    }, i));
  }
  setLag(0);
  console.log("Three clicks at 40 ms, 300 ms simulated lag, last click median ms",
    switchTimes.sort((a, b) => a - b)[2].toFixed(1));
  for (const size of [34, 300, 1000]) {
    const data = { ...state, conversations: chats(size) };
    const result = await page.evaluate(async snapshot => {
      const api = window.selkiesAggregate;
      const list = document.querySelector(".aggregate-list");
      const rows = snapshot.conversations;
      snapshot.revision = api.revision + 1;
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const tick = () => new Promise(resolve => requestAnimationFrame(resolve));
      const sync = () => {
        snapshot.revision++;
        const json = JSON.stringify(snapshot);
        const start = performance.now();
        api.sync(JSON.parse(json));
        void list.scrollHeight;
        return performance.now() - start;
      };
      sync();
      await sleep(400);
      const report = { total: rows.length, mounted: list.querySelectorAll(".aggregate-chat").length };
      for (const name of ["preview", "move"]) {
        const timings = [];
        for (let i = 0; i < 10; i++) {
          await sleep(name === "move" ? 260 : 60);
          await tick();
          if (name === "move") rows.unshift(rows.pop());
          rows[0].preview = "更新第" + i + "条";
          rows[0].unread = 1 + i;
          const elapsed = sync();
          if (i) timings.push(elapsed);
          if (list.querySelector(".aggregate-preview").textContent !== rows[0].preview) throw Error("stale row");
        }
        report[name + "MedianMs"] = Number(timings.sort((a, b) => a - b)[4].toFixed(1));
      }
      return report;
    }, data);
    console.log("Full snapshot", JSON.stringify(result));
  }
}

module.exports = { exercise, benchmark };
