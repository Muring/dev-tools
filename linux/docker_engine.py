#!/usr/bin/env python3
"""Install the Ubuntu Docker Engine and verify the local system service."""
import grp
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

PACKAGES = ('docker-ce', 'docker-ce-cli', 'containerd.io',
            'docker-buildx-plugin', 'docker-compose-plugin')
CONFLICTS = ('docker.io', 'docker-compose', 'docker-compose-v2', 'docker-doc',
             'docker-buildx', 'podman-docker', 'containerd', 'runc')
LOCAL_INFO = '/usr/bin/docker --host unix:///var/run/docker.sock info'


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def installed(package):
    result = subprocess.run(['dpkg-query', '-W', '-f=${Status}', package],
                            capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() == 'install ok installed'


def username():
    return pwd.getpwuid(os.getuid()).pw_name


def in_docker_group():
    try:
        group = grp.getgrnam('docker')
        return username() in group.gr_mem or pwd.getpwuid(os.getuid()).pw_gid == group.gr_gid
    except KeyError:
        return False


def check():
    if not all(installed(package) for package in PACKAGES) or not in_docker_group():
        return 1
    run(['systemctl', 'is-enabled', '--quiet', 'docker.service'])
    run(['systemctl', 'is-active', '--quiet', 'docker.service'])
    run(['/usr/bin/docker', 'compose', 'version'])
    run(['/usr/bin/docker', 'buildx', 'version'])
    # A fresh group context also works before the installer terminal is reopened.
    # Explicit local socket avoids accepting a remote/Desktop Docker context.
    run(['sg', 'docker', '-c', LOCAL_INFO], stdout=subprocess.DEVNULL, timeout=30)
    return 0


def install():
    if os.getuid() == 0:
        raise ValueError('root가 아닌 설치 대상 Ubuntu 개발 계정으로 실행하세요.')
    release = {}
    for line in Path('/etc/os-release').read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep:
            release[key] = value.strip('"\'')
    codename = release.get('UBUNTU_CODENAME') or release.get('VERSION_CODENAME', '')
    if release.get('ID') != 'ubuntu' or not re.fullmatch('[a-z]+', codename):
        raise ValueError('Ubuntu 버전 정보를 확인할 수 없습니다.')
    if not Path('/run/systemd/system').is_dir():
        print('Docker 자동 시작에 systemd가 필요합니다. /etc/wsl.conf의 [boot]에 '
              'systemd=true를 설정하고 WSL을 재시작한 뒤 재시도하세요.', flush=True)
        return 21
    conflicts = [package for package in CONFLICTS if installed(package)]
    if conflicts:
        raise ValueError('기존 패키지와 충돌합니다. 사용 중인 컨테이너를 확인한 뒤 별도로 정리하세요: '
                         + ', '.join(conflicts))
    # Reuse an existing official repository instead of adding duplicate Signed-By entries.
    sources = [Path('/etc/apt/sources.list')]
    sources += list(Path('/etc/apt/sources.list.d').glob('*.list'))
    sources += list(Path('/etc/apt/sources.list.d').glob('*.sources'))
    configured = any(path.is_file() and 'download.docker.com/linux/ubuntu' in path.read_text()
                     for path in sources)
    if not configured:
        destination = Path('/etc/apt/sources.list.d/docker.sources')
        if destination.exists():
            raise ValueError(f'기존 저장소 설정을 확인하세요: {destination}')
        arch = run(['dpkg', '--print-architecture'], capture_output=True, text=True).stdout.strip()
        if not re.fullmatch('[a-z0-9]+', arch):
            raise ValueError('지원하지 않는 아키텍처 값입니다.')
        run(['sudo', 'install', '-m', '0755', '-d', '/etc/apt/keyrings'])
        with tempfile.TemporaryDirectory(prefix='dev-bootstrap-docker-') as temporary:
            key = Path(temporary) / 'docker.asc'
            run(['curl', '--fail', '--silent', '--show-error', '--location',
                 '--proto', '=https', '--proto-redir', '=https',
                 'https://download.docker.com/linux/ubuntu/gpg', '-o', str(key)])
            run(['sudo', 'install', '-m', '0644', str(key), '/etc/apt/keyrings/docker.asc'])
        source = (f'Types: deb\nURIs: https://download.docker.com/linux/ubuntu\n'
                  f'Suites: {codename}\nComponents: stable\nArchitectures: {arch}\n'
                  'Signed-By: /etc/apt/keyrings/docker.asc\n')
        run(['sudo', 'tee', str(destination)], input=source, text=True, stdout=subprocess.DEVNULL)
    run(['sudo', 'apt-get', 'update'])
    run(['sudo', 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', 'install',
         '-y', '--no-remove', *PACKAGES])
    run(['sudo', 'systemctl', 'enable', '--now', 'docker.service'])
    if not in_docker_group():
        run(['sudo', 'usermod', '-aG', 'docker', username()])
    print('Docker Engine 설치 후 검증합니다. sudo 없이 사용하려면 Ubuntu 로그인 세션을 새로 열어주세요.',
          flush=True)
    return check()


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2 or sys.argv[1] not in ('check', 'install'):
            raise ValueError('사용법: docker_engine.py check|install')
        sys.exit(check() if sys.argv[1] == 'check' else install())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
