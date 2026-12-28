"""Run only on the private Xvfb used for aggregate integration checks."""

import os
from pathlib import Path
from queue import Empty, Queue
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root/scripts"))
from aggregate_signals import DesktopSignals


def check():
    from Xlib import X, display
    conn = display.Display()
    window = conn.screen().root.create_window(5, 5, 600, 400, 0, X.CopyFromParent)
    window.map()
    gc = window.create_gc(foreground=0xabcdef)
    conn.sync()
    events = Queue()
    monitor = DesktopSignals((("qq", window.id, 200),), events.put)
    try:
        assert events.get(timeout=2) is None and monitor.ready, "DAMAGE subscription failed"
        for x in range(320, 480):
            window.fill_rectangle(gc, x, 270, 2, 18)
        conn.sync()
        try:
            event = events.get(timeout=.25)
        except Empty:
            pass
        else:
            raise AssertionError(f"right-pane paint triggered a read for {event}")
        started = time.monotonic()
        for y in range(20, 60):
            window.fill_rectangle(gc, 15, y, 80, 1)
        conn.sync()
        assert events.get(timeout=.75) == "qq", "missed muted list update"
        elapsed = (time.monotonic() - started) * 1000
        time.sleep(.15)
        assert events.empty(), "one paint burst must not cause multiple scans"
        window.fill_rectangle(gc, 15, 20, 80, 1)
        conn.sync()
        assert events.get(timeout=.75) == "qq", "repeat repaint at the same location was lost"
        assert not monitor.properties.is_set(), "paint should not wake title checks"
        window.set_wm_name("aggregate fixture")
        conn.sync()
        assert events.get(timeout=.75) == "qq", "title change did not wake this app"
        assert monitor.properties.wait(.5), "title monitor was not signalled"
        window.configure(x=30)
        conn.sync()
        assert events.get(timeout=.75) is None, "no layout wake"
        assert monitor.ready
        print(f"XDamage: 160 right-pane writes ignored, 40 list writes coalesced in {elapsed:.1f} ms, "
              "same-region redraw and layout wake OK")
    finally:
        monitor.close()
        monitor._thread.join(timeout=1)
        window.destroy()
        conn.close()
        assert not monitor._thread.is_alive(), "monitor did not stop"


if __name__ == "__main__":
    if os.environ.get("AXI_AGGREGATE_NATIVE") != "1" or os.environ.get("DISPLAY") != ":96":
        raise SystemExit("requires the isolated aggregate test display")
    check()
