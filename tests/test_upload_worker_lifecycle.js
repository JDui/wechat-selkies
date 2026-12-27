const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const worker = fs.readFileSync(path.join(__dirname,
  '../root/usr/share/selkies/selkies-dashboard/uploader/upload-worker.js'), 'utf8');

function setupWorker(fetchSession, records = new Map()) {
  const broadcasts = [];
  const panelMessages = [];
  const timers = new Map();
  let nextTimer = 0;
  let nextId = 0;
  const context = vm.createContext({
    onmessage: null,
    AbortController, DOMException, Headers,
    crypto: {randomUUID: () => String(++nextId)},
    performance: {now: () => 0},
    BroadcastChannel: class {
      postMessage(message) { broadcasts.push(message); }
    },
    postMessage(message) { panelMessages.push(message); },
    setTimeout(callback) {
      timers.set(++nextTimer, callback);
      return nextTimer;
    },
    clearTimeout(id) { timers.delete(id); },
    async fetch(url, options) {
      if (url.endsWith('/token')) {
        return ok({token: 'test-token', expires_at: Number.MAX_SAFE_INTEGER});
      }
      return fetchSession(url, options);
    }
  });
  vm.runInContext(worker, context);
  context.withStore = async (_mode, callback) => callback({
    put(record) { records.set(record.localId, record); },
    delete(id) { records.delete(id); }
  });
  context.openDatabase = async () => ({
    close() {},
    transaction() {
      return {objectStore: () => ({
        getAll() {
          const request = {result: [...records.values()].map((record) => ({...record}))};
          queueMicrotask(() => request.onsuccess());
          return request;
        }
      })};
    }
  });
  return {
    broadcasts, panelMessages, records,
    send: (data) => context.onmessage({data}),
    expireRequests() {
      for (const callback of [...timers.values()]) callback();
    },
    statuses(fileName) {
      return panelMessages.filter((message) => message.task?.fileName === fileName)
        .map((message) => message.task.status);
    }
  };
}

function ok(data) {
  return {ok: true, status: 200, async json() { return data; }};
}

function stallUntilAborted(signal) {
  return new Promise((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(signal.reason), {once: true});
  });
}

async function until(predicate, description) {
  for (let attempt = 0; attempt < 200; attempt++) {
    if (predicate()) return;
    await Promise.resolve();
  }
  assert.fail(description);
}

test('cancelling a pending session creation prevents a late upload and advances the queue', async () => {
  let createRequested = false;
  let createAborted = false;
  const fixture = setupWorker((url, options) => {
    if (url.endsWith('/sessions')) {
      const name = JSON.parse(options.body).file_name;
      if (name === 'cancel.bin') {
        createRequested = true;
        options.signal?.addEventListener('abort', () => { createAborted = true; });
        return stallUntilAborted(options.signal);
      }
      return ok({id: 'next', chunk_size: 512, uploaded_bytes: 1, uploaded_chunks: [0]});
    }
    assert(url.endsWith('/sessions/next/complete'));
    return ok({uploaded_bytes: 1});
  });
  await fixture.send({type: 'add-files', files: [
    {name: 'cancel.bin', size: 1}, {name: 'next.bin', size: 1}
  ]});
  await until(() => createRequested, 'The first create request was never started');
  const cancel = fixture.panelMessages.find((message) => message.task?.fileName === 'cancel.bin').task.localId;
  await fixture.send({type: 'cancel', localId: cancel});
  assert(createAborted, 'Cancelling must abort the in-flight create request');
  await until(() => fixture.statuses('next.bin').includes('complete'), 'A cancelled task blocked the queue');
  assert.deepEqual(fixture.statuses('cancel.bin'), ['queued', 'creating', 'cancelled']);
  assert(!fixture.records.has(cancel), 'A cancelled record must stay deleted');
});

test('a missing final response releases the worker and restored records stay in the panel', async () => {
  const records = new Map([
    ['restored-complete', {localId: 'restored-complete', fileName: 'old.bin', status: 'complete'}],
    ['restored-needs-file', {localId: 'restored-needs-file', fileName: 'resume.bin', status: 'needs-file'}]
  ]);
  let waitingForFinal = false;
  const fixture = setupWorker((url, options) => {
    if (url.endsWith('/sessions')) {
      const id = JSON.parse(options.body).file_name;
      return ok({id, chunk_size: 512, uploaded_bytes: 1, uploaded_chunks: [0]});
    }
    if (url.endsWith('/sessions/stalled.bin/complete')) {
      return {ok: true, status: 200, json() {
        waitingForFinal = true;
        return stallUntilAborted(options.signal);
      }};
    }
    assert(url.endsWith('/sessions/next.bin/complete'));
    return ok({uploaded_bytes: 1});
  }, records);
  await fixture.send({type: 'init'});
  assert.deepEqual(fixture.statuses('old.bin'), ['complete']);
  assert.deepEqual(fixture.statuses('resume.bin'), ['needs-file']);
  assert(!fixture.broadcasts.some((message) => message.type === 'upload-summary'));
  await fixture.send({type: 'add-files', files: [
    {name: 'stalled.bin', size: 1}, {name: 'next.bin', size: 1}
  ]});
  await until(() => waitingForFinal, 'The first finalization request did not reach the response body');
  fixture.expireRequests();
  await until(() => fixture.statuses('next.bin').includes('complete'), 'An unanswered finalization blocked the queue');
  assert.equal(fixture.statuses('stalled.bin').at(-1), 'error');
});

test('a successful HTTP status does not confirm an incomplete upload', async () => {
  for (const receipt of [{completed: false, uploaded_bytes: 1}, {completed: true, uploaded_bytes: 0}]) {
    const fixture = setupWorker((url) => {
      if (url.endsWith('/sessions')) {
        return ok({id: 'incomplete', chunk_size: 512, uploaded_bytes: 1, uploaded_chunks: [0]});
      }
      assert(url.endsWith('/sessions/incomplete/complete'));
      return ok(receipt);
    });
    await fixture.send({type: 'add-files', files: [{name: 'incomplete.bin', size: 1}]});
    await until(() => {
      const lastStatus = fixture.statuses('incomplete.bin').at(-1);
      return lastStatus === 'error' || lastStatus === 'complete';
    }, 'The worker did not report a final upload state');
    assert.deepEqual(fixture.statuses('incomplete.bin'), ['queued', 'creating', 'uploading', 'completing', 'error']);
    assert(!fixture.broadcasts.some((message) => message.task?.status === 'complete'));
  }
});
