import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'root/scripts'


class QQWatchdogTests(unittest.TestCase):
    def main_pids(self, lines):
        # Simulate procps over a fixed process list, including other launchers.
        script = """
            set -euo pipefail
            source "$1"
            pgrep() {
                [[ "$1" == "-af" ]]
                local pattern="$2" pid cmd
                while read -r pid cmd; do
                    if [[ "$cmd" =~ $pattern ]]; then
                        echo "$pid $cmd"
                    fi
                done
            }
            qq_main_pids
        """
        return subprocess.run(
            ['bash', '-c', script, 'test', SCRIPTS / 'qq/qq-processes.sh'],
            text=True, input=''.join(f'{n} {cmd}\n' for n, cmd in enumerate(lines, 1)),
            capture_output=True, timeout=4,
        )

    def test_link_and_resolved_main_only(self):
        result = self.main_pids([
            '/usr/bin/qq --no-sandbox',
            '/opt/QQ/qq --type=renderer',
            '/opt/QQ/qq --no-sandbox --force-renderer-accessibility',
            '/opt/QQ/qq-helper',
            '/bin/bash /scripts/run-desktop-app.sh qq /usr/bin/qq',
            '/opt/QQ/qq --no-sandbox --type=utility',
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['1', '3'])

    def test_orphan_helpers_are_not_a_healthy_client(self):
        for commands in ([], ['/opt/QQ/qq --type=zygote', '/usr/bin/qq --type gpu-process']):
            with self.subTest(commands=commands):
                result = self.main_pids(commands)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, '')

    def test_concurrent_launcher_is_ignored(self):
        import fcntl
        with tempfile.TemporaryDirectory() as home:
            for name in ('qq', 'wechat'):
                with self.subTest(name=name), open(Path(home) / f'{name}-launch.lock', 'w') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    result = subprocess.run(
                        ['bash', SCRIPTS / 'run-desktop-app.sh', name, 'false'],
                        env={**os.environ, 'DESKTOP_APP_STATE_DIR': home, 'DESKTOP_APP_LOG_DIR': home},
                        capture_output=True, text=True, timeout=3,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('already managed', result.stderr)
