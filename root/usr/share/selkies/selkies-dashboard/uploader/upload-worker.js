"use strict";

var DB_NAME = "selkies-upload-v1";
var STORE_NAME = "tasks";
var CHANNEL_NAME = "selkies-upload-v1";
var channel = new BroadcastChannel(CHANNEL_NAME);
var tasks = new Map();
var tokenState = null;
var schedulerRunning = false;
var MAX_RETRIES = 4;
var MAX_SESSION_RECOVERIES = 5;
var CHUNK_REQUEST_TIMEOUT_MS = 45000;
var DIAGNOSTIC_MAX_PATH_LENGTH = 180;
var DIAGNOSTIC_MAX_MESSAGE_LENGTH = 240;

function api(path) {
  return "../upload-api/v1/" + path;
}

function boundedString(value, maxLength) {
  var text = String(value == null ? "" : value);
  return text.length > maxLength ? text.slice(0, maxLength) + "..." : text;
}

function publishUploadDiagnostic(eventName, fields) {
  var payload = Object.assign({
    event: boundedString(eventName || "upload-worker", 48),
    timestampMs: Date.now()
  }, fields || {});
  payload.path = boundedString(String(payload.path || "upload-api/v1" ).split("?")[0], DIAGNOSTIC_MAX_PATH_LENGTH);
  if (payload.message != null) payload.message = boundedString(payload.message, DIAGNOSTIC_MAX_MESSAGE_LENGTH);
  if (payload.errorMessage != null) payload.errorMessage = boundedString(payload.errorMessage, DIAGNOSTIC_MAX_MESSAGE_LENGTH);
  if (payload.errorName != null) payload.errorName = boundedString(payload.errorName, 48);
  if (payload.errorCode != null) payload.errorCode = boundedString(payload.errorCode, 64);
  delete payload.authorization;
  delete payload.token;
  delete payload.headers;
  channel.postMessage({ type: "upload-diagnostic", diagnostic: payload });
}

function openDatabase() {
  return new Promise(function (resolve, reject) {
    var request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = function () {
      request.result.createObjectStore(STORE_NAME, { keyPath: "localId" });
    };
    request.onsuccess = function () { resolve(request.result); };
    request.onerror = function () { reject(request.error); };
  });
}

async function withStore(mode, callback) {
  var db = await openDatabase();
  return new Promise(function (resolve, reject) {
    var tx = db.transaction(STORE_NAME, mode);
    var result;
    try { result = callback(tx.objectStore(STORE_NAME)); } catch (error) { reject(error); return; }
    tx.oncomplete = function () { resolve(result); db.close(); };
    tx.onerror = function () { reject(tx.error); db.close(); };
  });
}

function persistedTask(task) {
  return {
    localId: task.localId,
    sessionId: task.sessionId || null,
    sessionEpoch: task.sessionEpoch || 0,
    fileName: task.fileName,
    size: task.size,
    lastModified: task.lastModified || 0,
    uploadedBytes: task.uploadedBytes || 0,
    uploadedChunks: task.uploadedChunks || [],
    chunkSize: task.chunkSize || 0,
    status: task.status === "complete" ? "complete" : "needs-file",
    createdAt: task.createdAt
  };
}

async function saveTask(task) {
  try {
    await withStore("readwrite", function (store) {
      if (task.status !== "cancelled") store.put(persistedTask(task));
    });
  } catch (error) {
    // A quota failure only disables local resume. It must not block the
    // server's final result, or prevent the next queued upload from running.
    if (!task.cacheWarning) publishUploadDiagnostic("upload-cache-error", { errorName: error.name });
    task.cacheWarning = true;
  }
}

async function removeTask(localId) {
  try {
    await withStore("readwrite", function (store) { store.delete(localId); });
  } catch (error) {
    publishUploadDiagnostic("upload-cache-error", { errorName: error.name });
  }
}

