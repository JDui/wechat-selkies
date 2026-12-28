// Slow responses and disconnects must not accumulate periodic HTTP requests.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(path.join(__dirname, "../root/usr/share/selkies/selkies-dashboard/src/selkies-runtime-overrides.js"), "utf8");
function functionSource(name) {
  const start = source.indexOf("  function " + name + "(");
  assert(start >= 0, name + " not found");
  const end = source.indexOf("\n  function ", start + 1);
  assert(end > start, name + " end not found");
  return source.slice(start, end);
}
async function settle() {
  for (let i = 0; i < 12; i += 1) await Promise.resolve();
}
function harness(names) {
  const requests = [];
  const intervals = [];
  const timers = new Map();
  let nextTimer = 0;
  const listeners = {};
  const context = {
    now: 10000, redirects: 0,
    notificationPollTimer: null, notificationPollInFlight: false,
    notificationCursor: 0, notificationCursorKey: "notification-cursor",
    localLinkPollTimer: null, localLinkPollInFlight: false,
    localLinkCursor: 0, localLinkCursorKey: "link-cursor",
    LOCAL_LINK_OPEN_ENABLED: true, LOCAL_LINK_POLL_INTERVAL_MS: 800,
    adaptiveSleepStatusInFlight: false,
    notificationActivityInFlight: false, notificationActivityPending: false,
    lastNotificationActivityReportAt: 0,
    adaptiveSleepActivityInFlight: false, adaptiveSleepActivityPending: false,
    adaptiveSleepLastActivityPostAt: 0,
    sessionCheckInFlight: false, lastSessionCheckAt: 0,
    activeUnreadClearRequest: null, activeUnreadClearLastAt: 0,
    wechatUnread: true, qqUnread: false, pendingUnreadClearApp: "",
    pendingAlerts: { wechat: 1, qq: 0 },
    WS_SESSION_ID: "", WS_SESSION_EPOCH: 0,
    Promise, encodeURIComponent,
    AbortSignal: { timeout(ms) {
      assert.strictEqual(ms, context.expectedTimeout || 5000, "longer timeout only for an explicit wait");
      const controller = new AbortController();
      context.nextController = controller;
      return controller.signal;
    } },
    notificationApiPath: suffix => "notifications/" + suffix,
    localLinkApiPath: suffix => "links/" + suffix,
    containerSleepApiPath: suffix => "sleep/" + suffix,
    authBasePath: () => "auth/", withSessionIdentity: url => url,
    parseTimestamp: value => Number(value) || 0,
    setStoredValue() {}, recordSessionClientNotification() {},
    setUnreadState() {}, clearPendingUnreadClearState() {},
    scheduleAutoSplitForPinSession() {}, syncUnreadDockState() {}, renderDebugToolsSection() {},
    applyNotificationEvents() {}, applyLocalLinkEvents() {}, applyAdaptiveSleepStatus() {},
    startLocalLinkHistoryMount() {}, reportFrontendInteractionState() {},
    loadNotificationBridgeState: () => Promise.resolve(),
    forcePinLogin: () => { context.redirects += 1; },
    document: { hidden: false, addEventListener: (name, fn) => { listeners[name] = fn; } },
    window: {
      fetch(url, options) {
        const request = { url, options, controller: context.nextController };
        requests.push(request);
        return new Promise((resolve, reject) => {
          request.respond = (payload, status = 200) => resolve({
            ok: status >= 200 && status < 300, status,
            json: () => Promise.resolve(payload)
          });
          request.stallBody = () => resolve({ ok: true, status: 200, json: () => new Promise((_resolve, bodyReject) => {
            options.signal.addEventListener("abort", () => bodyReject(new Error("body aborted")), { once: true });
          }) });
          request.reject = reject;
          options.signal.addEventListener("abort", () => reject(new Error("request aborted")), { once: true });
        });
      },
      setInterval(fn) { intervals.push(fn); return intervals.length; },
      clearInterval(id) { intervals[id - 1] = null; },
      setTimeout(fn, ms) { timers.set(++nextTimer, {fn, ms}); return nextTimer; },
      clearTimeout(id) { timers.delete(id); },
      addEventListener: (name, fn) => { listeners[name] = fn; },
      sessionStorage: { setItem() {} }
    }
  };
  context.Date = { now: () => context.now };
  vm.createContext(context);
  vm.runInContext(names.map(functionSource).join("\n"), context);
  function tick(ms) {
    assert.strictEqual(timers.size, 1, "exactly one renewal scheduled");
    const [id, timer] = [...timers.entries()][0];
    assert.strictEqual(timer.ms, ms);
    timers.delete(id);
    timer.fn();
  }
  return { context, requests, intervals, listeners, timers, tick };
}

