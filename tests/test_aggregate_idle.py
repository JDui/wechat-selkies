"""Idle scheduling under two passive clients, multiple tabs and native activity."""

import concurrent.futures
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

import test_aggregate_session as session


class IdleReads(unittest.TestCase):
    def setUp(self):
        f = session.AggregateSessionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.m = m = f.mode
        self.f = f
        for app, pid in (("wechat", 11), ("qq", 22)):
            f.provider.rows[app, pid] = [session.accessible_row(app, "Topic\nold\n10:11")]
        self.scan = f.provider.scan = Mock(wraps=f.provider.scan)
        m.command({"action": "enter"})
        self.assertTrue(m._scan_ready.wait(2))
        self.assertEqual(len(m.status()["conversations"]), 2)
        self.revision = str(m.status()["revision"])
        m._idle_scans = 8
        m._next_scan = time.monotonic() + 8
        m._paint_after = 0
        m._watch = Mock(ready=True)
        self.scan.reset_mock()
        f.windows.inspect.reset_mock()

    def pull(self, timeout=.1, **options):
        return self.m.poll(self.revision, lambda: False, timeout=timeout, **options)

    def test_idle_without_a_subscriber_or_due_read_performs_no_work(self):
        m = self.m
        self.assertIs(self.pull(), m.status())
        for _ in range(200):
            m._window_changed("qq")
        self.assertEqual(m.metrics()["windowEvents"], 1)
        self.assertEqual(m._dirty, {"qq"})
        self.f.windows.inspect.assert_not_called()
        self.scan.assert_not_called()

    def test_muted_paint_refreshes_only_its_source_and_never_postpones_safety(self):
        m = self.m
        safety = m._next_scan
        self.f.provider.rows["wechat", 11][0]["label"] = "Topic\nmuted update\n10:12"
        m._window_changed("wechat")
        state = self.pull(timeout=1)
        self.assertTrue(m._scan_ready.wait(1))
        self.assertIn("muted update", [r["preview"] for r in state["conversations"]])
        self.scan.assert_called_once_with("wechat", 11)
        self.assertLessEqual(m._next_scan, safety)

    def test_repeated_paint_backs_off_only_the_unchanged_source(self):
        m = self.m
        for _ in range(6):
            m._paint_after = 0
            m._paint_deadlines.clear()
            m._window_changed("qq")
            m.status(refresh=True)
            self.assertTrue(m._scan_ready.wait(1))
        self.assertGreater(m._paint_deadlines["qq"], time.monotonic() + 2)
        self.scan.reset_mock()
        m._paint_after = 0
        m._window_changed("qq")
        m._window_changed("wechat")
        m.status(refresh=True)
        self.assertTrue(m._scan_ready.wait(1))
        self.scan.assert_called_once_with("wechat", 11)
        self.assertIn("qq", m._dirty)
        m.notify("qq")
        m.status(refresh=True)
        self.assertTrue(m._scan_ready.wait(1))
        self.assertEqual(self.scan.call_args_list[-1], call("qq", 22))

    def test_native_visit_suspends_reads_until_resume(self):
        m = self.m
        self.assertTrue(m.command({"action": "native", "app": "qq"})["ok"])
        m.notify("wechat")
        m._next_scan = 0
        m.status(refresh=True)
        self.scan.assert_not_called()
        self.assertGreater(m._next_scan, time.monotonic())
        self.assertTrue(m.command({"action": "resume"})["ok"])
        m.status(refresh=True)
        self.assertTrue(m._scan_ready.wait(1))
        self.assertEqual(self.scan.call_count, 2)

    def test_all_tabs_see_same_change_and_share_one_source_read(self):
        waiting = threading.Barrier(5)
        def receive():
            waiting.wait(1)
            return self.pull(timeout=2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = [pool.submit(receive) for _ in range(4)]
            waiting.wait(1)
            self.f.provider.rows["qq", 22][0]["label"] = "Topic\nurgent\n10:13"
            self.m.notify("qq")
            for result in results:
                rows = result.result(timeout=1)["conversations"]
                self.assertIn("urgent", [r["preview"] for r in rows])
        self.scan.assert_called_once_with("qq", 22)

    def test_overlay_geometry_wakes_layout_without_scanning_chats(self):
        self.f.snapshot["overlay"] = (0, 40, 800, 400)
        self.m._window_changed(None)
        self.assertEqual(self.pull(timeout=1)["inset"], 0)
        self.f.windows.inspect.assert_called_once()
        self.scan.assert_not_called()

    def test_busy_navigation_does_not_drop_a_layout_wake(self):
        self.m._window_changed(None)
        with self.m._lock:
            self.pull(.015)
            self.assertTrue(self.m._layout_pending)
        self.f.snapshot["overlay"] = (0, 40, 800, 400)
        self.assertEqual(self.pull(timeout=1)["inset"], 0)
        self.assertFalse(self.m._layout_pending)

    def test_deadlines_require_healthy_signal_and_usable_list(self):
        m = self.m
        self.assertEqual(m._quiet_period(), 12)
        self.pull(.01, background=True)
        self.assertEqual(m._quiet_period(), 12)
        self.pull(.01)
        self.assertEqual(m._quiet_period(), 8)
        m._watch.ready = False
        self.assertLessEqual(m._quiet_period(), 1.45)
        m._watch.ready = True
        m._chats.sources["qq"].width = 0
        self.assertLessEqual(m._quiet_period(), 1.45)
        m._chats.sources["wechat"].page["pending"] = True
        self.assertLessEqual(m._quiet_period(), .55)

    def test_deadline_reads_both_apps_without_an_event(self):
        self.m._next_scan = 0
        self.f.provider.rows["qq", 22][0]["label"] = "Topic\nsilent\n10:13"
        self.assertIn("silent", [r["preview"] for r in self.pull(timeout=1)["conversations"]])
        self.assertTrue(self.m._scan_ready.wait(1))
        self.assertEqual(self.scan.call_args_list, [call("qq", 22), call("wechat", 11)])

    def test_empty_desktop_backs_off_and_does_not_spin(self):
        self.f.snapshot.update(available=[], active="other", pids={}, frames={})
        self.m._next_scan = 0
        self.pull()
        self.assertGreater(self.m._next_scan, time.monotonic())
        self.scan.assert_not_called()

    def test_returning_activity_bypasses_long_wait_but_mouse_burst_coalesces(self):
        now = time.time()
        for i in range(70):
            self.m.interaction(now + i / 100)
        self.assertEqual(self.m._notice - self.m._consumed, 1)
        self.pull()
        self.assertEqual(self.scan.call_count, 2)

    def test_monitor_is_reused_then_released_on_window_change_and_exit(self):
        m = self.m
        m._watch_windows = True
        m._watch = None
        self.f.snapshot["xids"] = {"qq": 101, "wechat": 103}
        def create(targets, _):
            return Mock(targets=targets, failed=False, expires=time.monotonic() + 20)
        with patch("aggregate_signals.DesktopSignals", side_effect=create) as build:
            m._watch_windows_for_changes(self.f.snapshot)
            first = m._watch
            m._watch_windows_for_changes(self.f.snapshot)
            first.extend.assert_called_once()
            self.f.snapshot["active_id"] = 99
            m._watch_windows_for_changes(self.f.snapshot)
            self.assertIn((None, 99, 0), m._watch.targets)
            first.close.assert_called_once()
            self.assertEqual(build.call_count, 2)
            second = m._watch
            m.command({"action": "leave"})
            second.close.assert_called_once()
            self.assertIsNone(m._watch)

    def test_property_notifications_only_replace_timer_when_monitor_is_live(self):
        with patch("aggregate_session.time.sleep") as sleep:
            self.m._watch.ready = False
            self.m.wait_for_properties(3)
            sleep.assert_called_once_with(3)
            self.m._watch.properties.wait.assert_not_called()
            self.m._watch.ready = True
            self.m._watch.properties.wait.return_value = True
            self.m.wait_for_properties(3)
            self.m._watch.properties.wait.assert_called_once_with(12)
            self.m._watch.properties.clear.assert_called_once()
            sleep.assert_called_with(.31)

    def test_only_negotiated_clients_linger_and_reconnect_still_delivers_events(self):
        import notification_bridge as bridge
        path = "/pull?since=0&aggregate_revision=" + self.revision + "&wait=1&linger=1&background=1"
        handler = Mock(path=path, headers={})
        queue = bridge.EventQueue(5)
        queue.push({"app": "qq", "title": "new"})
        with patch.object(bridge, "AGGREGATE", self.m), patch.object(bridge, "QUEUE", queue), patch.object(
                self.m, "poll", wraps=self.m.poll) as poll:
            bridge.NotificationBridgeHandler.do_GET(handler)
            poll.assert_not_called()
            handler.headers = {"X-Selkies-Delta": "2"}
            bridge.NotificationBridgeHandler.do_GET(handler)
            poll.assert_called_once()
            self.assertTrue(poll.call_args.kwargs["background"])
            body = handler._send_json.call_args.args[1]
            self.assertEqual(body["latest_id"], 1)
            self.assertEqual(body["events"][0]["title"], "new")
            self.assertIsNone(body["aggregate"])
            self.assertTrue(body["metrics"]["watching"])

    def test_shared_worker_is_reused_and_exits_immediately_on_leave(self):
        worker = self.m._scan_worker
        for _ in range(4):
            self.m.command({"action": "refresh"})
            self.assertTrue(self.m._scan_ready.wait(1))
            self.assertIs(self.m._scan_worker, worker)
        self.assertEqual(self.scan.call_count, 8)
        self.m.command({"action": "leave"})
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(self.m._scan_worker)
        self.assertIsNone(self.m._scan_job)

    def test_slow_read_does_not_swallow_explicit_refresh(self):
        m = self.m
        started, finish = threading.Event(), threading.Event()
        scan = self.f.provider.scan
        def delayed(app, pid):
            started.set()
            finish.wait(2)
            return scan(app, pid)
        self.f.provider.scan = delayed
        m.notify("qq")
        with m._lock:
            done = m._request_scan(self.f.snapshot)
        try:
            self.assertTrue(started.wait(1))
            with m._lock:
                self.assertIsNone(m._request_scan(self.f.snapshot, force=True))
        finally:
            finish.set()
        self.assertTrue(done.wait(1))
        self.assertEqual(m._next_scan, 0)
        self.pull()
        self.assertTrue(m._scan_ready.wait(1))
        self.assertEqual(self.scan.call_args_list, [call("qq", 22), call("qq", 22), call("wechat", 11)])

    def test_non_chat_event_and_stale_revision_do_not_trigger_accessibility(self):
        self.m.notify("system")
        self.assertIs(self.m.poll(self.revision, lambda: True), self.m.status())
        self.assertIs(self.m.poll("0", lambda: False), self.m.status())
        self.scan.assert_not_called()
        self.f.windows.inspect.assert_not_called()