function publish(task, restored) {
  var snapshot = {
    localId: task.localId,
    sessionId: task.sessionId || null,
    sessionEpoch: Number(task.sessionEpoch) || 0,
    fileName: task.fileName,
    size: task.size,
    uploadedBytes: task.uploadedBytes || 0,
    speedBytesPerSecond: Math.round(task.speedBytesPerSecond || 0),
    status: task.status,
    error: task.error || ""
  };
  postMessage({ type: "task", task: snapshot });
  // Reopening the panel must not replay old completions or pending records
  // into the dashboard, including dashboards open in other tabs.
  if (!restored) channel.postMessage({ type: "upload-summary", task: snapshot });
}

async function getToken(force, signal) {
  var now = Math.floor(Date.now() / 1000);
  if (!force && tokenState && tokenState.expires_at > now + 20) return tokenState.token;
  var response = await fetch(api("token"), {
    method: "POST",
    signal: signal,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: "{}"
  });
  if (!response.ok) throw new Error("上传鉴权失败（HTTP " + response.status + "）");
  tokenState = await response.json();
  return tokenState.token;
}

async function authorizedFetch(url, options, retryAuth) {
  var token = await getToken(false, options.signal);
  var headers = new Headers(options.headers || {});
  headers.set("Authorization", "Bearer " + token);
  options.headers = headers;
  options.credentials = "same-origin";
  var response = await fetch(url, options);
  if (response.status === 401 && retryAuth !== false) {
    var code = await responseErrorCode(response);
    if (String(code).toLowerCase() === "stale_session") return response;
    token = await getToken(true, options.signal);
    headers.set("Authorization", "Bearer " + token);
    response = await fetch(url, options);
  }
  return response;
}

// Keep the timeout through response body consumption, including auth refresh.
// A stuck create/complete would otherwise hold up the entire serial queue.
async function withControlTimeout(task, operation) {
  var controller = new AbortController();
  if (task) task.controllers.add(controller);
  var timedOut = false;
  var timeoutId = setTimeout(function () {
    timedOut = true;
    controller.abort();
  }, CHUNK_REQUEST_TIMEOUT_MS);
  try {
    return await operation(controller.signal);
  } catch (error) {
    if (timedOut) throw new Error("上传服务响应超时，请检查上传结果后重试");
    throw error;
  } finally {
    clearTimeout(timeoutId);
    if (task) task.controllers.delete(controller);
  }
}

function sessionRequest(task, path, options) {
  return withControlTimeout(task, async function (signal) {
    options.signal = signal;
    var response = await authorizedFetch(api(path), options);
    if (options.method === "GET" && response.status === 404) return null;
    if (!response.ok) throw await responseError(response);
    if (options.method !== "DELETE") return response.json();
  });
}

// A quick pause/resume can put a task back in the queue while its previous
// request is still unwinding. Only schedule() may start the replacement run.
function interrupted(task) {
  return task.status === "paused" || task.status === "cancelled" || task.status === "queued";
}

async function createRemoteSession(task) {
  var remote = await sessionRequest(task, "sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_name: task.fileName, size: task.size })
  });
  if (interrupted(task)) return;
  task.sessionId = remote.id;
  task.sessionEpoch = Number(tokenState && tokenState.session_epoch) || 0;
  task.chunkSize = remote.chunk_size;
  task.uploadedBytes = remote.uploaded_bytes || 0;
  task.uploadedChunks = remote.uploaded_chunks || [];
  await saveTask(task);
}

