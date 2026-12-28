"""Thin X11 drag-and-drop adapter; Rust sidecar owns copy, cache and job state."""
import json
import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class DownloadError(ValueError):
    pass


ERROR_MESSAGES = {
    "source-outside-allowed-roots": "此文件暂不支持直接下载，请先另存到下载目录",
    "source-missing": "源文件不存在，请先在聊天应用中下载完整附件后重试",
    "permission-denied": "容器没有读取该文件的权限",
    "size-limit": "文件大小或临时缓存总量超出限制",
    "insufficient-space": "临时缓存空间不足",
    "source-changed": "源文件仍在写入或已变化，请下载完成后重试",
    "session-or-job-expired": "文件准备超时或会话已失效，请重新拖入",
    "regular-file-required": "仅支持普通文件，不支持目录或设备",
    "one-file-at-a-time": "请每次拖入一个文件",
    "already-preparing": "已有文件正在准备，请稍后重试",
    "queue-full": "下载任务已满，请稍后重试",
    "session-expired": "会话已失效，请重新登录后重试",
    "download-expired": "下载任务已过期，请重新拖入文件",
    "io-error": "文件读取失败，请检查附件是否已下载完成",
}


def error_details(error):
    code = str(error) if isinstance(error, DownloadError) else "io-error"
    return code, ERROR_MESSAGES.get(code, ERROR_MESSAGES["io-error"])


DOWNLOAD = "download"


def _valid_box(box):
    return (isinstance(box, list) and len(box) == 4 and all(type(n) is int for n in box)
            and min(box[:2]) >= 0 and min(box[2:]) > 0
            and max(box[0] + box[2], box[1] + box[3]) <= 32767)


def _inside(box, x, y):
    return bool(box and box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3])


