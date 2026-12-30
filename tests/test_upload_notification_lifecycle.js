const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const src = path.join(__dirname, '../root/usr/share/selkies/selkies-dashboard/src');
const runtime = fs.readFileSync(path.join(src, 'selkies-runtime-overrides.js'), 'utf8');
const bridge = fs.readFileSync(path.join(src, 'selkies-uploader-bridge.js'), 'utf8');
const stallTimeoutMs = 90_000;

function runtimeSection(first, next) {
  const start = runtime.indexOf('  function ' + first + '(');
  const end = runtime.indexOf('  function ' + next + '(', start + 1);
  assert(start !== -1 && end !== -1, 'Expected runtime entry points ' + first + ' and ' + next);
  return runtime.slice(start, end);
}

function createPage() {
  let now = 1000;
  let nextTimer = 0;
  let uploadChannel;
  let lastInteraction = -Infinity;
  let highLoad = false;
  const timers = new Map();
  const listeners = new Map();
  class WebSocket extends EventTarget {
    static OPEN = 1;
    readyState = WebSocket.OPEN;
    sent = [];

    send(data) {
      this.sent.push(typeof data === 'string' ? data : Array.from(new Uint8Array(data)));
    }

    close() {
      this.readyState = 3;
      this.dispatchEvent(new Event('close'));
    }
  }
  const window = {
    WebSocket,
    location: new URL('https://upload.test/'),
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    },
    postMessage(data, origin) {
      assert.equal(origin, this.location.origin);
      this.setTimeout(() => {
        for (const listener of listeners.get('message') || []) listener({data, origin, source: window});
      }, 0);
    },
    setTimeout(callback, ms) {
      timers.set(++nextTimer, {at: now + ms, callback});
      return nextTimer;
    },
    clearTimeout(id) { timers.delete(id); }
  };
  const context = vm.createContext({
    window, document: {addEventListener() {}},
    Date: {now: () => now},
    ArrayBuffer, Uint8Array,
    BroadcastChannel: class {
      constructor(name) {
        assert.equal(name, 'selkies-upload-v1');
        uploadChannel = this;
      }
    },
    activityTasks: Object.create(null),
    managedFileTransfers: Object.create(null),
    fileTransferSockets: new WeakMap(),
    dynamicLatencyApplied: false,
    clamp: (value, min, max) => Math.max(min, Math.min(max, value)),
    formatBytes: (value) => value + ' B',
    isRecentlyInteractive: (ms) => now - lastInteraction < ms,
    recordActivityNotificationHistory() {},
    registerUploadTransportState() {},
    scheduleActivityRender() {},
    setHighLoadState(active) { highLoad = active; }
  });
  vm.runInContext(runtimeSection('setActivityTask', 'collectActivityTasks') +
    runtimeSection('collectActivityTasks', 'renderActivityTasks') +
    runtimeSection('showNativeNotice', 'bindClipboardActivity') +
    runtimeSection('installFileTransferTransportInterceptor', 'requestClipboardSync') +
    'bindFileTransferActivity(); installFileTransferTransportInterceptor();', context);
  vm.runInContext(bridge, context);

  function advance(ms) {
    const end = now + ms;
    for (;;) {
      const next = [...timers].filter(([, timer]) => timer.at <= end)
        .sort((left, right) => left[1].at - right[1].at)[0];
      if (!next) break;
      const [id, timer] = next;
      timers.delete(id);
      now = timer.at;
      timer.callback();
    }
    now = end;
  }

  return {
    advance,
    get tasks() { return [...context.collectActivityTasks()]; },
    get active() { return window.__selkiesHasActiveFileTransfer(); },
    get highLoad() { return highLoad; },
    interact() { lastInteraction = now; },
    openSocket() { return new WebSocket(); },
    sidecar(localId, status, uploadedBytes = 0, patch = {}) {
      uploadChannel.onmessage({data: {
        type: 'upload-summary',
        task: {localId, status, uploadedBytes, fileName: 'same.bin', size: 100, ...patch}
      }});
      advance(0);
    },
    native(payload) {
      window.postMessage({type: 'fileUpload', payload}, window.location.origin);
      advance(0);
    },
    legacy(status, patch = {}) {
      window.postMessage({
        type: 'fileUploadStatus',
        payload: {status, fileName: 'legacy.bin', fileSize: 100, ...patch}
      }, window.location.origin);
      advance(0);
    }
  };
}

