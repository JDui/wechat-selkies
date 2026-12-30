"""Coordinate one aggregate layout per remote desktop, shared by all its views."""

import json
import os
import subprocess
import tempfile
import threading
import time

from aggregate_delta import RevisionLog
from aggregate_index import ChatIndex, identity, signature
from aggregate_paging import collect, fingerprint, locate
from aggregate_labels import collection_names, parse_row
from aggregate_windows import OpenedPage, titlebar_height


APPS = ("wechat", "qq")
# Only these navigation entries warrant an additional heading check. A
# matching contact name alone can never confirm navigation.
QQ_PAGES = {"群助手", "群聊助手", "群消息助手", "群通知", "好友通知", "新朋友", "消息盒子", "订阅号"}
LAUNCHERS = {
    "wechat": "/scripts/wechat/wechat-start.sh",
    "qq": "/scripts/qq/qq-launch.sh",
}


def start_app(app):
    # Being absent from the window list does not imply that a client is stopped.
    # In particular, do not restart profiles that are still running in the tray.
    launcher = LAUNCHERS[app]
    pattern = (rf"^((/usr/bin|/opt/QQ|/opt/wechat)/{app}|"
               rf"((/usr)?/bin/)?bash[[:space:]]+/scripts/run-desktop-app\.sh[[:space:]]+{app})([[:space:]]|$)")
    result = subprocess.run(
        ["pgrep", "-f", pattern],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False,
    )
    if result.returncode == 0:
        return None
    if result.returncode != 1 or not os.access("/usr/bin/" + app, os.X_OK):
        raise RuntimeError("client unavailable")
    # Normally the bridge is started by Openbox as the desktop user. Never
    # launch a GUI client as root if a supervisor started this bridge instead.
    command = ["s6-setuidgid", "abc", launcher] if os.geteuid() == 0 else [launcher]
    child = subprocess.Popen(
        command, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    # The launcher stays alive for the client lifetime, even after leaving the mode.
    threading.Thread(target=child.wait, daemon=True).start()
    return child


class AggregateSession:
    def __init__(self, windows=None, marker=None, provider=None, preference_path=None):
        self._windows = windows
        self._marker = marker
        self._preference_path = preference_path
        enabled = self._load_mode()
        self._mark_active(enabled)
        self._lock = threading.Lock()
        self._delivery = threading.Lock()
        self._log = RevisionLog()
        self._signal = threading.Condition()
        self._intent_lock = threading.Lock()
        self._interactive = threading.Lock()
        self._pending_click = None
        self._intents = {}
        self._idle_scans = 0
        self._last_scan_ms = 0
        self._scans = 0
        self._notice = self._consumed = 0
        self._watch_windows = windows is None
        self._watch = None
        self._watch_retry = 0
        self._dirty = set()
        self._layout_pending = False
        self._turn_after = 0
        self._paint_after = 0
        self._paint_deadlines = {}
        self._unchanged = {}
        self._avatar_report = {}
        self._qq_unread_report = (-60, None)
        self._nested_groups = os.getenv("SELKIES_AGGREGATE_NESTED_GROUPS", "false").lower() in {
            "yes", "on", "true", "1"}
        self._foreground_until = 0
        self._window_events = 0
        self._source_reads = 0
        self._article = False
        self._last_layout_key = None
        self._selected = "wechat"
        self._expanded = True
        # Show exactly one original client when the accessibility tree does
        # not contain the desired chat. Save the owner, not just the app name.
        self._native = ""
        self._native_owner = None
        self._chats = ChatIndex()
        self._group = None
        self._provider = provider
        self._destination = None
        self._pager = provider
        self._backfill = os.environ.get("SELKIES_AGGREGATE_BACKFILL", "true").lower() not in {
            "no", "off", "false", "0"}
        self._fast_open = os.environ.get("SELKIES_AGGREGATE_FAST_OPEN", "true").lower() not in {
            "no", "off", "false", "0"}
        self._page_job = None
        self._locating = None
        self._locating_id = ""
        self._last_poll = 0
        self._covered_by_rail = ""
        self._interacted_at = 0
        self._avatars = None
        self._portrait_versions = {}
        self._scanning = False
        self._scan_turn = threading.Condition(self._lock)
        self._scan_worker = self._scan_job = None
        self._scan_ready = None
        self._next_scan = 0
        self._open_epoch = 0
        self._launching = {}
        self._launch_focus = None
        self._state = {
            "protocol": 2, "enabled": enabled, "active": "other", "available": [], "launching": [],
            "persistence_error": False,
            "conversations": [], "active_conversation": "", "sources": {}, "expanded": True, "inset": 0,
            "native": "", "coverage": {}, "revision": time.time_ns() // 1_000_000,
        }

    def _load_mode(self):
        # Shared by all viewers of this desktop. Do not persist conversation
        # details, a selected application, native popups or live window IDs.
        if self._preference_path is None:
            return False
        try:
            with self._preference_path.open("rb") as stream:
                data = json.loads(stream.read(1024))
            return isinstance(data, dict) and data.get("mode") == "aggregate"
        except (OSError, ValueError, RecursionError):
            return False

    def _save_mode(self):
        path = self._preference_path
        if path is None:
            return
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".aggregate-mode-",
                                             mode="w", encoding="utf-8", delete=False) as stream:
                temporary = stream.name
                json.dump({"mode": "aggregate" if self._state["enabled"] else "desktop"}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            self._publish(persistence_error=False)
        except OSError:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            self._publish(persistence_error=True)

    def _init_windows(self):
        if self._windows is None:
            from aggregate_windows import AggregateWindows
            self._windows = AggregateWindows()

    def _mark_active(self, active):
        # The optional Tk split button can cheaply check this without an HTTP
        # poll. Never write to a pre-existing file or remove directory contents.
        if self._marker is None:
            return
        try:
            if active:
                self._marker.mkdir(mode=0o700, exist_ok=True)
            else:
                self._marker.rmdir()
        except OSError:
            pass  # CLI commands still consult the bridge's authoritative state.

    def _publish(self, **values):
        # Publish complete snapshots. A notification pull may be concurrent with
        # a slow focus operation, and must not block or see half a transition.
        if any(self._state.get(key) != value for key, value in values.items()):
            revision = self._state["revision"] + 1
            rows_changed = "conversations" in values and values["conversations"] is not self._state["conversations"]
            if rows_changed:
                # Keep just the current pictures by reference. Track when
                # each became continuously available; no per-viewer history.
                versions = {}
                for item in values["conversations"]:
                    picture = item.get("avatar")
                    if picture:
                        key = item["app"], item["id"]
                        prior = self._portrait_versions.get(key)
                        versions[key] = prior if prior and prior[0] == picture else (picture, revision)
            with self._delivery:
                if rows_changed:
                    self._portrait_versions = versions
                self._state = {**self._state, **values, "revision": revision}
                self._log.record(self._state)
            with self._signal:
                self._signal.notify_all()

    def notify(self, app=None):
        # Notification producers never take the session lock. System events
        # wake delivery without forcing two expensive accessibility reads.
        with self._signal:
            if app is None or app in APPS:
                self._notice += 1
                self._dirty.update(APPS if app is None else (app,))
            self._signal.notify_all()

    def _window_changed(self, app):
        with self._signal:
            if not self._state["enabled"]:
                return
            if app is None:
                if self._layout_pending:
                    return
                self._layout_pending = True
            else:
                if self._native or app in self._dirty:
                    return
                self._dirty.add(app)
            self._window_events += 1
            self._signal.notify_all()

    def _watch_windows_for_changes(self, snapshot):
        if not self._watch_windows:
            return
        now = time.monotonic()
        targets = [(app, xid, self._chats.width(app)) for app, xid in snapshot.get("xids", {}).items() if xid]
        foreground = snapshot.get("active_id")
        if foreground and all(ident != foreground for _, ident, _ in targets):
            targets.append((None, foreground, 0))
        targets = tuple(targets)
        if self._watch:
            if self._watch.failed:
                self._watch_retry = now + 15
                self._next_scan = 0
            elif self._watch.targets == targets and self._watch.expires > now:
                self._watch.extend()
                return
            if {t[:2] for t in targets if t[0]} != {t[:2] for t in self._watch.targets if t[0]}:
                # A login/restart can replace an application window during a long idle.
                self._next_scan = 0
            self._watch.close()
            self._watch = None
        if now >= self._watch_retry:
            try:
                from aggregate_signals import DesktopSignals
                self._watch = DesktopSignals(targets, self._window_changed)
            except Exception:
                self._watch_retry = now + 15

    def wait_for_properties(self, fallback):
        # The notification bridge independently checks title and urgency.
        # A caret or conversation repaint alone need not inspect all windows.
        watch = self._watch
        if not watch or not watch.ready or self._idle_scans < 5:
            time.sleep(fallback)
            return
        if watch.properties.wait(max(12, fallback)):
            # Merge EWMH bursts, allowing the window reader's 300 ms TTL to expire.
            time.sleep(.31)
            watch.properties.clear()

    def _parent_paused(self, app):
        group = self._group
        return group is not None and group.app == app and group.surface.left

    def _quiet_period(self):
        # A replaced native column cannot make progress on the parent model.
        # Leave its pending work intact and resume it immediately on return.
        if (self._idle_scans < 3 or self._launching or self._page_job or self._locating
                or any((src.page.get("pending") or src.interrupted_at) and not self._parent_paused(app)
                       for app, src in self._chats.sources.items())):
            return .55
        if self._idle_scans < 5 or time.time() - self._interacted_at < 2:
            return 1.15
        if not self._watch or not self._watch.ready or not all(
                self._chats.width(app) for app in self._chats.sources):
            return 1.45
        if self._idle_scans < 7:
            return 3
        return 8 if time.monotonic() < self._foreground_until else 12

    def poll(self, revision, has_events, *, covered="", background=False, timeout=12):
        """A single outstanding browser pull drives maintenance for all tabs.

        No background scan loop. The next due tab claims a short turn and
        releases the condition before X11, D-Bus, or the session lock.
        """
        end = time.monotonic() + timeout
        if not background:
            self._foreground_until = max(self._foreground_until, end + 1)
        while True:
            with self._signal:
                now = time.monotonic()
                if not self._state["enabled"] or revision != str(self._state["revision"]) or now >= end:
                    return self._state
                queued = has_events()
                urgent = self._notice != self._consumed
                due = self._next_scan
                if self._dirty:
                    due = min(due, max(self._paint_after, min(
                        self._paint_deadlines.get(app, 0) for app in self._dirty)))
                if self._layout_pending or urgent:
                    due = now
                if self._scanning and not self._layout_pending:
                    # Scan completion signals the condition even on a no-op.
                    due = end
                due = max(due, self._turn_after)
                if due > now:
                    if queued:
                        return self._state
                    self._signal.wait(min(due, end) - now)
                    continue
                self._turn_after = now + .15
            self.status(refresh=True, covered=covered if not background else "")
            if queued:
                return self._state

    def wait_for_change(self, revision, has_events):
        if not self._state["enabled"] or revision != str(self._state["revision"]):
            return
        with self._signal:
            initial = self._notice
            self._signal.wait_for(
                lambda: revision != str(self._state["revision"]) or has_events() or self._notice != initial,
                timeout=1.4 if self._idle_scans >= 5 else .55)

    def metrics(self):
        watch = self._watch
        return {"scans": self._scans, "lastScanMs": self._last_scan_ms, "idle": self._idle_scans >= 5,
                "sourceReads": self._source_reads, "windowEvents": self._window_events,
                "watching": bool(watch and watch.ready)}

    def for_viewer(self, snapshot, known, delta=False):
        """Negotiate a row delta or the original avatar-aware snapshot."""
        if not known or len(known) > 16 or not known.isascii() or not known.isdecimal():
            return snapshot
        base = int(known)
        if delta:
            with self._delivery:
                patch = self._log.patch(snapshot, base, self._portrait_versions)
            if patch is not None:
                return patch
        versions = self._portrait_versions
        if not versions or snapshot is not self._state or not 0 < base < snapshot["revision"]:
            return snapshot
        entries = []
        for item in snapshot["conversations"]:
            if item.get("avatar"):
                prior = versions.get((item["app"], item["id"]))
                if prior and prior[1] <= base and prior[0] == item["avatar"]:
                    item = {**item, "avatar": True}
            entries.append(item)
        return {**snapshot, "conversations": entries}

    def _observe(self, snapshot):
        available = [app for app in APPS if app in snapshot["available"]]
        self._chats.reconcile(snapshot)
        active = snapshot["active"] if snapshot["active"] in available else "other"
        if active != "other":
            self._selected = active
        now = time.monotonic()
        for app, (child, deadline) in list(self._launching.items()):
            if app in available or child.returncode is not None or now >= deadline:
                del self._launching[app]
        inset = self._inset(snapshot)
        limit = snapshot.get("inset_limit", snapshot["width"]) + self._chats.width(active)
        overlay = snapshot.get("overlay")
        if overlay and overlay[0] < snapshot.get("origin", 0) + inset:
            # File choosers, media viewers and calls must not be hidden
            # behind the local chat list. Keep a drawer handle available.
            limit = 0
        group = self._group
        if group and (group.app not in available or identity(snapshot, group.app) != group.identity):
            self._group = group = None
            self._destination = None
            self._next_scan = 0
        view = self._chats.view(active)
        if group:
            view["active_conversation"] = group.source.selected if active == group.app else ""
        self._publish(enabled=True, active=active, native=self._native, available=available, launching=list(self._launching),
                      expanded=self._expanded, inset=min(inset, limit) / snapshot["width"],
                      group=group.view if group else None, **view)

    def _inset(self, snapshot):
        width = snapshot["width"]
        if self._native or width < 560:
            return 0
        return 300 if self._expanded and width >= 860 else 68

    def _apply(self, snapshot, app, **options):
        if "covered" in snapshot:
            options.setdefault("keep_mapped", self._backfill)
        return self._windows.apply(app, **options)

    def _layout_key(self, snapshot, target, covered):
        return (target, covered, self._native, self._expanded, snapshot["width"], snapshot["height"],
                tuple(snapshot["available"]), snapshot.get("signature"))

    def _arrange(self, snapshot, app=None, *, passive=False):
        self._chats.reconcile(snapshot)
        available = snapshot["available"]
        if self._native and (self._native not in available
                             or self._native_owner != identity(snapshot, self._native)
                             or snapshot["active"] in APPS and snapshot["active"] != self._native):
            self._native, self._native_owner = "", None
            self._next_scan = 0
            self._last_layout_key = None
        target = next((a for a in (app, snapshot["active"], self._selected, *available)
                       if a in available), None)
        covered = 0 if self._native else self._chats.width(target)
        key = self._layout_key(snapshot, target, covered)
        frame = snapshot.get("frames", {}).get(target)
        # A client can reposition itself after an asynchronous WM resize.
        # Check the actual edge even when no app or display ID changed.
        drift = (frame and covered and target not in snapshot.get("fixed", ()) and snapshot["active"] == target and
                 (frame[0] + covered > snapshot.get("origin", 0) + self._inset(snapshot) + 2
                  or ("top" in snapshot and frame[1] > snapshot["top"] - titlebar_height(target, covered) + 2)))
        if target and (not passive or key != self._last_layout_key or drift):
            snapshot = self._apply(snapshot, target, focus=not passive, left_inset=self._inset(snapshot),
                                   native_width=covered)
        self._last_layout_key = self._layout_key(snapshot, target, covered)
        self._observe(snapshot)
        if app and snapshot["active"] != app:
            return "focus_failed"
        return ""

    def _safe_to_page(self, snapshot, app, source):
        if (self._native or not self._state["enabled"] or self._locating or self._group and self._group.app == app
                or time.monotonic() - self._last_poll > 3.5
                or snapshot.get("blocking") or snapshot.get("overlay")
                or identity(snapshot, app) != source.identity
                or app in snapshot.get("fixed", ()) or app in snapshot.get("hidden", ())
                or snapshot["active"] not in APPS):
            return False
        if app != snapshot["active"]:
            return app in snapshot.get("covered", ())
        frame = snapshot.get("frames", {}).get(app)
        inset = min(self._inset(snapshot), round(self._state["inset"] * snapshot["width"]))
        return bool(frame and inset and source.width and self._covered_by_rail == app
                    and time.time() - self._interacted_at >= 3
                    and frame[0] + source.width <= snapshot.get("origin", 0) + inset)

    def _schedule_pages(self, snapshot):
        if not self._backfill or self._page_job or self._scanning or self._locating:
            return
        for app in sorted(self._chats.sources, key=lambda name: name == snapshot["active"]):
            source = self._chats.sources[app]
            page = source.page
            if (not page.get("handle") or not 2 <= len(page.get("rows", ())) <= 48
                    or len(source.rows) != len(page["rows"]) or time.monotonic() < source.retry
                    or any(page.get(flag) for flag in ("pending", "unstable", "capped"))
                    or not (page.get("viewport_only") or source.coverage["reason"] in
                            {"missing", "recycled", "position_gap", "viewport"})
                    or not self._safe_to_page(snapshot, app, source)):
                continue
            if self._pager is None:
                # The other client must still be scanned while this one is moving.
                from aggregate_accessibility import AccessibleChats
                self._pager = AccessibleChats()
            source.last_fill = "running"
            self._page_job = (app, threading.Event())
            self._publish(**self._chats.view(self._state["active"]))
            threading.Thread(target=self._fill, args=(self._page_job, self._open_epoch, self._chats,
                             snapshot["active"], source, page), name="aggregate-pages", daemon=True).start()
            return

    def _fill(self, job, epoch, index, active, source, initial):
        app, done = job

        def current():
            return (self._open_epoch == epoch and self._chats is index and index.sources.get(app) is source
                    and source.page is initial and self._page_job is job)

        def allowed():
            if not current():
                return False
            live = self._windows.inspect()
            return live["active"] == active and self._safe_to_page(live, app, source) and current()

        def progress(count):
            # Keep the sidebar stable. Only the small source tooltip changes.
            if current() and count >= source.coverage.get("found", 0) + 40:
                with self._lock:
                    if current():
                        source.coverage["found"] = count
                        self._publish(**index.view(active))

        # The normal scanner can be reading the other client concurrently.
        # Use a separate X11 connection and keep supplementary images private
        # until the original viewport has been recovered and verified.
        portraits = {}
        page_cache = None
        avatar_seconds, avatar_bytes = 1.0, 384 * 1024

        def capture_page(page):
            nonlocal page_cache, avatar_seconds, avatar_bytes
            pid, xid = source.identity
            rect = page.get("avatar_viewport") or page.get("list_rect")
            verify = getattr(self._pager, "verify_avatars", None)
            if (not xid or not rect or not callable(verify) or avatar_seconds <= 0
                    or avatar_bytes <= 0 or len(portraits) >= 96 or not allowed()):
                return
            if page_cache is None:
                from aggregate_avatars import AvatarCache
                page_cache = AvatarCache()

            def check_rows(rows):
                return verify(app, pid, rows) if allowed() else set()

            began = time.monotonic()
            try:
                images = page_cache.augment(app, pid, xid, page["rows"], rect,
                                            verify=check_rows, foreground=app == active)
                # The virtual page is about to unmount. Give a newly
                # allocated client surface one paint turn within the same budget.
                if (page_cache.retry_missing is True
                        and time.monotonic() - began + .1 < avatar_seconds and allowed()):
                    time.sleep(.06)
                    if allowed():
                        page_cache.invalidate()
                        images.update(page_cache.augment(app, pid, xid, page["rows"], rect,
                                                         verify=check_rows, foreground=app == active))
            finally:
                avatar_seconds -= time.monotonic() - began
            for row in page["rows"]:
                picture = images.get(row.get("key"))
                if not picture or len(picture) > avatar_bytes or len(portraits) >= 96:
                    continue
                key = fingerprint(app, row), row.get("position")
                if key not in portraits:
                    portraits[key] = picture
                    avatar_bytes -= len(picture)

        status, result = "paused", {}
        try:
            result = collect(self._pager, app, source.identity[0], initial, allowed, progress,
                             on_page=capture_page)
            if result["status"] != "interrupted" and allowed():
                status = result["status"]
        except Exception:
            status = "partial"
        finally:
            if page_cache is not None:
                page_cache.clear()
            with self._lock:
                if self._chats is index and index.sources.get(app) is source:
                    if not current():
                        status = "paused"
                    elif status in ("supplemented", "partial") and result.get("restored"):
                        if not source.remember(app, result["rows"], portraits=portraits):
                            status = "partial"
                    source.last_fill = status
                    source.coverage.pop("found", None)
                    delay = {"paused": 3, "partial": 35, "unsupported": 180, "supplemented": 150}
                    source.retry = time.monotonic() + delay.get(status, 35)
                    self._publish(**index.view(self._state["active"]))
                if self._page_job is job:
                    self._page_job = None
                done.set()

    def _request_scan(self, snapshot, force=False):
        # Driven by existing notification pulls. No clients or no aggregate
        # session means no continued collection in the background.
        now = time.monotonic()
        with self._signal:
            urgent = self._notice != self._consumed
            if force or urgent:
                self._idle_scans = 0
            if force:
                self._next_scan = 0  # Keep an explicit refresh pending during an older read.
            full = now >= self._next_scan
            if self._scanning or (not full and not urgent and (not self._dirty or now < self._paint_after)):
                return
            if self._native:
                # Only the return tab is visible. Preserve the parent index
                # while the native client owns its list, including subpages.
                self._dirty.clear()
                self._consumed = self._notice
                self._next_scan = now + 8
                return
            if full or urgent:
                dirty, self._dirty = self._dirty, set()
            else:
                dirty = {app for app in self._dirty if now >= self._paint_deadlines.get(app, 0)}
                if not dirty:
                    return
                self._dirty.difference_update(dirty)
            self._consumed = self._notice
        # Reading one signalled app must not push back the other app's
        # safety scan. Identical paint bursts are limited independently.
        safety = None if full else self._next_scan
        self._paint_after = now + .49
        jobs = []
        group = self._group
        if (group and not self._native and (group.pending or (urgent and group.app in dirty)
                or group.surface.left and group.app in dirty) and identity(snapshot, group.app) == group.identity):
            # Use the same worker and wakeup as notifications. A static group
            # never schedules its own timer or enumerates on safety polls.
            jobs.append((group.app, group.source))
        for app, source in self._chats.sources.items():
            if not full and app not in dirty:
                continue
            if self._parent_paused(app):
                # The native column now contains children. Keep the parent
                # index and its activation map intact until a verified return.
                continue
            if (self._page_job and app == self._page_job[0]) or self._locating == app:
                continue  # Don't publish intermediate pages as the user's list.
            # QQ can keep a non-resizable main window after signing in. A
            # passive read is safe only via the verified conversation list.
            # A login frame has no such list and remains native-only.
            if (app != "qq" and app in snapshot.get("fixed", ())) or not source.identity[0]:
                status = "no_list" if app in snapshot.get("fixed", ()) else "unavailable"
                source.replace(app, {"status": status}, None, {})
            else:
                jobs.append((app, source))
        if not jobs:
            # Empty desktops and clients in a page/locate operation still
            # need a deadline. Never let an expired timestamp spin the poll.
            if full:
                if self._group:
                    self._idle_scans = min(12, self._idle_scans + 1)
                    self._next_scan = now + self._quiet_period()
                else:
                    self._next_scan = now + (.55 if self._launching or self._chats.sources else 1.45)
            self._observe(snapshot)
            return
        jobs.sort(key=lambda job: job[0] != snapshot["active"])
        self._scanning = True
        self._next_scan = time.monotonic() + 0.49
        complete = threading.Event()
        self._scan_ready = complete
        # One slot under the session lock. A wake cannot queue scans behind
        # a slow provider. Reuse its thread during the current viewing session.
        self._scan_job = (self._chats, jobs, complete, safety)
        if self._scan_worker is None:
            self._scan_worker = threading.Thread(target=self._run_scans, name="aggregate-chats", daemon=True)
            self._scan_worker.start()
        else:
            self._scan_turn.notify()
        return complete

    def _run_scans(self):
        while True:
            with self._scan_turn:
                self._scan_turn.wait_for(lambda: self._scan_job or not self._state["enabled"], timeout=20)
                if self._scan_job is None:
                    if self._avatars:
                        self._avatars.release_display()
                    self._scan_worker = None
                    return
                job, self._scan_job = self._scan_job, None
            self._scan(*job)
            del job  # Never retain a previous session's index while parked.

    def _scan_group(self, group, epoch):
        data = None
        try:
            self._source_reads += 1
            data = group.read()
        except Exception:
            pass
        with self._lock:
            if group is not self._group or epoch != self._open_epoch or self._native:
                return
            if data or group.pending:
                live = self._windows.inspect()
                if identity(live, group.app) == group.identity:
                    group.pending = False
                    if data:
                        group.update(data, self._chats.width(group.app))
                    else:
                        group.partial = True
                        group.publish()
                    self._observe(live)

    def _scan(self, index, jobs, complete, safety=None):
        # Do not hold the window/session lock during IPC. Leaving the mode
        # immediately invalidates every outstanding read, including avatar data.
        started = time.monotonic()
        avatars = self._avatars
        baseline = self._state["revision"]
        try:
            for app, source in jobs:
                group = self._group
                if group and source is group.source:
                    self._scan_group(group, self._open_epoch)
                    continue
                with self._lock:
                    if index is not self._chats or index.sources.get(app) is not source:
                        return
                    if self._native or self._locating == app or self._parent_paused(app):
                        continue
                    epoch = self._open_epoch
                    pid, xid = source.identity
                    if self._provider is None:
                        from aggregate_accessibility import AccessibleChats
                        self._provider = AccessibleChats()
                    if xid and self._avatars is None:
                        from aggregate_avatars import AvatarCache
                        self._avatars = AvatarCache()
                    avatars = self._avatars
                try:
                    self._source_reads += 1
                    read = self._provider.scan(app, pid)
                except Exception:
                    read = {"status": "unavailable"}
                pictures = {}
                retry_missing = False
                if (avatars and index is self._chats and epoch == self._open_epoch
                        and read.get("list_rect") and read.get("rows")):
                    try:
                        verifier = getattr(self._provider, "verify_avatars", None)
                        def verify(rows):
                            if index is not self._chats or epoch != self._open_epoch:
                                return set()
                            return verifier(app, pid, rows)
                        pictures = avatars.augment(
                            app, pid, xid, read["rows"], read.get("avatar_viewport") or read["list_rect"],
                            verify=verify if callable(verifier) else None, foreground=app == self._state["active"])
                        retry_missing = getattr(avatars, "retry_missing", False) is True
                    except Exception:
                        pass  # A missing thumbnail must not block navigation.
                with self._lock:
                    if index is not self._chats or epoch != self._open_epoch:
                        return
                    snapshot = self._windows.inspect()
                    if (index.sources.get(app) is not source or identity(snapshot, app) != source.identity
                            or (app != "qq" and app in snapshot.get("fixed", ()))):
                        continue
                    frame = snapshot.get("frames", {}).get(app)
                    version = source.version
                    source.replace(app, read, frame, pictures)
                    # Report counts only, once per change and at most every 30 s.
                    visible = [source.rows[r["key"]] for r in read.get("rows") or ()
                               if r.get("showing") is not False and r.get("key") in source.rows]
                    counts = (len(visible), sum(not r.get("avatar") for r in visible))
                    if app == "qq" and visible:
                        at, previous = self._qq_unread_report
                        if time.monotonic() - at >= 30:
                            stats = (len(visible), sum(bool(r["unread"]) for r in visible),
                                     sum(bool(r.get("unread_dot")) for r in visible),
                                     sum(bool(r["unread"] and r["muted"]) for r in visible))
                            if stats != previous:
                                print("[aggregate-unread] qq visible %d unread %d dots %d muted %d" % stats, flush=True)
                                self._qq_unread_report = time.monotonic(), stats
                    at, last = self._avatar_report.get(app, (-60, None))
                    if (counts[0] and counts != last and time.monotonic() - at >= 30
                            and (counts[1] or last and last[1])):
                        self._avatar_report[app] = time.monotonic(), counts
                        print("[aggregate-avatar]", app, "visible", counts[0], "missing", counts[1],
                              "retry", int(retry_missing), flush=True)
                    # Electron may repaint an unchanged list on every caret
                    # blink. Back off only that client's paint hints. Real
                    # notifications, user actions and safety scans bypass it.
                    stable = (source.version == version and source.width and source.rows
                              and read.get("rows") and not source.page.get("pending"))
                    repeats = min(6, self._unchanged.get(app, 0) + 1) if stable else 0
                    self._unchanged[app] = repeats
                    delay = (0, 0, .7, 1.1, 1.6, 2.2, 3.0)[repeats]
                    with self._signal:
                        if retry_missing:
                            # Retry just this client through the shared paint queue. A
                            # missed batch must not wait for a 12 s safety scan.
                            self._dirty.add(app)
                            delay = .55
                        self._paint_deadlines[app] = time.monotonic() + delay
                    self._arrange(snapshot, passive=True)
        except Exception:
            # D-Bus or X11 can disappear on restart. Never log row content.
            with self._lock:
                if index is self._chats:
                    for app, source in index.sources.items():
                        source.replace(app, {"status": "unavailable"}, None, {})
                    self._publish(**index.view("other"))
        finally:
            with self._lock:
                self._scanning = False
                if index is not self._chats and avatars and avatars is not self._avatars:
                    avatars.clear()
                if index is self._chats and self._next_scan:
                    # Slow providers should spend more time idle than busy.
                    # One scan is shared across browser tabs.
                    elapsed = time.monotonic() - started
                    self._last_scan_ms = round(elapsed * 1000, 1)
                    self._scans += 1
                    self._idle_scans = (min(12, self._idle_scans + 1)
                                        if baseline == self._state["revision"] else 0)
                    # Unnotified/muted messages still get a bounded safety
                    # scan. Notification and explicit open bypass this delay.
                    self._next_scan = max(self._next_scan, started + self._quiet_period(),
                                          time.monotonic() + min(1.8, elapsed * 1.5))
                    if safety is not None:
                        self._next_scan = min(self._next_scan, safety)
            complete.set()
            with self._signal:
                self._signal.notify_all()

    def _launch_target(self, snapshot, interacted_at):
        # A launch click is a single delayed focus request. Do not take focus
        # back if the user opened a dialog or kept working in the meantime.
        if not self._launch_focus:
            return None
        app, previous, requested = self._launch_focus
        if (app not in self._launching or time.monotonic() >= self._launching[app][1]
                or snapshot.get("active_id", snapshot["active"]) != previous
                or interacted_at > requested + 0.5):
            self._launch_focus = None
        elif app in snapshot["available"]:
            self._launch_focus = None
            return app
        return None

    def interaction(self, received_at):
        previous = self._interacted_at
        self._interacted_at = max(previous, received_at)
        if received_at - previous > 2 and self._state["enabled"]:
            self.notify()

    def status(self, *, refresh=False, interacted_at=0, covered=""):
        complete = None
        if refresh:
            self.interaction(interacted_at)
            self._last_poll = time.monotonic()
            self._covered_by_rail = covered if covered in APPS else ""
        if refresh and self._state["enabled"] and self._lock.acquire(blocking=False):
            try:
                if self._state["enabled"]:
                    # A busy command may have refused this non-blocking turn.
                    # Clear a layout hint only after claiming the session lock.
                    with self._signal:
                        self._layout_pending = False
                    self._init_windows()
                    snapshot = self._windows.inspect()
                    article = bool(snapshot.get("article"))
                    if self._article != article:
                        self._next_scan = self._idle_scans = 0
                        self._article = article
                    target = self._launch_target(snapshot, self._interacted_at)
                    self._arrange(snapshot, target, passive=target is None)
                    self._watch_windows_for_changes(snapshot)
                    self._schedule_pages(snapshot)
                    complete = self._request_scan(snapshot)
            except Exception:
                # X11 may be restarting. Keep the exit control available and
                # let the next notification poll retry without losing events.
                self._last_layout_key = None
                self._turn_after = time.monotonic() + 1
            finally:
                self._lock.release()
        if complete:
            # Include fast scans in the current pull rather than making the
            # viewer wait an entire extra cycle. Never wait on a stalled app.
            complete.wait(0.13)
        return self._state

    def desktop_focus(self, callback):
        """Serialize legacy focus commands with entry and restoration."""
        with self._lock:
            if not self._state["enabled"]:
                return callback()
            return None

    def active_app(self):
        """On input, acknowledge alerts only for a confirmed main window."""
        if not self._state["enabled"]:
            return None
        with self._lock:
            if not self._state["enabled"]:
                return None
            try:
                return self._windows.inspect()["active"]
            except Exception:
                return "other"

    def _leave(self):
        self._destination = None
        self._idle_scans = 0
        self._open_epoch += 1
        self._covered_by_rail = ""
        self._last_poll = 0
        try:
            if self._windows is not None:
                self._windows.restore()
        except Exception:
            return "restore_failed"
        if self._watch:
            self._watch.close()
            self._watch = None
        with self._signal:
            self._dirty.clear()
            self._paint_deadlines.clear()
            self._unchanged.clear()
            self._consumed = self._notice
            self._layout_pending = False
            self._turn_after = self._paint_after = self._foreground_until = 0
        self._last_layout_key = None
        self._native, self._native_owner = "", None
        self._destination = None
        self._chats = ChatIndex()
        self._group = None
        if self._avatars and not self._scanning:
            self._avatars.clear()
        self._avatars = None
        self._scan_ready = None
        self._next_scan = 0
        self._launch_focus = None
        self._publish(enabled=False, active="other", available=[], launching=[], conversations=[], sources={},
                      active_conversation="", native="", coverage={}, inset=0, group=None)
        self._scan_turn.notify()
        self._mark_active(False)
        return ""

    def _navigation_valid(self, app, source, initial, live=None):
        pid, xid = source.identity
        foreground = initial.get("active_id")
        if live is None:
            # Snapshot-only backends may not implement the X11 fast path.
            if xid and foreground and callable(getattr(type(self._windows), "navigation_valid", None)):
                return self._windows.navigation_valid(app, pid, xid, foreground) is True
            live = self._windows.inspect()
        return (identity(live, app) == source.identity and live["active"] == initial["active"]
                and (not foreground or live.get("active_id") == foreground)
                and app not in live.get("hidden", ()) and app not in live.get("fixed", ())
                and not live.get("blocking") and not live.get("overlay"))

    def _locate(self, snapshot, token, app, source, item, intent):
        # Explicit navigation. Never pass a historical slot to activate().
        if self._locating:
            return "interrupted"
        if app in snapshot.get("hidden", ()) or snapshot.get("article"):
            keep = {"keep_mapped": True} if getattr(intent, "drop", False) and "covered" in snapshot else {}
            snapshot = self._apply(snapshot, app, focus=True, left_inset=self._inset(snapshot),
                                   native_width=source.width, **keep)
            if snapshot["active"] != app or identity(snapshot, app) != source.identity:
                return "focus_failed"
            self._observe(snapshot)
        epoch, index = self._open_epoch, self._chats
        pid = source.identity[0]
        target = signature(item)
        order = tuple(source.catalog)
        prior = self._page_job
        handle = source.page.get("handle")
        # A bounded collection may cover only a slice. Its offsets are not
        # necessarily absolute row numbers when a larger set was declared.
        quick = (self._fast_open and order and (source.coverage.get("total") or 0) <= len(order)
                 and callable(getattr(self._pager, "seek", None)))
        mounted = source.page.copy() if quick and not prior else None
        self._locating = app
        self._locating_id = token

        def current():
            return (not intent.is_set() and self._open_epoch == epoch and self._chats is index and not self._native
                    and index.sources.get(app) is source and self._state["enabled"])

        def allowed():
            return current() and self._navigation_valid(app, source, snapshot) and current()

        def read():
            if prior:
                until = time.monotonic() + 1.6
                while not prior[1].wait(.04):
                    if not current() or time.monotonic() >= until:
                        return None
            if not allowed():
                return None
            # _seek reads a fresh page and compares it against this snapshot
            # before dispatch. Don't read the entire origin twice.
            initial = mounted or self._pager.page(app, pid)
            if not handle or initial.get("handle") != handle or not initial.get("rows"):
                return None
            if order:
                if target not in order:
                    return None
                i = order.index(target)
                head = fingerprint(app, initial["rows"][0])
                if head not in order:
                    return None
                initial["direction"] = -1 if i < order.index(head) else 1
                initial["neighbors"] = (order[i-1] if i else None,
                                        order[i+1] if i+1 < len(order) else None)
            return locate(self._pager, app, pid, initial, target, allowed, catalog=order if quick else ())

        # Leave the session responsive during a multi-page search.
        self._lock.release()
        try:
            page = read()
        except Exception:
            page = None
        finally:
            self._lock.acquire()
            self._locating = None
            self._locating_id = ""
            self._next_scan = 0
        if not current():
            return "interrupted"
        fresh = self._windows.inspect()
        if not current() or not self._navigation_valid(app, source, snapshot, fresh):
            return "interrupted"
        if not page or page.get("handle") != handle:
            return "locate_failed"
        matching = [row for row in page["rows"] if fingerprint(app, row) == target]
        if len(matching) != 1:
            return "locate_failed"
        source.replace(app, page, fresh.get("frames", {}).get(app), {})
        live = source.rows.get(matching[0]["key"])
        if not live or signature(live) != target or (order and live["id"] != token):
            return "locate_failed"
        self._observe(fresh)
        return self._open(fresh, live["id"], self._pager, intent=intent)

    def _prepare_group(self, snapshot, group, intent, *, refresh=False):
        """Reopen a destroyed group only after a verified child replaced it."""
        app = group.app
        prior = group.lookup(group.source.selected)
        if not refresh and (not prior or group.surface.xid):
            return True
        tree = group.tree(.38)
        if not tree:
            return False
        current = group.locate(tree)
        if current == group.surface and not refresh:
            return True
        remounted = current != group.surface
        if not current:
            parent = self._chats.lookup(group.parent)
            if (not prior or not parent or group.surface.xid or snapshot["active"] != app
                    or not self._navigation_valid(app, group.source, snapshot, snapshot)
                    or not group.chat_visible(tree, prior[2])):
                return False
            _, source, key, item = parent
            if (source.identity != group.identity or item["title"] != group.title or item.get("supplemental")
                    or sum(r["title"] == group.title for r in source.rows.values()) != 1):
                return False
            self._open_epoch += 1
            self._destination = None

            def guard(row):
                data = parse_row(app, row)
                return (data and row.get("key") == key and data["title"] == group.title
                        and not intent.is_set() and self._group is group
                        and self._navigation_valid(app, source, snapshot))

            guard.collection, guard.reopen = group.names, True
            guard.cancelled = intent.is_set
            page = self._provider.activate(app, group.identity[0], key, guard)
            if (not isinstance(page, OpenedPage) or not page.surface or intent.is_set()
                    or page.surface.owner != group.surface.owner or page.surface.main != group.surface.main):
                return False
        data = group.read()
        live = self._windows.inspect()
        if not data or intent.is_set() or identity(live, app) != group.identity:
            return False
        group.update(data, self._chats.width(app), remounted=remounted)
        self._observe(live)
        return True

    def _group_command(self, snapshot, payload, intent):
        group = self._group
        if not group or payload.get("id") != group.id:
            return "conversation_gone"
        self._open_epoch += 1
        self._destination = None
        app = group.app

        def valid():
            live = self._windows.inspect()
            return (self._group is group and live["active"] == app and not live.get("blocking")
                    and not live.get("overlay") and identity(live, app) == group.identity)

        if payload["action"] == "group_back":
            width = self._chats.width(app)
            moved = group.surface.left and width > self._inset(snapshot) and valid()
            try:
                if moved:
                    self._apply(snapshot, app, focus=True, left_inset=width, native_width=width)
                restored = group.back(valid)
            except Exception:
                restored = False
            if restored:
                self._group = None
                self._next_scan = self._idle_scans = 0
            if moved:
                self._last_layout_key = None
                self._arrange(self._windows.inspect(), passive=True)
            else:
                self._observe(self._windows.inspect())
            return "" if restored else "group_back_failed"
        try:
            if self._prepare_group(snapshot, group, intent, refresh=True):
                return ""
        except Exception:
            pass
        return "group_unavailable"

    def _open(self, snapshot, token, provider=None, *, intent):
        group = self._group
        found = group.lookup(token) if group else self._chats.lookup(token)
        if not found:
            return "conversation_gone"
        app, source, key, item = found
        pid, _ = source.identity
        auxiliary = group and group.surface.xid
        hovering = getattr(intent, "hover", False)
        if getattr(intent, "drop", False) and hasattr(intent, "trace"):
            intent.trace("open", app=app, mounted=int(not item.get("supplemental")))
        if getattr(intent, "drop", False) and (
                auxiliary or app in snapshot.get("fixed", ()) or item.get("collection")
                or collection_names(app, item["title"]) or app == "qq" and item["title"] in QQ_PAGES
                or sum(chat["title"] == item["title"] for chat in source.entries()) != 1):
            return "ambiguous"
        if snapshot.get("blocking") or (snapshot.get("overlay") and not snapshot.get("article") and not auxiliary):
            return "focus_failed"
        fixed = app in snapshot.get("fixed", ())
        if not pid or not self._provider:
            return "not_ready"
        if fixed:
            # A real QQ session list in a fixed frame can still be clicked.
            # Never seek, resize a sign-in window, or use an old slot here.
            if (app != "qq" or not source.width or item.get("supplemental")
                    or not source.page.get("handle") or not source.rows.get(key)):
                return "not_ready"
        if self._locating == app:
            return "interrupted"
        if not group and not provider and (item.get("supplemental") or self._page_job and self._page_job[0] == app):
            return self._locate(snapshot, token, app, source, item, intent)
        # Same-app homonyms cannot be disambiguated by text alone when
        # accessibility nodes are recycled by a virtualized list.
        duplicate = sum(c["title"] == item["title"] for c in source.rows.values()) > 1
        # A viewport may silently reuse a path for a different homonym
        # between a browser click and the next poll.
        uncertain = fixed or provider is not None or source.recycled or source.coverage["kind"] != "reported"
        _, position = source.ordinals.get(key, (None, None))
        if duplicate and any(other["title"] == item["title"] and other["id"] != token
                             and (other["preview"], other["time"]) == (item["preview"], item["time"])
                             for other in source.rows.values()):
            return "ambiguous"
        self._open_epoch += 1
        epoch = self._open_epoch
        self._next_scan = self._idle_scans = 0
        previous = snapshot["active"]
        # In avatar-only mode the centre of a native chat row may be outside
        # the desktop. Temporarily put that pane on-screen for hit testing.
        navigation_width = self._inset(snapshot) if hovering else max(self._inset(snapshot), source.width)
        if intent.is_set():
            return "interrupted"

        def matches(now):
            if auxiliary:
                return (now.get("active_id") == auxiliary and identity(now, app) == source.identity
                        and not now.get("blocking") and self._windows.qq_page_window(source.identity, group.title) == auxiliary)
            return (now["active"] == app and identity(now, app) == source.identity
                    and app not in now.get("hidden", ()) and (app in now.get("fixed", ())) == fixed
                    and not now.get("overlay") and not now.get("blocking"))

        def aligned(now):
            frame = now.get("frames", {}).get(app)
            edge = now.get("origin", 0) + navigation_width - source.width
            trim = titlebar_height(app, source.width) if "top" in now and not fixed else 0
            return (frame and matches(now)
                    and frame[0] == edge and frame[2] == now["width"] - navigation_width + source.width
                    and frame[1] == now.get("top", 0) - trim and frame[3] == now["height"] + trim)

        # Iconifying the source can cancel a drag owned by that client.
        keep_source = {"keep_mapped": True} if getattr(intent, "drop", False) and "covered" in snapshot else {}
        live = snapshot if auxiliary or aligned(snapshot) else self._apply(
            snapshot, app, focus=True, left_inset=navigation_width, native_width=source.width, **keep_source)

        bound_key = key

        def guard(row, *, confirmed=False):
            data = parse_row(app, row)
            if not data or row.get("key") != bound_key or data["title"] != item["title"]:
                return False
            if position and row.get("position") and row["position"] != position:
                return False
            if ((duplicate or (uncertain and not confirmed))
                    and (item["preview"], item["time"]) != (data["preview"][:320], data["time"])):
                return False
            return valid_target()

        def valid_target():
            current = self._group is group if group else self._chats.sources.get(app) is source
            return (not intent.is_set() and epoch == self._open_epoch and current
                    and (matches(self._windows.inspect()) if fixed or auxiliary else self._navigation_valid(app, source, live))
                    and epoch == self._open_epoch and not intent.is_set())

        guard.cancelled = intent.is_set
        if not hovering and not group:
            def dispatched():
                self._pending_click = source.identity, time.monotonic()
            guard.dispatched = dispatched
        guard.position = position
        guard.focus_input = getattr(intent, "focus_input", False)
        guard.hover = hovering
        if getattr(intent, "drop", False):
            guard.xid = source.identity[1]
            guard.trace = getattr(intent, "trace", lambda *args, **kwargs: None)
            guard.native_hover = getattr(intent, "native_hover", None)
        elif app == "wechat":
            # Keep a single failure breadcrumb, not chat names or successful
            # click traffic. A pre-dispatch refusal differs from a late pane.
            started = time.monotonic()
            stages = []
            def record(stage, **_):
                stages.append(stage)
            guard.trace = record
        guard.previous_page = source.opened_page
        if group:
            guard.scope = group
            guard.pane_valid = valid_target
            guard.confirm = lambda row: guard(row, confirmed=True)
        elif not duplicate:
            guard.collection = collection_names(app, item["title"])
        if not group and app == "qq" and not duplicate and (item["title"] in QQ_PAGES or guard.collection):
            guard.page_title = item["title"] if item["title"] in QQ_PAGES else guard.collection[0]
            if callable(getattr(type(self._windows), "qq_page_window", None)):
                guard.page_window = lambda: self._windows.qq_page_window(source.identity, guard.page_title)
        # Decide before input: a category may immediately replace the
        # recent list, without a selected chat or an accessible page title.
        guard.native_page = not self._nested_groups and bool(
            getattr(guard, "collection", None) or getattr(guard, "page_title", ""))
        if not group and app == "wechat" and not fixed and not provider and not duplicate:
            # A successful selection can clear mentions or change the snippet.
            # Relax only *after* native selection of the verified same row.
            guard.confirm = lambda row: guard(row, confirmed=True)

            def recover(rows):
                nonlocal bound_key
                old = [signature(v) for v in source.rows.values()]
                current = []
                for row in rows:
                    data = parse_row(app, row)
                    if not data:
                        return None
                    current.append((data["title"], data["preview"][:320], data["time"]))
                target = signature(item)
                if (target not in current or sum(v[0] == item["title"] for v in current) != 1
                        or target not in old):
                    return None
                i, j = old.index(target), current.index(target)
                if not any(0 <= i + d < len(old) and 0 <= j + d < len(current)
                           and old[i + d] == current[j + d] for d in (-1, 1)):
                    return None
                bound_key = rows[j]["key"]
                return bound_key

            guard.recover = recover

        result = False
        pending, self._pending_click = self._pending_click, None
        try:
            if matches(live) and not intent.is_set():
                if pending and pending[0] == source.identity:
                    # In A → B → A, B may have received its click but not
                    # updated the selected row yet. Do not accept stale A.
                    wait = pending[1] + .12 - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                if not intent.is_set():
                    result = (provider or self._provider).activate(app, pid, key, guard)
            elif hovering:
                guard.trace("window-unverified")
        finally:
            if result:
                self._pending_click = None
            live = self._windows.inspect()
            page = result if isinstance(result, OpenedPage) else None
            if guard.native_page and page and not page.xid and live["active"] == "other":
                # A separate, verified QQ window keeps its own geometry.
                popup = getattr(guard, "page_window", None)
                xid = popup and popup()
                if xid:
                    page = OpenedPage(xid)
            if page and page.xid:
                ok = (live["active"] == "other" and live.get("active_id") == page.xid
                      and identity(live, app) == source.identity and not live.get("blocking")
                      and not intent.is_set())
            else:
                ok = bool(result and matches(live) and not intent.is_set())
            self._last_layout_key = None
            if guard.native_page and not page and matches(live) and not intent.is_set():
                # If the row was recycled before input, never retry at a
                # stale point. Expose the verified native window for selection.
                self._destination = None
                ok = not self._native_view(live, app)
                intent.native_only = ok
            elif ok:
                if page:
                    # Opening a collection says nothing about the individual
                    # chats inside it. It is never a verified drop target.
                    intent.opened_page = True
                    source.opened_page = "" if page.xid else getattr(guard, "page_title", item["title"])
                    source.selected = ""
                    self._destination = None
                    if page.surface and self._nested_groups:
                        from aggregate_groups import NativeGroup
                        opened = NativeGroup(provider or self._provider, app, source.identity, item,
                                             guard.collection, page.surface)
                        try:
                            data = opened.read(initial=True)
                        except Exception:
                            data = None
                        if data:
                            opened.update(data, source.width)
                        else:
                            opened.partial = opened.pending = True
                            opened.publish()
                        live = self._windows.inspect()
                        if (not intent.is_set() and identity(live, app) == source.identity
                                and (matches(live) if not page.xid else live.get("active_id") == page.xid)):
                            self._group = opened
                        else:
                            ok = False
                else:
                    source.opened_page = ""
                    source.selected = token
                    source.acknowledge(item)
                    # Keep only the latest confirmed destination. Another navigation
                    # invalidates it even if the user quickly returns to this app.
                    self._destination = None if duplicate or fixed or auxiliary else (
                        epoch, token, app, source.identity, bound_key, item["title"], group or provider or self._provider)
                    if group:
                        group.publish()
                if page and page.xid:
                    # An independent page owns focus. Leave its geometry alone.
                    self._observe(live)
                elif page and not self._nested_groups:
                    # The guarded action was delivered. Reveal the native
                    # client without enumerating or acknowledging its children.
                    ok = not self._native_view(live, app)
                elif navigation_width == self._inset(live) and aligned(live):
                    self._last_layout_key = self._layout_key(live, app, source.width)
                    self._observe(live)
                else:
                    self._arrange(live, passive=True)
            elif not intent.is_set() and matches(live) and previous in live["available"] and previous != app:
                self._arrange(live, previous)
            else:
                self._arrange(live, passive=True)
        if intent.is_set():
            return "interrupted"
        if not ok:
            if app == "wechat" and not getattr(intent, "drop", False):
                elapsed = round((time.monotonic() - started) * 1000)
                print("[aggregate] wechat-open", "steps=" + ",".join(stages[-4:] or ["window-unverified"]),
                      "ms=" + str(elapsed), flush=True)
            self._request_scan(live, force=True)
        return "" if ok else "open_failed"

    def open_drop(self, token, intent=None):
        """Only the loopback XDND receiver can supply a held-drag intent."""
        if intent is None:
            intent = threading.Event()
        intent.drop = True
        with self._interactive:
            result = self._command({"action": "open", "id": token}, intent)
            if not result["ok"]:
                kind = "hover" if getattr(intent, "hover", False) else "drop"
                if hasattr(intent, "trace"):
                    intent.trace("open-failed", reason=result["error"])
                else:
                    print("[aggregate] navigation", kind, result["error"], flush=True)
            return result["ok"]

    def drop_target(self, token, *, locate=False, trace=None):
        """Bind a native drag to the selected conversation and physical window."""
        with self._lock:
            if not self._destination or self._native or not self._state["enabled"]:
                if trace:
                    trace("unbound")
                return None
            epoch, opened, app, owner, key, title, reader = self._destination
            source = reader.source if reader is self._group else self._chats.sources.get(app)
            if (epoch != self._open_epoch or opened != token or not source or source.identity != owner
                    or source.selected != token or not all(owner) or not source.width
                    or sum(item["title"] == title for item in source.entries()) != 1):
                if trace:
                    trace("binding-changed")
                return None
            pid, xid = owner
            if locate and reader is not self._group:
                row = reader.selected_row(app, pid, key, locate_editor=True)
            else:
                row = reader.selected_row(app, pid, key)
            data = parse_row(app, row) if row and row.get("key") == key else None
            if not data or data["title"] != title:
                if trace:
                    trace("selected-row-unverified")
                return None
            live = self._windows.inspect()
            if (live["active"] != app or live.get("active_id") != xid or identity(live, app) != owner
                    or live.get("overlay") or live.get("blocking") or app in live.get("hidden", ())
                    or app in live.get("fixed", ())):
                if trace:
                    trace("foreground-changed")
                return None
            x, y, w, h = live["frames"][app]
            if w < source.width + 160 or h < 270:
                if trace:
                    trace("pane-too-small")
                return None
            # Some Qt builds don't expose a separate editable control. Keep
            # the fallback between the formatting toolbar and send buttons.
            point = [x + (w + source.width) // 2, y + h - 62]
            editor = row.get("composer")
            measured = False
            if editor:
                left, top, width, height = editor
                cx, cy = left + width // 2, top + height // 2
                if x + source.width < cx < x + w and y + h * .45 < cy < y + h:
                    point = [cx, cy]
                    measured = True
            if trace:
                trace("editor" if locate else "selected", app=app, measured=int(measured))
            return dict(pid=pid, xid=xid, epoch=epoch, frame=[x, y, w, h, source.width], point=point)

    def _conversation(self, payload, intent):
        if not self._state["enabled"]:
            return "not_enabled"
        self._init_windows()
        self._launch_focus = None
        snapshot = self._windows.inspect()
        if payload["action"] in ("native", "resume"):
            return self._native_view(snapshot, payload.get("app") if payload["action"] == "native" else "")
        if self._native and payload["action"] != "refresh":
            return "not_ready"
        self._observe(snapshot)
        if payload["action"] in ("group_back", "group_refresh"):
            return self._group_command(snapshot, payload, intent)
        if payload["action"] == "open":
            group = self._group
            if group and group.source.selected:
                if not group.lookup(payload["id"]):
                    return "conversation_gone"
                try:
                    if not self._prepare_group(snapshot, group, intent):
                        return "group_unavailable"
                except Exception:
                    return "group_unavailable"
                snapshot = self._windows.inspect()
                if intent.is_set() or identity(snapshot, group.app) != group.identity:
                    return "interrupted"
            return self._open(snapshot, payload["id"], intent=intent)
        if payload["action"] == "refresh":
            if self._avatars is not None:
                self._avatars.invalidate()
            self._request_scan(snapshot, force=True)
            return ""
        self._expanded = payload["expanded"]
        return self._arrange(snapshot, passive=True)

    def _native_view(self, snapshot, app):
        """Uncover both native panes without ending the desktop transaction."""
        if app and app not in snapshot["available"]:
            return "window_unavailable"
        if app and (snapshot.get("blocking") or (snapshot.get("overlay") and not snapshot.get("article"))):
            return "focus_failed"
        previous = self._native, self._native_owner
        self._open_epoch += 1
        self._next_scan = 0
        self._last_layout_key = None
        try:
            if app:
                # Focus first. A passive poll cannot silently switch the
                # window away from a file chooser or a call to make room.
                owner = identity(snapshot, app)
                live = self._apply(snapshot, app, focus=True, left_inset=0, native_width=0)
                if live["active"] != app or identity(live, app) != owner:
                    self._arrange(live, passive=True)
                    return "focus_failed"
                self._native, self._native_owner = app, owner
                self._next_scan = time.monotonic() + 8
                self._observe(live)
            else:
                self._native, self._native_owner = "", None
                self._arrange(snapshot, passive=True)
            return ""
        except Exception:
            self._native, self._native_owner = previous
            self._last_layout_key = None
            raise

    def _change(self, action, app):
        self._launch_focus = None
        enabled = self._state["enabled"]
        if action == "leave":
            return self._leave() if enabled else ""
        if not enabled and action != "enter":
            return "not_enabled"
        if self._native and action in ("focus", "launch") and app != self._native:
            return "not_ready"

        try:
            self._init_windows()
            snapshot = self._windows.inspect()
        except Exception:
            return "x11_unavailable"

        if action in ("focus", "launch") and app not in snapshot["available"]:
            self._observe(snapshot)
            if action == "focus":
                return "window_unavailable"
            if app not in self._launching:
                try:
                    child = start_app(app)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    return "launch_failed"
                if child is None:
                    return "already_running"
                self._next_scan = 0
                self._launching[app] = (child, time.monotonic() + 30)
                self._publish(launching=list(self._launching))
            self._launch_focus = (app, snapshot.get("active_id", snapshot["active"]), time.time())
            return ""

        try:
            if not enabled:
                self._mark_active(True)
            error = self._arrange(snapshot, app if app in snapshot["available"] else None)
            self._request_scan(snapshot, force=True)
            return error
        except Exception:
            self._last_layout_key = None
            if not enabled:
                # A failed first layout may already have moved one of the two
                # windows. If rollback also fails, leave the exit button usable.
                if self._leave():
                    self._observe(snapshot)
                    return "restore_failed"
            return "layout_failed"

    def command(self, payload):
        action = payload.get("action")
        viewer, seq = payload.get("viewer"), payload.get("seq")
        if action not in ("open", "cancel_open") or viewer is None:
            return self._command(payload, threading.Event())
        if (not isinstance(viewer, str) or not 16 <= len(viewer) <= 64 or not viewer.isascii()
                or not viewer.isalnum() or type(seq) is not int or not 0 < seq < 2**53
                or not isinstance(payload.get("id"), str)):
            return {"ok": False, "aggregate": self._state, "error": "invalid_request"}
        # Register before acquiring the native lock. A newer request can
        # interrupt validation, paging and confirmation but not run a second
        # physical action in parallel. Older packets may arrive out of order.
        with self._intent_lock:
            old = self._intents.get(viewer)
            if old and (seq < old[0] or (seq == old[0] and action == "open")):
                return {"ok": False, "aggregate": self._state, "error": "interrupted"}
            if old:
                old[1].set()
            intent = threading.Event()
            self._intents.pop(viewer, None)
            self._intents[viewer] = (seq, intent)
            if len(self._intents) > 64:
                self._intents.pop(next(iter(self._intents)))[1].set()
            if action == "cancel_open":
                intent.set()
                return {"ok": True, "aggregate": self._state, "error": ""}
        intent.focus_input = payload.get("focus_input") is True
        with self._interactive:
            return self._command(payload, intent)

    def _command(self, payload, intent):
        with self._lock:
            if intent.is_set():
                return {"ok": False, "aggregate": self._state, "error": "interrupted"}
            action = payload.get("action")
            app = payload.get("app")
            if ("layout" in payload or (app is not None and app not in APPS)
                    or (action in ("focus", "launch", "native") and app not in APPS)
                    or (action in ("open", "cancel_open") and not isinstance(payload.get("id"), str))
                    or (action == "sidebar" and not isinstance(payload.get("expanded"), bool))):
                error = "invalid_request"
            elif action == "cancel_open":
                if self._locating and payload["id"] == self._locating_id:
                    self._open_epoch += 1
                error = ""
            elif action in ("refresh", "open", "sidebar", "native", "resume", "group_back", "group_refresh"):
                if action in ("open", "sidebar"):
                    self._open_epoch += 1
                try:
                    error = self._conversation(payload, intent)
                except Exception:
                    self._last_layout_key = None
                    error = "layout_failed"
            elif action in ("enter", "leave", "focus", "launch"):
                if action != "leave":
                    self._open_epoch += 1
                error = self._change(action, app)
                if not error and action in ("enter", "leave"):
                    self._save_mode()
            else:
                error = "invalid_request"
            response = {"ok": not error, "aggregate": self._state, "error": error}
            if not error and getattr(intent, "native_only", False):
                response["native_only"] = True
            elif not error and getattr(intent, "opened_page", False):
                response["opened_page"] = True
            first = self._scan_ready if not error and action in ("enter", "refresh") else None
        # Let the first paint include both sources on responsive desktops.
        # Release the session lock first so the reader can publish its result.
        if first and first.wait(0.19):
            response["aggregate"] = self._state
        return response