async function refreshRemoteSession(task) {
  if (!task.sessionId) return false;
  var remote = await sessionRequest(task, "sessions/" + task.sessionId, { method: "GET" });
  if (interrupted(task)) return false;
  if (!remote) {
    task.sessionId = null;
    task.sessionEpoch = 0;
    return false;
  }
  var currentServiceChunkSize = Number(tokenState && tokenState.chunk_size) || 0;
  if (currentServiceChunkSize > 0
      && Number(remote.chunk_size) > currentServiceChunkSize
      && !task.sessionMigrationAttempted) {
    task.sessionMigrationAttempted = true;
    try {
      await sessionRequest(task, "sessions/" + task.sessionId, { method: "DELETE" });
    } catch (_) {}
    if (interrupted(task)) return false;
    task.sessionId = null;
    task.sessionEpoch = 0;
    task.chunkSize = 0;
    task.uploadedBytes = 0;
    task.uploadedChunks = [];
    await saveTask(task);
    publish(task);
    return false;
  }
  task.chunkSize = remote.chunk_size;
  task.uploadedBytes = remote.uploaded_bytes || 0;
  task.uploadedChunks = remote.uploaded_chunks || [];
  return true;
}

async function responseErrorCode(response) {
  try {
    var payload = await response.clone().json();
    return String(payload && (payload.error || payload.code) || "");
  } catch (_) {
    return "";
  }
}

async function responseError(response) {
  var payload = {};
  try { payload = await response.json(); } catch (_) {}
  var error = new Error(payload.message || payload.error || payload.code || ("HTTP " + response.status));
  error.code = String(payload.error || payload.code || "");
  error.status = response.status;
  return error;
}

function isRetryableChunkStatus(status) {
  return status === 401 || status === 408 || status === 425 || status === 429 || (status >= 500 && status <= 599);
}

function isRetryableChunkError(error) {
  if (!error) return false;
  if (isStaleSessionError(error)) return false;
  if (error.timeout === true || error.name === "TypeError" || error.name === "NetworkError") return true;
  return isRetryableChunkStatus(Number(error.status) || 0);
}

function uploadErrorMessage(error) {
  var status = Number(error && error.status) || 0;
  if (status === 413) return "代理拒绝了上传分片（HTTP 413），请检查外网代理大小限制或启用【回退旧版上传工具】";
  if (error && error.timeout) return "上传分片超时（45 秒），请检查外网代理或启用【回退旧版上传工具】";
  if (isRetryableChunkError(error)) return "网络上传失败，请检查外网代理或启用【回退旧版上传工具】";
  return String((error && error.message) || error || "上传失败");
}

function isStaleSessionError(error) {
  return !!error && String(error.code || "").toLowerCase() === "stale_session";
}

async function resetTaskForCurrentSession(task, recoveryCount) {
  if (interrupted(task)) return false;
  task.controllers.forEach(function (controller) { controller.abort(); });
  task.sessionId = null;
  task.sessionEpoch = 0;
  task.chunkSize = 0;
  task.uploadedBytes = 0;
  task.uploadedChunks = [];
  task.speedBytes = 0;
  task.speedBytesPerSecond = 0;
  task.staleSession = false;
  task.staleError = null;
  task.status = "retrying";
  task.error = "登录会话已切换，正在自动重建上传任务（" + recoveryCount + "/" + MAX_SESSION_RECOVERIES + "）";
  tokenState = null;
  await saveTask(task);
  publish(task);
  await sleep(Math.min(2500, recoveryCount * 500));
  return !interrupted(task);
}

function sleep(ms) {
  return new Promise(function (resolve) { setTimeout(resolve, ms); });
}

