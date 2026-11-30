#!/usr/bin/env python3
"""Verify the install terminal's sudo preflight with a fake sudo and stub runner."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FAKE_SUDO = '''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$SUDO_LOG"
if [[ "$1" = -n ]]; then [[ "$SUDO_MODE" = nopasswd ]]; exit; fi
# Interactive validation: a password-less account can never satisfy it.
[[ "$1" = -v && "$SUDO_MODE" = password ]]
'''


class AppLaunchTests(unittest.TestCase):
    def launch(self, mode):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            source = temp / 'source'
            (source / 'linux').mkdir(parents=True)
            (source / 'shared').mkdir()
            (source / 'windows').mkdir()
            shutil.copy(ROOT / 'linux/app-launch.sh', source / 'linux/app-launch.sh')
            (source / 'linux/runner.py').write_text('print("runner")\n')
            bin_dir = temp / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'sudo').write_text(FAKE_SUDO)
            (bin_dir / 'sudo').chmod(0o755)
            log = temp / 'sudo.log'
            log.touch()
            home = temp / 'home'
            (home / '.local/share/dev-bootstrap').mkdir(parents=True)
            env = {**os.environ, 'HOME': str(home), 'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                   'SUDO_LOG': str(log), 'SUDO_MODE': mode}
            result = subprocess.run(
                ['bash', str(source / 'linux/app-launch.sh'), 'config.json', 'events.jsonl'],
                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            return result, log.read_text().splitlines()

    def test_passwordless_account_skips_interactive_validation(self):
        result, calls = self.launch('nopasswd')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('runner', result.stdout)
        self.assertEqual(calls, ['-n true'])

    def test_password_account_still_validates_interactively(self):
        result, calls = self.launch('password')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['-n true', '-v'])

    def test_failed_authentication_stops_before_runner(self):
        result, calls = self.launch('locked')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('runner', result.stdout)
        self.assertEqual(calls, ['-n true', '-v'])



class RunnerSudoTests(unittest.TestCase):
    """The packaged runner repeats the preflight; it must not reintroduce the prompt."""

    def run_main(self, nopasswd):
        sys.path.insert(0, str(ROOT / 'linux'))
        import runner
        from lib.config import defaults, validate
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            ok = args == ['sudo', '-n', 'true'] and nopasswd or args == ['sudo', '-v']
            if not ok and kwargs.get('check'):
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0 if ok else 1)

        with tempfile.TemporaryDirectory() as temp:
            config = validate(defaults())
            config['contentCommit'] = '1' * 40
            path = Path(temp) / 'config.json'
            path.write_text(json.dumps(config))
            with patch.object(sys, 'argv', ['runner.py', '--config', str(path), '--events', str(Path(temp) / 'e.jsonl')]),                     patch.object(runner.os, 'getuid', return_value=1000),                     patch.object(runner.Path, 'home', return_value=Path(temp)),                     patch.object(runner, 'execute', return_value=0),                     patch.object(runner.subprocess, 'run', side_effect=fake_run):
                self.assertEqual(runner.main(), 0)
        return calls

    def test_passwordless_runner_never_prompts(self):
        self.assertEqual(self.run_main(True), [['sudo', '-n', 'true']])

    def test_password_runner_still_validates(self):
        self.assertEqual(self.run_main(False), [['sudo', '-n', 'true'], ['sudo', '-v']])


if __name__ == '__main__':
    unittest.main()