test('continued input and unchanged upload summaries cannot pin an old notice', () => {
  const page = createPage();
  page.sidecar('stalled', 'creating');
  page.sidecar('stalled', 'uploading', 20);
  for (let elapsed = 1000; elapsed < stallTimeoutMs; elapsed += 1000) {
    page.advance(1000);
    page.interact();
    page.sidecar('stalled', elapsed % 2000 ? 'uploading' : 'retrying', 20);
  }
  assert(page.active, 'An upload can still make progress before the inactivity deadline');
  page.advance(1000);
  assert(!page.active, 'Unchanged byte counts must release the upload activity at the deadline');
  assert.equal(page.tasks.length, 1, 'Show one temporary notice while upload is unconfirmed');
  assert(page.tasks[0].expiresAt > 0);
  assert.notEqual(page.tasks[0].kind, 'success');
  page.advance(10_000);
  page.sidecar('stalled', 'uploading', 20);
  assert.equal(page.tasks.length, 0, 'A duplicate summary must not revive an expired notice');
  page.sidecar('stalled', 'uploading', 40);
  assert(page.active, 'A real byte advance can show the resumed upload');
  assert.equal(page.tasks[0].progress, 40);
});

test('terminal summaries are bounded and cannot clear a different upload with the same name', () => {
  const page = createPage();
  page.sidecar('first', 'uploading', 20);
  page.sidecar('second', 'uploading', 40);
  assert.deepEqual(page.tasks.map((task) => task.progress).sort(), [20, 40]);
  page.sidecar('first', 'completing', 100);
  assert(page.tasks.every((task) => task.progress < 100 && task.kind !== 'success'),
    'Sending all bytes is not a server confirmation');
  page.sidecar('first', 'complete', 100);
  page.sidecar('first', 'uploading', 60);
  page.advance(800);
  assert(page.active, 'The second upload is still active when the first one completes');
  assert(page.tasks.some((task) => task.kind === 'success'));
  page.sidecar('second', 'error', 40, {error: 'Transfer interrupted'});
  assert(!page.active);
  assert(page.tasks.some((task) => task.kind === 'error' && task.detail === 'Transfer interrupted'));
  page.advance(10_000);
  page.sidecar('first', 'complete', 100);
  page.sidecar('first', 'uploading', 80);
  page.sidecar('second', 'uploading', 60);
  page.sidecar('second', 'error', 40, {error: 'Transfer interrupted'});
  assert.equal(page.tasks.length, 0, 'Delayed or repeated summaries cannot revive finished notices');
  page.sidecar('second', 'queued');
  page.sidecar('second', 'creating');
  page.sidecar('second', 'uploading', 10);
  assert(page.active, 'An explicit retry can reuse an errored upload ID');
  page.sidecar('second', 'cancelled');
  page.sidecar('third', 'uploading', 10);
  assert(page.active, 'A distinct upload of the same filename can start');
  assert(page.tasks.some((task) => task.progress === 10));
});

test('queued and inactive tasks leave no persistent notice', () => {
  const page = createPage();
  page.sidecar('queued', 'queued');
  assert.equal(page.tasks.length, 0, 'Waiting in the queue does not create an upload notice');
  for (const status of ['paused', 'cancelled', 'needs-file']) {
    page.sidecar(status, 'uploading', 20);
    page.sidecar(status, status, 20);
    assert(!page.active, status + ' cannot leave a transfer active');
  }
  page.advance(10_000);
  assert.equal(page.tasks.length, 0);
});

test('a legacy upload without new bytes clears the high-load state', () => {
  const page = createPage();
  page.interact();
  page.legacy('start');
  page.legacy('progress', {receivedBytes: 20});
  assert(page.highLoad);
  page.advance(stallTimeoutMs + 10_000);
  assert(!page.active);
  assert(!page.highLoad);
  assert.equal(page.tasks.length, 0);
});