async function uploadChunk(task, index) {
  var start = index * task.chunkSize;
  var end = Math.min(task.size, start + task.chunkSize);
  var attempt = 0;
  while (attempt < MAX_RETRIES) {
    if (interrupted(task)) throw new DOMException("Aborted", "AbortError");
    if (task.staleSession) throw task.staleError || new Error("stale_session");
    var controller = new AbortController();
    var timedOut = false;
    var startedAt = Date.now();
    var path = "upload-api/v1/sessions/{session}/chunks/" + index;
    var chunkBytes = Math.max(0, end - start);
    task.controllers.add(controller);
    var timeoutId = null;
    var timeoutCleared = false;
    function clearChunkTimeout() {
      if (timeoutCleared) return;
      timeoutCleared = true;
      clearTimeout(timeoutId);
    }
    timeoutId = setTimeout(function () {
      timedOut = true;
      controller.abort();
    }, CHUNK_REQUEST_TIMEOUT_MS);
    publishUploadDiagnostic("upload-chunk-attempt", {
      path: path,
      chunkIndex: index,
      chunkBytes: chunkBytes,
      attempt: attempt + 1
    });
    try {
      var response = await authorizedFetch(api("sessions/" + task.sessionId + "/chunks/" + index), {
        method: "PUT",
        headers: { "Content-Type": "application/octet-stream" },
        body: task.file.slice(start, end),
        signal: controller.signal
      });
      if (!response.ok) throw await responseError(response);
      var remote = await response.json();
      // The server accepted the chunk; don't let a slow local IndexedDB write
      // turn that successful PUT into a misleading timeout.
      clearChunkTimeout();
      if (interrupted(task)) throw new DOMException("Aborted", "AbortError");
      var previous = task.uploadedBytes;
      // Parallel PUT replies can arrive out of order.
      if (remote.uploaded_bytes >= previous) {
        task.uploadedBytes = remote.uploaded_bytes;
        task.uploadedChunks = remote.uploaded_chunks;
      }
      updateSpeed(task, task.uploadedBytes - previous);
      await saveTask(task);
      publish(task);
      publishUploadDiagnostic("upload-chunk-success", {
        path: path,
        chunkIndex: index,
        chunkBytes: chunkBytes,
        attempt: attempt + 1,
        durationMs: Date.now() - startedAt,
        status: response.status
      });
      return;
    } catch (error) {
      if (interrupted(task)) throw error;
      if (timedOut) {
        error = new Error("chunk request timed out");
        error.name = "TimeoutError";
        error.timeout = true;
      }
      if (error && error.name === "AbortError") {
        if (task.staleSession) throw task.staleError || error;
        throw error;
      }
      if (isStaleSessionError(error)) {
        // Stop every in-flight/queued runner as soon as one request proves the
        // session stale.  uploadMissingChunks still all-settles those runners
        // before runTask creates a replacement session.
        task.staleSession = true;
        task.staleError = error;
        publishUploadDiagnostic("upload-chunk-failure", {
          path: path,
          chunkIndex: index,
          chunkBytes: chunkBytes,
          attempt: attempt + 1,
          durationMs: Date.now() - startedAt,
          status: Number(error && error.status) || 0,
          errorCode: error && error.code || "stale_session",
          errorName: error && error.name || "Error",
          errorMessage: error && error.message || "stale_session",
          timeout: false
        });
        task.controllers.forEach(function (controller) { controller.abort(); });
        throw error;
      }
      var retryable = isRetryableChunkError(error);
      attempt += 1;
      publishUploadDiagnostic("upload-chunk-failure", {
        path: path,
        chunkIndex: index,
        chunkBytes: chunkBytes,
        attempt: attempt,
        durationMs: Date.now() - startedAt,
        status: Number(error && error.status) || 0,
        errorCode: error && error.code || "",
        errorName: error && error.name || "Error",
        errorMessage: error && error.message || "",
        timeout: !!(error && error.timeout)
      });
      if (!retryable || attempt >= MAX_RETRIES) throw error;
      task.status = "retrying";
      task.error = "分片重试 " + attempt + "/" + MAX_RETRIES;
      publish(task);
      publishUploadDiagnostic("upload-chunk-retry", {
        path: path,
        chunkIndex: index,
        chunkBytes: chunkBytes,
        attempt: attempt,
        durationMs: Date.now() - startedAt,
        status: Number(error && error.status) || 0,
        errorCode: error && error.code || "",
        errorName: error && error.name || "Error",
        errorMessage: error && error.message || "",
        timeout: !!(error && error.timeout)
      });
      await sleep(Math.min(8000, 500 * Math.pow(2, attempt - 1)));
      if (interrupted(task)) {
        throw new DOMException("Aborted", "AbortError");
      }
      task.status = "uploading";
      task.error = "";
    } finally {
      clearChunkTimeout();
      task.controllers.delete(controller);
    }
  }
}