def _routes(rect, forward):
    if rect is not None and not _valid_box(rect):
        raise DownloadError("invalid-geometry")
    if forward is None:
        return rect, ()
    if not isinstance(forward, dict) or not _valid_box(forward.get("area")):
        raise DownloadError("invalid-geometry")
    area, rows = forward["area"], forward.get("rows")
    if not isinstance(rows, list) or len(rows) > 64:
        raise DownloadError("invalid-geometry")
    tokens = set()
    boxes = []
    for row in rows:
        if (not isinstance(row, list) or len(row) != 5 or not _valid_box(row[:4])
                or not isinstance(row[4], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", row[4])
                or row[4] == DOWNLOAD or row[4] in tokens):
            raise DownloadError("invalid-geometry")
        boxes.append(row[:4])
        tokens.add(row[4])
    if rect:
        boxes.append(rect)
    for i, (x, y, w, h) in enumerate(boxes):
        if (not _inside(area, x, y) or not _inside(area, x + w - 1, y + h - 1)
                or any(x < a + c and x + w > a and y < b + d and y + h > b
                       for a, b, c, d in boxes[:i])):
            raise DownloadError("invalid-geometry")
    return area, tuple(map(tuple, rows))


class Downloads:
    def __init__(self, identity):
        self.identity = identity
        self.port = int(os.environ.get("SELKIES_UPLOAD_PORT", os.environ.get("SELKIES_CONTAINER_SLEEP_PORT", os.environ.get("LOCAL_LINK_BRIDGE_PORT", "38084"))))
        self.lock = threading.RLock()
        self.lease = None
        self.phase = "idle"
        self.error = ""
        self.error_id = ""
        self.native_ready = False
        self.target = self.transfer = ""
        self.dwell_target, self.dwell_due, self.dwell_state = "", 0, ""
        self.forwarding = False

    def _sidecar_request(self, path, method="GET", payload=None, timeout=3.0):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
                return response.status, json.loads(body or "{}")
        except HTTPError as error:
            try:
                body = error.read().decode("utf-8", errors="replace")
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            code = str(payload.get("error") or "io-error")
            raise DownloadError(code) from error
        except (URLError, TimeoutError, OSError) as error:
            raise DownloadError("io-error") from error

    def configure(self, sid, client, rect, forward=None):
        if not isinstance(client, str) or not 16 <= len(client) <= 80 or not client.isalnum():
            raise DownloadError("invalid-client")
        area, rows = _routes(rect, forward)
        if area and (not isinstance(sid, tuple) or len(sid) != 2 or not sid[0]):
            raise DownloadError("session-expired")
        with self.lock:
            now = time.monotonic()
            if area is None:
                if self.lease and self.lease[:2] == (sid, client):
                    self.lease = None
                    if self.phase in ("target", "dragging", "unsupported", "forward-target", "hover-target", "receiving"):
                        self.phase = "idle"
                return
            if self.lease and self.lease[2] > now and self.lease[:2] != (sid, client):
                if self.lease[0] == self.identity():
                    raise DownloadError("another-page-active")
            if not self.lease or self.lease[:2] != (sid, client) or self.lease[2] < now:
                self.target = self.transfer = self.error = self.error_id = ""
                self.dwell_target, self.dwell_due, self.dwell_state = "", 0, ""
                self.phase = "idle"
            self.lease = (sid, client, now + 3, rect, area, rows)

    def current(self):
        with self.lock:
            lease = self.lease
            if not lease or lease[2] < time.monotonic() or lease[0] != self.identity():
                return None
            return lease

    def geometry(self):
        lease = self.current()
        return lease[4] if lease else None

    @staticmethod
    def route(lease, x, y):
        if not lease:
            return None
        if _inside(lease[3], x, y):
            return DOWNLOAD
        return next((row[4] for row in lease[5] if _inside(row, x, y)), None)

    def destination(self, lease, x, y):
        current = self.current()
        if not current or not lease or current[:2] != lease[:2]:
            return None
        # A reflow between Enter and Drop must never redirect an attachment.
        route = self.route(lease, x, y)
        return route if route == self.route(current, x, y) else None

    def event(self, phase, **fields):
        with self.lock:
            if phase == "dwell":
                self.dwell_target, self.dwell_due = fields["target"], fields["due"]
                self.dwell_state = "waiting" if self.dwell_target else ""
                return
            if phase == "ready":
                self.native_ready = True
            if self.forwarding:
                return
            self.target = ""
            if phase == "position" and fields.get("target", DOWNLOAD):
                if fields.get("hover_only"):
                    self.phase, self.target = "hover-target", fields["target"]
                elif not fields.get("accepted"):
                    self.phase = "unsupported"
                elif fields.get("target", DOWNLOAD) == DOWNLOAD:
                    self.phase = "target"
                else:
                    self.phase = "forward-target"
                    self.target = fields["target"]
            elif phase == "drop" and self.phase == "forward-target":
                self.phase = "receiving"
            elif phase in ("armed", "enter", "position"):
                self.phase = "dragging"
            elif (phase in ("received", "idle", "leave", "cancelled")
                  and self.phase not in ("error", "forwarded")):
                self.phase = "idle"

    def hover(self, lease, token, window, serial):
        from aggregate_forward import request_hover
        box = next((row[:4] for row in lease[5] if row[4] == token), None)
        if not box or self.forwarding:
            return

        with self.lock:
            due = self.dwell_due
            self.dwell_state = "opening"

        def work():
            try:
                ok = request_hover(token, window, serial, box)
            except Exception:
                ok = False
            with self.lock:
                if self.dwell_target == token and self.dwell_due == due:
                    self.dwell_state = "opened" if ok else "failed"

        threading.Thread(target=work, name="selkies-hover", daemon=True).start()

    def forward(self, lease, token, mime, payload, owner):
        from aggregate_forward import prepare, deliver
        content = prepare(mime, payload)
        with self.lock:
            current = self.current()
            if (self.forwarding or not current or not lease or current[:2] != lease[:2]
                    or not any(row[4] == token for row in current[5])):
                raise DownloadError("session-expired")
            self.forwarding = True
            self.phase, self.target, self.error, self.error_id = "forwarding", "", "", ""
            transfer = self.transfer = str(time.monotonic_ns())

        def valid():
            live = self.current()
            return bool(live and live[:2] == lease[:2] and self.transfer == transfer)

        failures = []

        def work():
            try:
                ok = deliver(token, content, owner, valid, report=failures.append)
            except Exception as error:
                failures.append(type(error).__name__)
                ok = False  # Never log the selection, filename or conversation.
            with self.lock:
                self.forwarding = False
                if valid():
                    self.phase = "forwarded" if ok else "error"
                    if not ok:
                        reason = failures[-1] if failures else "unknown"
                        print("[dock-download] relay", reason, flush=True)
                        self.error = {
                            "unconfirmed-chat": "未能确认目标会话，已取消投放",
                            "changed-chat": "会话或窗口已变化，已取消投放",
                            "refused-format": "输入框未接受拖放，请停留 2 秒后拖入右侧",
                            "no-receiver": "目标窗口未就绪，请切换到该会话后再拖入",
                            "no-selection": "客户端未读取内容，请拖入右侧输入框",
                            "no-response": "目标窗口未响应拖放，请拖入右侧输入框",
                            "no-confirmation": "客户端已读取内容，请在输入框中确认",
                        }.get(reason, "拖放中断，请重新拖入")
                        self.error_id = transfer

        threading.Thread(target=work, name="selkies-forward", daemon=True).start()

    def submit(self, files, lease):
        # The native X11 selection is still owned by Python. File validation,
        # copying, cache quotas and job lifecycle are delegated to Rust.
        with self.lock:
            current = self.current()
            if not lease or not current or current[:2] != lease[:2]:
                raise DownloadError("session-expired")
            if len(files) != 1:
                raise DownloadError("one-file-at-a-time")
            sid, client = lease[:2]
            identity = self.identity()
            if not identity or identity != sid or not isinstance(sid, tuple) or len(sid) != 2:
                raise DownloadError("session-expired")
            try:
                session_id, epoch = str(sid[0]), int(sid[1])
            except (TypeError, ValueError):
                raise DownloadError("session-expired")
            source = str(files[0][0])
            self.phase, self.error, self.error_id = "preparing", "", ""
        try:
            _, result = self._sidecar_request(
                "/native-download/jobs",
                method="POST",
                payload={
                    "source": source,
                    "session_id": session_id,
                    "session_epoch": epoch,
                    "client": client,
                },
                timeout=3.0,
            )
        except DownloadError as error:
            code, message = error_details(error)
            with self.lock:
                self.phase, self.error = "error", message
                self.error_id = ""
            raise
        if not result.get("id"):
            raise DownloadError("io-error")
        return result["id"]

    def status(self, sid, client):
        identity = self.identity()
        if not identity or identity != sid or not isinstance(sid, tuple) or len(sid) != 2:
            return dict(ok=True, native_ready=self.native_ready, phase="idle", error="", error_id="", jobs=[])
        session_id, epoch = str(sid[0]), int(sid[1])
        try:
            _, payload = self._sidecar_request(
                "/native-download/state?" + urlencode({"sid": session_id, "epoch": epoch, "client": client}),
                timeout=1.5,
            )
        except (DownloadError, ValueError):
            payload = {"ok": False, "jobs": []}
        jobs = payload.get("jobs") if isinstance(payload.get("jobs"), list) else []
        with self.lock:
            own = self.lease and self.lease[:2] == (sid, client) and self.lease[2] >= time.monotonic()
            phase = self.phase if own else "idle"
            error = self.error if own else ""
            error_id = self.error_id if own else ""
            if own and jobs and phase in ("idle", "preparing"):
                preparing = next((job for job in jobs if job.get("state") == "preparing"), None)
                failed = next((job for job in jobs if job.get("state") == "error"), None)
                if preparing:
                    phase = "preparing"
                elif failed:
                    phase = "error"
                    error = failed.get("error") or error
                    error_id = failed.get("id") or error_id
                elif any(job.get("state") in ("ready", "sent") for job in jobs):
                    phase = "idle"
                    error = ""
                    error_id = ""
            dwell = own and self.dwell_target and self.dwell_target == self.target
            return dict(
                hover_state=self.dwell_state if dwell else "",
                hover_ms=max(0, round(1000 * (self.dwell_due - time.monotonic()))) if dwell else None,
                ok=bool(payload.get("ok", False)),
                native_ready=self.native_ready,
                phase=phase,
                target=self.target if own else "",
                transfer=self.transfer if own else "",
                error=error,
                error_id=error_id,
                jobs=jobs,
            )

    def start(self):
        def worker():
            from xdnd_receiver import run
            while True:
                try:
                    run(self)
                except Exception as error:
                    self.native_ready = False
                    print("[dock-download] native receiver unavailable:", type(error).__name__, flush=True)
                    time.sleep(5)

        threading.Thread(target=worker, daemon=True, name="selkies-xdnd-receiver").start()
