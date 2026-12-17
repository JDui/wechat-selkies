// Run with node --test axiver-client/tests/pin-landing.cjs
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(join(__dirname, "../ui/remote-compat/pin-landing.js"), "utf8");
function landing(path, framed = false) {
  const location = new URL(path, "https://example.test");
  const window = {};
  window.top = framed ? {} : window;
  const calls = [];
  const history = {
    state: { entry: 1 },
    replaceState(state, title, url) {
      assert.equal(state, this.state);
      calls.push(url);
      location.href = url;
    },
  };
  vm.runInNewContext(script, { window, location, URL, history });
  return calls;
}

test("PIN landing and direct navigation use the same player settings", () => {
  for (const stamp of ["1797538134457", "1797538139999"]) {
    assert.deepEqual(landing("/box/?_pin=" + stamp), ["https://example.test/box/"]);
  }
  assert.deepEqual(landing("/box/"), []);
});

test("preserve signed query bytes, order, repeated fields and display fragment", () => {
  assert.deepEqual(landing("/box/?x=a%20b&_pin=1797538134457&x=~%2B#display2-left"),
    ["https://example.test/box/?x=a%20b&x=~%2B#display2-left"]);
});

test("leave unrelated parameters and embedded frames alone", () => {
  assert.deepEqual(landing("/?_pin=abc&pin=123"), []);
  assert.deepEqual(landing("/?_pin=1797538134457", true), []);
});