test('continuous input permits legacy chunks to finish before a second file starts', () => {
  const page = createPage();
  const socket = page.openSocket();
  page.interact();
  socket.send('FILE_UPLOAD_START:first.bin:3');
  socket.send(new Uint8Array([1, 10]));
  socket.send(new Uint8Array([1, 11]));
  socket.send(new Uint8Array([1, 12]));
  socket.send('FILE_UPLOAD_END:first.bin');
  socket.send('FILE_UPLOAD_START:second.bin:1');
  socket.send(new Uint8Array([1, 20]));
  socket.send('FILE_UPLOAD_END:second.bin');
  for (let i = 0; i < 10; i++) {
    page.interact();
    page.advance(10);
  }
  assert.deepEqual(socket.sent, [
    'FILE_UPLOAD_START:first.bin:3', [1, 10], [1, 11], [1, 12], 'FILE_UPLOAD_END:first.bin',
    'FILE_UPLOAD_START:second.bin:1', [1, 20], 'FILE_UPLOAD_END:second.bin'
  ]);
  page.legacy('done', {fileName: 'first.bin', fileSize: 3, receivedBytes: 3});
  page.legacy('done', {fileName: 'second.bin', fileSize: 1, receivedBytes: 1});
  page.advance(10_000);
  assert(!page.active);
  assert.equal(page.tasks.length, 0);
});

test('a socket close clears an unconfirmed legacy upload without silencing an active sidecar upload', () => {
  const page = createPage();
  const socket = page.openSocket();
  page.sidecar('parallel', 'uploading', 40);
  socket.send('FILE_UPLOAD_START:legacy.bin:100');
  page.legacy('start');
  socket.send(new Uint8Array([1, 10]));
  socket.send('FILE_UPLOAD_END:legacy.bin');
  page.advance(100);
  assert.equal(socket.sent.at(-1), 'FILE_UPLOAD_END:legacy.bin');
  assert(page.highLoad, 'The legacy upload is waiting for server confirmation');
  socket.close();
  assert(!page.highLoad, 'An HTTP upload cannot hold the legacy high-load flag');
  assert(page.active, 'The unrelated sidecar upload must stay active');
  assert(page.tasks.some((task) => task.kind === 'error'));
  page.advance(10_000);
  page.legacy('progress', {receivedBytes: 80});
  assert.deepEqual(page.tasks.map((task) => task.progress), [40]);
  page.sidecar('parallel', 'complete', 100);
  page.advance(10_000);
  assert(!page.active);
  assert.equal(page.tasks.length, 0);
});

test('native upload warnings and early failures expire without starting a transfer', () => {
  const page = createPage();
  page.native({status: 'warning', fileName: '_N/A_', message: 'Please let the ongoing upload complete'});
  assert.equal(page.tasks[0].kind, 'warning');
  assert.equal(page.tasks[0].detail, '请等待当前上传完成。');
  page.native({status: 'error', fileName: 'N/A', message: 'WebSocket not open.'});
  assert.equal(page.tasks.length, 1);
  assert.equal(page.tasks[0].kind, 'error');
  assert.equal(page.active, false);
  page.advance(5100);
  assert.equal(page.tasks.length, 0);
});

test('dashboard copy notices omit link contents and retain the standalone fallback', async () => {
  const bundle = fs.readFileSync(path.join(src, '../assets/index-CzFxBFXa.js'), 'utf8');
  const start = bundle.indexOf('Gi=async(g,L)=>{');
  const end = bundle.indexOf(',si=g=>', start);
  assert.ok(start > 0 && end > start);
  const notices = [], fallback = [];
  const context = {
    navigator: {clipboard: {writeText: async () => {}}},
    window: {__selkiesNativeNotice: (...args) => notices.push(args)},
    console: {error() {}, warn() {}}, x: key => key, Hi: update => fallback.push(...update([])),
    rn() {}, Gr: 5, vd: 100, yd: 100
  };
  const copy = vm.runInNewContext(bundle.slice(start, end), context);
  await copy('private-url', 'Player');
  context.navigator.clipboard.writeText = async () => { throw Error('denied'); };
  await copy('private-url', 'Player');
  assert.deepEqual(notices.map(args => args[1]), ['success', 'error']);
  assert.ok(!JSON.stringify(notices).includes('private-url'));
  assert.equal(fallback.length, 0);
  delete context.window.__selkiesNativeNotice;
  await copy('private-url', 'Player');
  assert.equal(fallback[0].status, 'error');
});