// A delayed pull and a new message during navigation must work in either order.
{
  const { context } = harness(["setUnreadState", "syncUnreadDockState", "getUnreadTitleText"]);
  context.pendingAlerts = { qq: 0, wechat: 0 };
  context.readThrough = { qq: 0, wechat: 0 };
  context.BASE_BRAND_TITLE = "App";
  const badges = new Set(["wechat"]);
  context.document.getElementById = () => null;
  context.window.selkiesAggregate = { hasUnread: app => badges.has(app), setUnread() {} };
  context.setUnreadState("qq", true, 4);
  assert.equal(context.getUnreadTitleText(), "【未读*微信与QQ】App");
  context.setUnreadState("qq", false, 6);
  context.setUnreadState("qq", true, 5);
  assert.equal(context.getUnreadTitleText(), "【未读*微信】App");
  context.setUnreadState("wechat", false, 6);
  assert.equal(context.wechatUnread, true, "another conversation still needs attention");
  context.setUnreadState("qq", true, 8);
  context.setUnreadState("qq", false, 7);
  assert.equal(context.qqUnread, true, "an older click cannot acknowledge the new arrival");
  badges.clear();
  context.setUnreadState("qq", false, 8);
  assert.equal(context.getUnreadTitleText(), "App");
}

async function checkPoller(names, start, trigger) {
  const state = harness(names);
  const { context, requests } = state;
  context[start]();
  for (let i = 0; i < 30; i += 1) trigger(state);
  assert.strictEqual(requests.length, 1, start + " must keep one request in flight");
  requests[0].stallBody();
  await settle();
  trigger(state);
  assert.strictEqual(requests.length, 1, "a pending response body also holds the gate");
  requests[0].controller.abort();
  await settle();
  trigger(state);
  assert.strictEqual(requests.length, 2, "timeout releases the gate for the next cycle");
  requests[1].respond({ ok: true, events: [], latest_id: 0 });
  await settle();
  trigger(state);
  assert.strictEqual(requests.length, 3, "success releases the gate");
  requests[2].reject(new Error("offline"));
  await settle();
  trigger(state);
  assert.strictEqual(requests.length, 4, "network failure releases the gate");
  requests[3].respond(null);
  await settle();
}

async function checkAvatarRevisionOptIn() {
  const { context, requests, intervals } = harness(["startNotificationEventPoller"]);
  const aggregate = context.window.selkiesAggregate = { enabled: true, revision: 41 };
  context.startNotificationEventPoller();
  assert(requests[0].url.includes("aggregate_revision=41"));
  assert.strictEqual(requests[0].options.headers["X-Selkies-Avatar-Revision"], "41");
  requests[0].respond({ ok: true, events: [], latest_id: 0 });
  await settle();
  aggregate.revision = -1;
  intervals[0]();
  assert(!requests[1].url.includes("aggregate_revision="));
  assert.strictEqual(requests[1].options.headers["X-Selkies-Avatar-Revision"], undefined);
  requests[1].respond(null);
  await settle();
}

async function checkNegotiatedWait() {
  const { context, requests, intervals, timers, tick, listeners } = harness(["startNotificationEventPoller"]);
  context.expectedTimeout = 16000;
  const aggregate = context.window.selkiesAggregate = { protocol: 2, enabled: true, revision: 8 };
  context.startNotificationEventPoller();
  assert(requests[0].url.endsWith("&aggregate_revision=8&wait=1&linger=1"));
  assert.strictEqual(requests[0].options.headers["X-Selkies-Delta"], "2");
  requests[0].respond({ ok: true, latest_id: 9, metrics: {}, events: [] });
  await settle();
  assert.strictEqual(intervals[0], null, "no periodic callbacks while server is waiting");
  context.document.hidden = true;
  tick(65);
  assert(requests[1].url.includes("since=9&aggregate_revision=8&wait=1&linger=1&background=1"));
  requests[1].stallBody();
  await settle();
  context.document.hidden = false;
  for (let i = 0; i < 20; i++) listeners.visibilitychange();
  assert.strictEqual(requests.length, 2, "never overlap on visibility changes");
  assert.strictEqual(timers.size, 0);
  requests[1].controller.abort();
  await settle();
  tick(600);
  assert(!requests[2].url.includes("background"));
  requests[2].respond({ ok: true, latest_id: 9, events: [] });
  await settle();
  aggregate.enabled = false;
  context.expectedTimeout = 5000;
  tick(600);
  assert(!requests[3].url.includes("wait="));
  requests[3].respond(null);
  await settle();
  tick(1200);
}

