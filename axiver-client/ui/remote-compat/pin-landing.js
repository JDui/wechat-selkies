// The PIN page appends Date.now() to bypass cached login responses. The
// request has already succeeded at document creation. Selkies derives its
// storage prefix from location.href, so remove only that transient key
// before any preference or player script runs, without navigating again.
(() => {
  if (window !== window.top || !/^https?:$/.test(location.protocol)) return;
  const query = location.search.slice(1).split("&");
  const stable = query.filter(part => !/^_pin=\d{13}$/.test(part));
  if (stable.length === query.length) return;
  const url = new URL(location.href);
  url.search = stable.join("&");
  history.replaceState(history.state, "", url.href);
})();
