(function (root) {
  "use strict";

  var PIXEL_TOLERANCE = 0.01;

  function positive(value) {
    return typeof value === "number" && Number.isFinite(value) && value > 0;
  }

  function pixelRatio(value) {
    return positive(value) ? value : 1;
  }

  function samplingMode(sourceWidth, sourceHeight, cssWidth, cssHeight, dpr, antialias) {
    if (!antialias) return "pixelated";
    if (!positive(sourceWidth) || !positive(sourceHeight) ||
        !positive(cssWidth) || !positive(cssHeight)) return "auto";
    var ratio = pixelRatio(dpr);
    // A mode name or DPR alone cannot tell whether the backing pixels are
    // displayed 1:1. Even-sized stream buffers can differ at fractional DPR.
    var nativeWidth = Math.abs(sourceWidth - cssWidth * ratio) <= PIXEL_TOLERANCE;
    var nativeHeight = Math.abs(sourceHeight - cssHeight * ratio) <= PIXEL_TOLERANCE;
    return nativeWidth && nativeHeight ? "pixelated" : "auto";
  }

  function applySampling(canvas, antialias, dpr) {
    if (!canvas) return "auto";
    var rect = canvas.getBoundingClientRect();
    var mode = samplingMode(canvas.width, canvas.height, rect.width, rect.height, dpr, antialias);
    if (mode === "auto") {
      if (canvas.style.imageRendering !== "auto") canvas.style.imageRendering = "auto";
    } else if (canvas.style.imageRendering !== "pixelated" && canvas.style.imageRendering !== "crisp-edges") {
      // Keep the existing nearest-neighbor fallback for browsers which support
      // crisp-edges. Unsupported declarations leave pixelated in place.
      canvas.style.imageRendering = "pixelated";
      canvas.style.setProperty("image-rendering", "crisp-edges", "");
    }
    return mode;
  }

  function snapOffset(offset, size, viewport, dpr, origin) {
    if (!Number.isFinite(offset) || !positive(size) || !positive(viewport) ||
        size > viewport || offset < 0 || offset > viewport - size) return offset;
    var ratio = pixelRatio(dpr);
    var start = Number.isFinite(origin) ? origin : 0;
    var end = viewport - size;
    var firstPixel = Math.ceil(start * ratio - 1e-7);
    var lastPixel = Math.floor((start + end) * ratio + 1e-7);
    if (firstPixel > lastPixel) return offset;
    var target = Math.max(firstPixel, Math.min(lastPixel, Math.round((start + offset) * ratio)));
    var snapped = target / ratio - start;
    // Never introduce clipping or move more than half a physical pixel. A
    // viewport with no room for alignment retains its existing placement.
    if (Math.abs(snapped - offset) * ratio > 0.500001) return offset;
    return Math.max(0, Math.min(end, snapped));
  }

  function alignOffsets(parent, left, top, width, height, dpr) {
    if (!parent) return { left: left, top: top };
    var rect = parent.getBoundingClientRect();
    var originX = rect.left + (parent.clientLeft || 0);
    var originY = rect.top + (parent.clientTop || 0);
    return {
      left: snapOffset(left, width, parent.clientWidth, dpr, originX),
      top: snapOffset(top, height, parent.clientHeight, dpr, originY)
    };
  }

  // The stream input owns the cursor image, scale and hotspot. Mirror only
  // its appearance outside the input element. Never send local moves to X11.
  function followPointer(input) {
    const host = document.documentElement;
    const canvas = input.cursorDiv;
    let local = false, cursor = "";

    function release() {
      if (!local) return;
      local = false;
      cursor = "";
      host.removeAttribute("data-selkies-pointer");
      host.style.removeProperty("--selkies-page-cursor");
      canvas.removeAttribute("data-selkies-pointer");
    }

    function move(event) {
      if (event.pointerType !== "mouse" || document.pointerLockElement || input._trackpadMode ||
          !input.inputAttached || input.buttonMask || input.element.contains(event.target)) {
        release();
        return;
      }
      const browser = input.use_browser_cursors;
      const shape = browser ? input.element.style.cursor : "none";
      if (browser ? !shape.startsWith("url(") : !input._cursorImageBitmap) {
        release();
        return;
      }
      if (!local || cursor !== shape) {
        local = true;
        cursor = shape;
        host.style.setProperty("--selkies-page-cursor", shape);
        host.setAttribute("data-selkies-pointer", "local");
        canvas.toggleAttribute("data-selkies-pointer", !browser);
      }
      if (!browser) {
        // Outside clicks normally hide this canvas. Keep its own bitmap
        // and fractional CSS hotspot, including at non-integer display DPI.
        // Async bitmap or scale changes use these same display coordinates.
        // No remote x/y, buttons or input messages are modified.
        input._latestMouseX = event.clientX;
        input._latestMouseY = event.clientY;
        const hotspot = input.cursorHotspot;
        canvas.style.transform = "translate(" + (event.clientX - hotspot.x) + "px, " +
          (event.clientY - hotspot.y) + "px)";
      }
    }

    const controller = new AbortController();
    const options = { capture: true, passive: true, signal: controller.signal };
    for (const type of ["pointerover", "pointermove", "pointerdown"]) window.addEventListener(type, move, options);
    // Do not clear the cursor on blur or pointerleave of a child control.
    host.addEventListener("pointerleave", release, { signal: controller.signal });
    window.addEventListener("blur", release, { signal: controller.signal });
    document.addEventListener("visibilitychange", release, options);
    document.addEventListener("pointerlockchange", release, options);
    return function () {
      controller.abort();
      release();
    };
  }

  var api = Object.freeze({
    samplingMode: samplingMode,
    applySampling: applySampling,
    snapOffset: snapOffset,
    alignOffsets: alignOffsets,
    followPointer: followPointer
  });
  if (root) root.selkiesCanvasRendering = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})(typeof window === "undefined" ? null : window);
