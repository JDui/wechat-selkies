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

  var api = Object.freeze({
    samplingMode: samplingMode,
    applySampling: applySampling,
    snapOffset: snapOffset,
    alignOffsets: alignOffsets
  });
  if (root) root.selkiesCanvasRendering = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})(typeof window === "undefined" ? null : window);
