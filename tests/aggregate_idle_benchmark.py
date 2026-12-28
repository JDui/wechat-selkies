"""Compare idle scheduler work. Two synthetic clients, no account, display or network."""

import argparse
import json
from pathlib import Path
import sys
import time
from unittest.mock import Mock


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--no-signals", action="store_true")
    args = parser.parse_args()
    if args.seconds < 12:
        parser.error("allow at least one full heartbeat")
    root = args.source.resolve()
    sys.path[:0] = [str(root / "tests"), str(root / "root/scripts")]
    from test_aggregate_session import AggregateSessionTests, accessible_row
    f = AggregateSessionTests()
    f.setUp()
    try:
        for app, pid in (("wechat", 11), ("qq", 22)):
            f.provider.rows[app, pid] = [accessible_row(app, "Topic\npreview\n10:11")]
        f.provider.scan = Mock(wraps=f.provider.scan)
        mode = f.mode
        if hasattr(mode, "poll"):
            mode._watch = Mock(ready=not args.no_signals)
        mode.command({"action": "enter"})

        def pull():
            revision = str(mode.status()["revision"])
            if hasattr(mode, "poll"):
                mode.poll(revision, lambda: False, background=args.background)
            else:
                if not args.background:
                    mode.wait_for_change(revision, lambda: False)
                mode.status(refresh=True)
                if args.background:
                    time.sleep(1.2)
                    return
            time.sleep(.065)

        deadline = time.monotonic() + 60
        while mode._idle_scans < 7:
            if time.monotonic() > deadline:
                raise RuntimeError("idle state never reached")
            pull()
        assert all(mode._chats.width(a) for a in ("wechat", "qq"))
        f.provider.scan.reset_mock()
        f.windows.inspect.reset_mock()
        started = time.monotonic()
        cpu = time.process_time()
        requests = 0
        while time.monotonic() - started < args.seconds:
            pull()
            requests += 1
        elapsed = time.monotonic() - started
        counts = dict(pulls=requests, sourceReads=f.provider.scan.call_count,
                      windowInspections=f.windows.inspect.call_count)
        print(json.dumps(dict(implementation="linger" if hasattr(mode, "poll") else "legacy",
                              background=args.background, signalsAvailable=not args.no_signals,
                              seconds=round(elapsed, 2), processCpuMs=round((time.process_time() - cpu) * 1000, 2),
                              counts=counts, perMinute={k: round(v * 60 / elapsed, 2) for k, v in counts.items()})))
    finally:
        f.doCleanups()


if __name__ == "__main__":
    main()
