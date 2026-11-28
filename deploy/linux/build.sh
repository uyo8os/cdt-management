#!/usr/bin/env bash
set -euo pipefail

if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo "请在 amd64 Linux 上构建发布包。" >&2
  exit 1
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
project_dir=$(cd -- "$script_dir/../.." && pwd)
output_dir="$project_dir/dist/linux"
archive=cdt-management-linux-amd64.tar.gz
mkdir -p -- "$output_dir"

work_dir=$(mktemp -d)
staged_archive=''
cleanup() {
  if [[ -n "$staged_archive" ]]; then
    rm -f -- "$staged_archive" "$staged_archive.sha256"
  fi
  rm -rf -- "$work_dir"
}
trap cleanup EXIT

npm --prefix "$project_dir/web" ci --ignore-scripts
npm --prefix "$project_dir/web" run build -- --outDir "$work_dir/static"
npm --prefix "$project_dir/web-glass" ci --ignore-scripts
npm --prefix "$project_dir/web-glass" run build -- --outDir "$work_dir/static/glass"

"${CDT_BUILD_PYTHON:-python3.13}" -m venv "$work_dir/venv"
python="$work_dir/venv/bin/python"
"$python" -m pip install -r "$project_dir/requirements.txt" -r "$script_dir/requirements.txt"

CDT_BUILD_STATIC_DIR="$work_dir/static" PYINSTALLER_CONFIG_DIR="$work_dir/cache" \
  "$python" -m PyInstaller --distpath "$work_dir/dist" --workpath "$work_dir/build" \
  "$script_dir/cdt-management.spec"

bundle="$work_dir/dist/cdt-management"
install -m 0644 "$script_dir/cdt-management.service" "$project_dir/LICENSE" "$project_dir/NOTICE.md" "$bundle/"
staged_archive=$(mktemp "$output_dir/.$archive.XXXXXX")
tar -czf "$staged_archive" -C "$work_dir/dist" cdt-management
digest=$(sha256sum "$staged_archive")
printf '%s  %s\n' "${digest%% *}" "$archive" > "$staged_archive.sha256"
chmod 0644 "$staged_archive" "$staged_archive.sha256"
mv -f -- "$staged_archive" "$output_dir/$archive"
mv -f -- "$staged_archive.sha256" "$output_dir/$archive.sha256"
echo "已生成 $output_dir/$archive"