function updateSpeed(task, addedBytes) {
  var now = performance.now();
  var elapsed = Math.max(1, now - task.speedAt);
  task.speedBytes += Math.max(0, addedBytes);
  if (elapsed >= 700) {
    var instant = task.speedBytes * 1000 / elapsed;
    task.speedBytesPerSecond = task.speedBytesPerSecond
      ? task.speedBytesPerSecond * 0.65 + instant * 0.35
      : instant;
    task.speedBytes = 0;
    task.speedAt = now;
  }
}

async function uploadMissingChunks(task) {
  var total = Math.ceil(task.size / task.chunkSize);
  var uploaded = new Set(task.uploadedChunks || []);
  var indices = [];
  for (var index = 0; index < total; index += 1) {
    if (!uploaded.has(index)) indices.push(index);
  }
  var concurrency = Math.max(1, Math.min(6, Number(tokenState && tokenState.max_concurrency) || 3));
  var cursor = 0;
  async function runner() {
    while (cursor < indices.length) {
      var current = indices[cursor++];
      await uploadChunk(task, current);
    }
  }
  var runners = [];
  for (var count = 0; count < Math.min(concurrency, indices.length); count += 1) runners.push(runner());
  var results = await Promise.allSettled(runners);
  var failures = results.filter(function (result) { return result.status === "rejected"; });
  if (failures.length) {
    var staleFailure = failures.find(function (result) { return isStaleSessionError(result.reason); });
    throw (staleFailure || failures[0]).reason;
  }
}

async function runTask(task) {
  if (!task.file || task.status === "paused" || task.status === "cancelled" || task.status === "complete") return;
  task.controllers = task.controllers || new Set();
  var sessionRecoveries = 0;
  while (true) {
    task.status = "creating";
    task.error = "";
    task.staleSession = false;
    task.staleError = null;
    task.speedAt = performance.now();
    task.speedBytes = 0;
    try {
      publish(task);
      if (task.sessionId) await refreshRemoteSession(task);
      if (interrupted(task)) return;
      if (!task.sessionId) await createRemoteSession(task);
      if (interrupted(task)) return;
      task.status = "uploading";
      publish(task);
      await uploadMissingChunks(task);
      if (interrupted(task)) return;
      task.status = "completing";
      publish(task);
      var remote = await sessionRequest(task, "sessions/" + task.sessionId + "/complete", { method: "POST" });
      if (interrupted(task)) return;
      if (!remote || remote.completed === false || remote.uploaded_bytes !== task.size) {
        throw new Error("远端未确认文件已完整写入，请检查上传结果后重试");
      }
      task.uploadedBytes = remote.uploaded_bytes;
      task.status = "complete";
      task.speedBytesPerSecond = 0;
      publish(task);
      await saveTask(task);
      return;
    } catch (error) {
      if (interrupted(task)) return;
      if (isStaleSessionError(error) && sessionRecoveries < MAX_SESSION_RECOVERIES) {
        sessionRecoveries += 1;
        if (!(await resetTaskForCurrentSession(task, sessionRecoveries))) return;
        continue;
      }
      task.status = "error";
      task.error = isStaleSessionError(error)
        ? "登录会话持续被其他客户端接管，请关闭其他页面后重试"
        : uploadErrorMessage(error);
      publish(task);
      await saveTask(task);
      return;
    }
  }
}

async function schedule() {
  if (schedulerRunning) return;
  schedulerRunning = true;
  try {
    while (true) {
      var next = Array.from(tasks.values()).find(function (task) { return task.status === "queued"; });
      if (!next) break;
      await runTask(next);
    }
  } finally {
    schedulerRunning = false;
  }
}