async function checkLinkWait() {
  const { context, requests, intervals, tick, listeners } = harness(["pollLocalLinkEvents", "startLocalLinkEventPoller"]);
  context.expectedTimeout = 16000;
  context.window.selkiesAggregate = {enabled: true};
  context.startLocalLinkEventPoller();
  assert.strictEqual(requests[0].url, "links/pull?since=0&wait=1");
  requests[0].respond({ok: true, latest_id: 3, events: [], waited: true});
  await settle();
  assert.strictEqual(intervals[0], null);
  tick(65);
  assert.strictEqual(requests[1].url, "links/pull?since=3&wait=1");
  listeners.focus();
  assert.strictEqual(requests.length, 2);
  requests[1].respond({ok: true, latest_id: 3, events: []});
  await settle();
  context.expectedTimeout = 5000;
  context.document.hidden = true;
  tick(800);
  assert.strictEqual(requests[2].url, "links/pull?since=3");
  requests[2].respond({ok: true, latest_id: 3, events: []});
  await settle();
  context.window.performance = {getEntriesByType: () => [{nextHopProtocol: "h2"}]};
  context.expectedTimeout = 16000;
  tick(800);
  assert.strictEqual(requests[3].url, "links/pull?since=3&wait=1");
}

async function checkActivity(name) {
  const { context, requests } = harness([name]);
  context[name](true);
  context.now += 2000;
  for (let i = 0; i < 30; i += 1) context[name](true);
  assert.strictEqual(requests.length, 1, "activity updates must coalesce while pending");
  requests[0].controller.abort();
  await settle();
  assert.strictEqual(requests.length, 2, "flush the latest activity once after timeout");
  assert.strictEqual(JSON.parse(requests[1].options.body).ts, context.now, "flush current activity time");
  requests[1].respond(null);
  await settle();
  assert.strictEqual(requests.length, 2, "a cleared pending flag must not retry indefinitely");
  context[name](false);
  assert.strictEqual(requests.length, 2, "retain the existing 900 ms activity throttle");
}

function checkMailHandoff() {
  const { context } = harness(["sanitizeLocalLinkUrl", "isPrivateQQLink", "applyLocalLinkEvents"]);
  context.window.location = { href: "https://desktop.example.org/" };
  const prompts = [], links = [], notifications = [];
  Object.assign(context, {
    URL, NOTIFICATION_MERGE_WINDOW_MS: 1000,
    showLocalLinkPrompt: event => prompts.push(event.url),
    addLocalLinkHistoryEntry: event => links.push(event.url),
    recordNotificationCenterEvent: event => notifications.push(event.url)
  });
  const targets = [
    "https://mail.qq.com/cgi-bin/login?ticket=fixture",
    "https://wx.mail.qq.com/inbox#fixture",
    "https://xui.ptlogin2.qq.com/login?ticket=fixture",
    "https://graph.qq.com/oauth2.0/authorize?state=fixture",
    "https://mail.qq.com.example.org/ordinary",
    "https://example.org/?ref=mail.qq.com"
  ];
  context.applyLocalLinkEvents(targets.map((url, index) => ({ id: index + 1, url })));
  assert.deepStrictEqual(prompts, targets, "native handoff must retain the original destination for confirmation");
  assert.deepStrictEqual(links, targets.slice(4), "private QQ links must not be saved in link history");
  assert.deepStrictEqual(notifications, links, "notification history must follow the same rule");
  assert.strictEqual(context.localLinkCursor, targets.length);
}

(async () => {
  checkMailHandoff();
  await checkPoller(["startNotificationEventPoller"], "startNotificationEventPoller", state => state.intervals[0]());
  await checkAvatarRevisionOptIn();
  await checkNegotiatedWait();
  await checkLinkWait();
  await checkPoller(["pollLocalLinkEvents", "startLocalLinkEventPoller"], "startLocalLinkEventPoller", state => {
    state.intervals[0]();
    state.listeners.focus();
    state.listeners.visibilitychange();
  });
  await checkPoller(["loadContainerSleepStatus", "pollAdaptiveSleepStatus"], "pollAdaptiveSleepStatus", state => state.context.pollAdaptiveSleepStatus());
  await checkPoller(["fetchActiveRemoteApp", "clearUnreadFromActiveRemoteApp"], "clearUnreadFromActiveRemoteApp", state => {
    state.context.now += 300;
    state.context.clearUnreadFromActiveRemoteApp();
  });
  await checkActivity("reportFrontendInteractionState");
  await checkActivity("postContainerSleepActivity");

  const { context, requests } = harness(["refreshSessionIdentity"]);
  context.refreshSessionIdentity(true);
  for (let i = 0; i < 30; i += 1) context.refreshSessionIdentity(true);
  assert.strictEqual(requests.length, 1, "focus events must not stack session requests");
  requests[0].controller.abort();
  await settle();
  assert.strictEqual(context.redirects, 0, "timeout must not log out a valid session");
  context.refreshSessionIdentity(true);
  requests[1].respond({ ok: true, session_id: "session", session_epoch: 3 });
  await settle();
  assert.strictEqual(context.WS_SESSION_ID, "session");
  context.refreshSessionIdentity(true);
  requests[2].respond(null, 401);
  await settle();
  assert.strictEqual(context.redirects, 1, "preserve the existing unauthorized redirect");
  console.log("runtime polling bounds regression checks passed");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
