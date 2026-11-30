#!/usr/bin/env bash
# Invoked in a visible WSL terminal. Arguments are paths, never shell source.
set -euo pipefail
config="${1:?configuration path}"
events="${2:?events path}"
step="${3:-}"
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ "$(id -u)" != 0 ]] || { echo '개발 계정으로 실행하세요.'; exit 1; }
# 'sudo -v' 단독으로는 NOPASSWD 규칙을 무시하고 비밀번호를 요구하는 sudo 자체의 동작 때문에,
# 같은 계정이 비밀번호 필요 규칙(예: %sudo 그룹)과 NOPASSWD 규칙을 동시에 가지면 항상 비밀번호를 묻는다.
# 먼저 비대화형으로 시도해 NOPASSWD 계정은 바로 통과시키고, 실제로 비밀번호가 필요한 계정만 묻는다.
sudo -n true 2>/dev/null || sudo -v
if ! command -v python3 >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y python3
fi
# Links installed in the user profile must survive moving/deleting the Windows app.
runtime="$HOME/.local/share/dev-bootstrap/runtime"
mkdir -p "$runtime"
exec 9>"$HOME/.local/share/dev-bootstrap/launch.lock"
flock -n 9 || { echo '다른 설치가 실행 중입니다.'; exit 1; }
cp -R "$source_dir/linux" "$source_dir/shared" "$source_dir/windows" "$runtime/"
args=(--config "$config" --events "$events")
if [[ -n "$step" ]]; then args+=(--step "$step"); fi
python3 "$runtime/linux/runner.py" "${args[@]}"