function makeTask(file, existing) {
  return {
    localId: existing ? existing.localId : crypto.randomUUID(),
    sessionId: existing ? existing.sessionId : null,
    sessionEpoch: existing ? existing.sessionEpoch : 0,
    fileName: file.webkitRelativePath || file.name,
    size: file.size,
    lastModified: file.lastModified || 0,
    file: file,
    chunkSize: existing ? existing.chunkSize : 0,
    uploadedBytes: existing ? existing.uploadedBytes : 0,
    uploadedChunks: existing ? existing.uploadedChunks : [],
    status: "queued",
    error: "",
    createdAt: existing ? existing.createdAt : Date.now(),
    speedAt: performance.now(),
    speedBytes: 0,
    speedBytesPerSecond: 0,
    staleSession: false,
    staleError: null,
    sessionMigrationAttempted: existing ? !!existing.sessionMigrationAttempted : false,
    controllers: new Set()
  };
}

async function addFiles(files) {
  for (var file of files) {
    var existing = Array.from(tasks.values()).find(function (task) {
      return task.status === "needs-file"
        && task.fileName === (file.webkitRelativePath || file.name)
        && task.size === file.size
        && (!task.lastModified || task.lastModified === file.lastModified);
    });
    if (existing) tasks.delete(existing.localId);
    var task = makeTask(file, existing);
    tasks.set(task.localId, task);
    await saveTask(task);
    publish(task);
  }
  schedule();
}

async function cancelTask(task) {
  task.status = "cancelled";
  task.error = "";
  task.speedBytesPerSecond = 0;
  task.controllers.forEach(function (controller) { controller.abort(); });
  publish(task);
  await removeTask(task.localId);
  if (task.sessionId) {
    try { await sessionRequest(null, "sessions/" + task.sessionId, { method: "DELETE" }); } catch (_) {}
  }
}

async function restoreTasks() {
  var db = await openDatabase();
  var records = await new Promise(function (resolve, reject) {
    var tx = db.transaction(STORE_NAME, "readonly");
    var request = tx.objectStore(STORE_NAME).getAll();
    request.onsuccess = function () { resolve(request.result || []); };
    request.onerror = function () { reject(request.error); };
  });
  db.close();
  records.forEach(function (record) {
    if (tasks.has(record.localId)) return;
    record.file = null;
    record.status = record.status === "complete" ? "complete" : "needs-file";
    record.controllers = new Set();
    record.speedBytesPerSecond = 0;
    tasks.set(record.localId, record);
    publish(record, true);
  });
}

onmessage = async function (event) {
  var message = event.data || {};
  if (message.type === "init") {
    try {
      await withControlTimeout(null, function (signal) { return getToken(false, signal); });
      await restoreTasks();
      postMessage({ type: "ready" });
    } catch (error) {
      postMessage({ type: "service-error", error: String(error && error.message || error) });
    }
    return;
  }
  if (message.type === "add-files") {
    await addFiles(message.files || []);
    return;
  }
  if (message.type === "retry-all") {
    tasks.forEach(function (task) {
      if (task.status === "error" && task.file) task.status = "queued";
    });
    schedule();
    return;
  }
  if (message.type === "clear-finished") {
    for (var task of Array.from(tasks.values())) {
      if (task.status === "complete" || task.status === "cancelled") {
        tasks.delete(task.localId);
        await removeTask(task.localId);
        postMessage({ type: "remove", localId: task.localId });
      }
    }
    return;
  }
  var task = tasks.get(message.localId);
  if (!task || task.status === "cancelled" || task.status === "complete") return;
  if (message.type === "pause") {
    if (task.status !== "uploading" && task.status !== "retrying") return;
    task.status = "paused";
    task.speedBytesPerSecond = 0;
    task.error = "";
    task.controllers.forEach(function (controller) { controller.abort(); });
    publish(task);
    await saveTask(task);
  } else if (message.type === "resume" && task.file && task.status === "paused") {
    task.status = "queued";
    await saveTask(task);
    publish(task);
    schedule();
  } else if (message.type === "retry" && task.file && task.status === "error") {
    task.status = "queued";
    task.error = "";
    publish(task);
    schedule();
  } else if (message.type === "cancel") {
    await cancelTask(task);
  }
};
