#!/usr/bin/env python3
"""Verify Docker setup without sudo, network, or host package changes."""
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('docker_engine', ROOT / 'linux/docker_engine.py')
docker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docker)


class DockerTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.patches = [
            patch.object(docker.os, 'getuid', return_value=1000),
            patch.object(docker, 'username', return_value='developer'),
            patch.object(docker, 'in_docker_group', return_value=False),
            patch.object(docker, 'installed', return_value=False),
            patch.object(docker, 'run', side_effect=self.run_command),
            patch.object(docker.Path, 'is_dir', return_value=True),
            patch.object(docker.Path, 'is_file', return_value=False),
            patch.object(docker.Path, 'exists', return_value=False),
            patch.object(docker.Path, 'glob', return_value=[]),
            patch.object(docker.Path, 'read_text', return_value='ID=ubuntu\nVERSION_CODENAME=noble\n'),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def run_command(self, args, **kwargs):
        self.commands.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout='amd64\n')

    def test_optional_catalog_and_dependency(self):
        with (ROOT / 'shared/catalog.json').open() as stream:
            catalog = json.load(stream)
        entry = next(item for item in catalog if item['id'] == 'docker')
        self.assertEqual(entry['depends'], ['base'])
        self.assertFalse(any(entry['defaults'].values()))

    def test_install_packages_service_group_and_verify(self):
        with patch.object(docker, 'check', return_value=0) as check:
            self.assertEqual(docker.install(), 0)
            check.assert_called_once()
        commands = [args for args, _ in self.commands]
        self.assertIn(['sudo', 'usermod', '-aG', 'docker', 'developer'], commands)
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'docker.service'], commands)
        apt = next(args for args in commands if 'install' in args and 'apt-get' in args)
        self.assertIn('--no-remove', apt)
        self.assertTrue(set(docker.PACKAGES).issubset(apt))

    def test_no_systemd_requests_restart_before_mutations(self):
        with patch.object(docker.Path, 'is_dir', return_value=False):
            self.assertEqual(docker.install(), 21)
        self.assertEqual(self.commands, [])

    def test_conflicting_package_is_not_removed(self):
        with patch.object(docker, 'installed', side_effect=lambda name: name == 'containerd'):
            with self.assertRaisesRegex(ValueError, 'containerd'):
                docker.install()
        self.assertEqual(self.commands, [])

    def test_existing_source_file_is_preserved(self):
        with patch.object(docker.Path, 'exists', return_value=True):
            with self.assertRaisesRegex(ValueError, '기존 저장소'):
                docker.install()
        self.assertEqual(self.commands, [])

    def test_official_source_is_reused(self):
        def read(path):
            return ('ID=ubuntu\nVERSION_CODENAME=noble\n' if str(path) == '/etc/os-release'
                    else 'deb https://download.docker.com/linux/ubuntu noble stable')
        with patch.object(docker.Path, 'read_text', read), \
                patch.object(docker.Path, 'is_file', return_value=True), \
                patch.object(docker, 'check', return_value=0):
            docker.install()
        self.assertFalse(any('tee' in args or 'curl' in args for args, _ in self.commands))

    def test_failed_package_install_does_not_add_group(self):
        def fail(args, **kwargs):
            result = self.run_command(args, **kwargs)
            if 'apt-get' in args and 'install' in args:
                raise subprocess.CalledProcessError(100, args)
            return result
        with patch.object(docker, 'run', side_effect=fail):
            with self.assertRaises(subprocess.CalledProcessError):
                docker.install()
        self.assertFalse(any('usermod' in args for args, _ in self.commands))

    def test_missing_group_fails_check_without_sudo_prompt(self):
        with patch.object(docker, 'installed', return_value=True):
            self.assertEqual(docker.check(), 1)
        self.assertEqual(self.commands, [])

    def test_check_uses_local_socket_and_fresh_group(self):
        with patch.object(docker, 'installed', return_value=True), \
                patch.object(docker, 'in_docker_group', return_value=True):
            self.assertEqual(docker.check(), 0)
        self.assertIn((['sg', 'docker', '-c', docker.LOCAL_INFO],
                       {'stdout': subprocess.DEVNULL, 'timeout': 30}), self.commands)
        self.assertFalse(any('sudo' in args for args, _ in self.commands))

    def test_inaccessible_daemon_does_not_pass(self):
        def fail(args, **kwargs):
            if args[0] == 'sg':
                raise subprocess.CalledProcessError(1, args)
            return self.run_command(args, **kwargs)
        with patch.object(docker, 'installed', return_value=True), \
                patch.object(docker, 'in_docker_group', return_value=True), \
                patch.object(docker, 'run', side_effect=fail):
            with self.assertRaises(subprocess.CalledProcessError):
                docker.check()


if __name__ == '__main__':
    unittest.main()
