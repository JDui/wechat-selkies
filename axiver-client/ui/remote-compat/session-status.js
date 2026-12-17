// Return a status only. No page text, URLs or credentials leave the WebView.
(() => {
  if (!/^https?:$/.test(location.protocol) || location.hostname === "tauri.localhost")
    return "unavailable";
  if (!document.body || document.readyState === "loading") return "loading";
  if (document.querySelector("#main-frame-error, #errorPageContainer, body.neterror"))
    return "unavailable";
  const visible = el => el && el.getClientRects().length && getComputedStyle(el).visibility !== "hidden";
  const docs = [document];
  for (const frame of document.querySelectorAll("iframe")) {
    if (visible(frame) && frame.contentDocument) docs.push(frame.contentDocument);
  }
  for (const doc of docs) {
    const canvas = doc.getElementById("videoCanvas");
    if (canvas?.__axiverPainted) return "canvas";
    const video = doc.getElementById("stream");
    if (visible(video) && video.readyState >= 2 && video.videoWidth) return "video";
  }
  if (visible(document.querySelector("#pinForm, input[type=password], input[autocomplete=one-time-code]")))
    return "login";
  if (visible(document.querySelector("#selkies-adaptive-sleep-overlay[data-open='1']")) ||
      window.__selkiesHasActiveFileTransfer?.()) return "paused";
  if (document.hidden) return "hidden";
  if (document.querySelector("#videoCanvas, #stream, .video-container, #status-display") ||
      window.__SELKIES_RUNTIME__ || /axi-sns-box|selkies/i.test(document.title))
    return "waiting";
  return document.body.innerText.trim() || document.querySelector("form, button, iframe") ? "interactive" : "loading";
})()
