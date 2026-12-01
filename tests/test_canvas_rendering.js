"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const rendering = require("../root/usr/share/selkies/selkies-dashboard/src/selkies-canvas-rendering.js");

const dashboard = path.join(__dirname, "../root/usr/share/selkies/selkies-dashboard");
const bundle = fs.readFileSync(path.join(dashboard, "assets/index-CzFxBFXa.js"), "utf8");

function close(actual, expected, message) {
  assert.ok(Math.abs(actual - expected) < 1e-6, message || `${actual} != ${expected}`);
}

function section(start, end) {
  const from = bundle.indexOf(start);
  const to = bundle.indexOf(end, from + start.length);
  assert.ok(from >= 0 && to > from, `Missing renderer integration: ${start}`);
  return bundle.slice(from, to);
}

function fixture(width, height, dpr, options = {}) {
  const parent = {
    clientWidth: width, clientHeight: height, clientLeft: 0, clientTop: 0,
    getBoundingClientRect() {
      return { left: options.left || 0, top: options.top || 0, width, height };
    }
  };
  const style = {
    setProperty(name, value) {
      if (name === "image-rendering") this.imageRendering = value;
    }
  };
  const canvas = {
    width: 300, height: 150, parentElement: parent, style,
    getBoundingClientRect() {
      return {
        left: parent.getBoundingClientRect().left + (parseFloat(style.left) || 0),
        top: parent.getBoundingClientRect().top + (parseFloat(style.top) || 0),
        width: parseFloat(style.width) || this.width,
        height: parseFloat(style.height) || this.height
      };
    }
  };
  const overlay = { style: {} };
  let resizes = 0;
  const context = vm.createContext({
    c: canvas, A: !!options.shared, ft: !!options.cssScaling, hi: options.antialias !== false,
    Ve: value => Math.floor(value / 2) * 2,
    window: {
      devicePixelRatio: dpr,
      is_manual_resolution_mode: options.manual !== false,
      selkiesCanvasRendering: rendering,
      webrtcInput: { resize() { resizes += 1; } }
    },
    document: { getElementById(id) { return id === "overlayInput" ? overlay : null; } },
    console: { log() {}, warn() {}, error() {} }
  });
  const sampling = section("tn=()=>{if(!c)return;", ",Ki=()=>");
  vm.runInContext(
    `var ${sampling};` +
    section("function Pt(_,T,z){", "function Pi(_,T){") +
    section("function Pi(_,T){", "function vn(){"),
    context
  );
  return { context, canvas, overlay, resizes: () => resizes };
}

function assertOverlayMatches(view) {
  for (const key of ["left", "top", "width", "height"]) {
    assert.equal(view.overlay.style[key], view.canvas.style[key], `Input overlay ${key} drifted`);
  }
  assert.equal(view.resizes(), 1);
}

// Antialiasing follows the real source/display pixel relationship, including
// even-sized stream rounding at fractional browser zoom or display scaling.
for (const dpr of [1, 1.25, 1.5, 2]) {
  assert.equal(rendering.samplingMode(1280, 720, 1280 / dpr, 720 / dpr, dpr, true), "pixelated");
  assert.equal(rendering.samplingMode(1280, 720, 1100 / dpr, 618.75 / dpr, dpr, true), "auto");
  assert.equal(rendering.samplingMode(1280, 720, 1400 / dpr, 787.5 / dpr, dpr, true), "auto");
  assert.equal(rendering.samplingMode(1280, 720, 1100 / dpr, 618.75 / dpr, dpr, false), "pixelated");
}
assert.equal(rendering.samplingMode(1596, 900, 1278, 720, 1.25, true), "auto");
assert.equal(rendering.samplingMode(1280, 720, 1280.001, 720, 1, true), "pixelated");
assert.equal(rendering.samplingMode(1280, 720, 0, 720, 1, true), "auto");

// A centered 1:1 stream must not land on half a physical pixel. The movement
// stays bounded and the stream dimensions are never rounded or resampled here.
for (const dpr of [1, 1.25, 1.5, 2]) {
  const offset = 0.5;
  const snapped = rendering.snapOffset(offset, 720, 721, dpr, 0);
  close(snapped * dpr, Math.round(snapped * dpr));
  assert.ok(Math.abs(snapped - offset) * dpr <= 0.500001);
  assert.ok(snapped >= 0 && snapped <= 1);
}
close(rendering.snapOffset(0.5, 720, 721, 1.25, 0.2), 0.6);
assert.equal(rendering.snapOffset(0, 720, 720, 1, 0.5), 0);
assert.equal(rendering.snapOffset(-0.5, 721, 720, 1, 0), -0.5);
assert.equal(rendering.snapOffset(0, 720, 720.25, 1, 0.5), 0);

// Run the actual bundle layout functions: manual/shared fit and exact modes
// keep the canvas buffer and input overlay in agreement after alignment.
for (const [width, height] of [[1280, 720], [1920, 1080]]) {
  for (const dpr of [1, 1.25, 1.5, 2]) {
    const view = fixture(width / dpr, height / dpr + 1, dpr);
    view.context.Pt(width, height, true);
    assert.equal(view.canvas.width, width);
    assert.equal(view.canvas.height, height);
    close(parseFloat(view.canvas.style.width), width / dpr);
    close(parseFloat(view.canvas.style.height), height / dpr);
    close(parseFloat(view.canvas.style.top) * dpr, Math.round(parseFloat(view.canvas.style.top) * dpr));
    assert.notEqual(view.canvas.style.imageRendering, "auto");
    assertOverlayMatches(view);
  }
}

for (const shared of [false, true]) {
  const view = fixture(1001, 701, 1, { shared });
  view.context.Pt(1280, 720, true);
  assert.equal(view.canvas.width, 1280);
  assert.equal(view.canvas.height, 720);
  close(parseFloat(view.canvas.style.width), 1001);
  close(parseFloat(view.canvas.style.height), 1001 * 720 / 1280);
  assert.equal(view.canvas.style.imageRendering, "auto");
  assertOverlayMatches(view);
}

const noAntialias = fixture(1001, 701, 1.25, { antialias: false });
noAntialias.context.Pt(1280, 720, true);
assert.notEqual(noAntialias.canvas.style.imageRendering, "auto");
assertOverlayMatches(noAntialias);

const exact = fixture(1000, 700, 1);
exact.context.Pt(1280, 720, false);
assert.equal(exact.canvas.style.width, "1280px");
assert.equal(exact.canvas.style.height, "720px");
assert.equal(exact.canvas.style.left, "0px");
assert.equal(exact.canvas.style.top, "0px");
assertOverlayMatches(exact);

const automatic = fixture(1279, 721, 1.25, { manual: false });
automatic.context.Pi(1278, 720);
assert.equal(automatic.canvas.width, 1596);
assert.equal(automatic.canvas.height, 900);
assert.equal(automatic.canvas.style.width, "1278px");
assert.equal(automatic.canvas.style.height, "720px");
assert.equal(automatic.canvas.style.imageRendering, "auto");
assertOverlayMatches(automatic);

const native = fixture(1281, 721, 1, { manual: false });
native.context.Pi(1280, 720);
assert.notEqual(native.canvas.style.imageRendering, "auto");
assertOverlayMatches(native);

const index = fs.readFileSync(path.join(dashboard, "index.html"), "utf8");
assert.ok(index.indexOf('src="src/selkies-canvas-rendering.js') < index.indexOf('src="./assets/index-CzFxBFXa.js'));
console.log("Canvas rendering: native pixels, fractional scaling, centering, antialias preference and input geometry passed.");
