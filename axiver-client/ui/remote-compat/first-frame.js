// Selkies creates the canvas before connecting. Observe the first successful
// decoded-frame draw, then restore the native method. No pixels are read.
(() => {
  if (!/^https?:$/.test(location.protocol) || location.hostname === "tauri.localhost") return;
  const proto = CanvasRenderingContext2D.prototype;
  const draw = proto.drawImage;
  function firstDraw(source, ...args) {
    const result = Reflect.apply(draw, this, [source, ...args]);
    if (this.canvas.id === "videoCanvas" && this.canvas.width && this.canvas.height) {
      this.canvas.__axiverPainted = true;
      if (proto.drawImage === firstDraw) proto.drawImage = draw;
    }
    return result;
  }
  proto.drawImage = firstDraw;
})();
