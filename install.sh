#!/usr/bin/env bash
# 安装或升级 Linux amd64 原生版。可通过 PORT 和 DIR 设置端口和数据目录。
set -euo pipefail

service=cdt-management
install_dir=/opt/cdt-management
unit_file=/etc/systemd/system/cdt-management.service
env_file=/etc/cdt-management.env
default_data=/var/lib/cdt-management
archive=cdt-management-linux-amd64.tar.gz
release=https://github.com/uyo8os/cdt-management/releases/latest/download
port="${PORT:-}"
data_dir="${DIR:-}"

die() { printf '错误：%s\n' "$*" >&2; exit 1; }

[[ ${UNINSTALL:-0} == 0 ]] ||
  die "请使用卸载脚本 https://raw.githubusercontent.com/uyo8os/cdt-management/main/uninstall.sh"
[[ $(id -u) == 0 ]] || die "请使用 sudo bash 运行安装脚本"
[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || die "需要 Linux amd64"
[[ -d /run/systemd/system ]] || die "一键安装需要正在运行的 systemd，可改用发布包直接启动"
umask 022
if [[ ! $(getconf GNU_LIBC_VERSION 2>/dev/null) =~ ^glibc[[:space:]]([0-9]+)\.([0-9]+)$ ]] ||
    (( BASH_REMATCH[1] < 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] < 35) )); then
  die "发布包需要 glibc 2.35 或更新版本"
fi
if [[ -n "$port" ]]; then
  if [[ ! "$port" =~ ^[0-9]{1,5}$ ]] || (( 10#$port < 1 || 10#$port > 65535 )); then
    die "PORT 必须是 1 到 65535 的整数"
  fi
fi
if [[ -n "$data_dir" ]]; then
  [[ "$data_dir" == /* && ! "$data_dir" =~ [[:cntrl:]] ]] || die "DIR 必须是绝对路径"
  data_dir=$(realpath -m -- "$data_dir")
  case "$data_dir" in
    /|"$install_dir"|"$install_dir/"*) die "DIR 必须是程序目录外的数据目录" ;;
  esac
fi

mkdir -p -- /opt /run/lock
exec 9>/run/lock/cdt-management-install.lock
flock -x 9
[[ ! -L "$install_dir" && ( ! -e "$install_dir" || -d "$install_dir" ) ]] ||
  die "$install_dir 已存在且不是普通目录"
[[ ! -e "$install_dir/data" && ! -L "$install_dir/data" ]] ||
  die "程序目录含 data，请先将数据迁到独立目录再安装"

work=$(mktemp -d /opt/.cdt-management.XXXXXXXX)
applying=0
new_installed=0
was_active=0
was_enabled=0
config_changed=0

restore_file() {
  local backup=$1 target=$2
  if [[ -e "$backup" || -L "$backup" ]]; then
    cp -aT -- "$backup" "$target"
  else
    rm -f -- "$target"
  fi
}

rollback() {
  if [[ -e "$unit_file" ]]; then
    systemctl stop "$service" || return 1
  fi
  if (( new_installed )); then
    mv -T -- "$install_dir" "$work/failed" || return 1
  fi
  if [[ -d "$work/previous" ]]; then
    mv -T -- "$work/previous" "$install_dir" || return 1
  fi
  if (( ! was_enabled )); then
    systemctl disable "$service" >/dev/null 2>&1 || true
  fi
  restore_file "$work/unit.before" "$unit_file" || return 1
  if (( config_changed )); then
    restore_file "$work/env.before" "$env_file" || return 1
  fi
  systemctl daemon-reload || return 1
  if (( was_active )); then
    systemctl start "$service" || return 1
  fi
}

cleanup() {
  local result=$?
  if (( result != 0 && applying )); then
    if ! rollback; then
      printf '恢复旧程序或服务失败，临时文件已保留在 %s。\n' "$work" >&2
      return "$result"
    fi
    printf '启动失败，已恢复原程序文件和配置。可用 journalctl -u %s 查看日志。\n' "$service" >&2
  fi
  rm -rf -- "$work"
  return "$result"
}
trap cleanup EXIT

download() {
  curl --fail --silent --show-error --location --retry 2 --connect-timeout 10 --max-time 300 \
    "$release/$1" -o "$2"
}

download "$archive.sha256" "$work/checksum"
read -r expected filename < "$work/checksum"
[[ "$expected" =~ ^[0-9a-f]{64}$ && "$filename" == "$archive" ]] || die "发布包校验文件无效"

if [[ "${FORCE:-0}" != 1 && -z "$port" && -z "$data_dir" && -x "$install_dir/cdt-management" &&
      -f "$install_dir/.release-sha256" && $(cat -- "$install_dir/.release-sha256") == "$expected" ]]; then
  systemctl enable --now "$service"
  printf '已是最新版本，服务 %s 已启动。\n' "$service"
  exit 0
fi

download "$archive" "$work/$archive"
digest=$(sha256sum "$work/$archive")
[[ "${digest%% *}" == "$expected" ]] || die "发布包 SHA-256 校验失败，请重试"
tar --no-same-owner --no-same-permissions -xzf "$work/$archive" -C "$work"
bundle="$work/cdt-management"
[[ -x "$bundle/cdt-management" && -d "$bundle/_internal" && -f "$bundle/$service.service" ]] ||
  die "发布包缺少可执行文件、运行库或服务文件"
printf '%s\n' "$expected" > "$bundle/.release-sha256"

if ! id "$service" >/dev/null 2>&1; then
  useradd --system --user-group --home-dir "$default_data" --shell /usr/sbin/nologin "$service"
fi
if [[ -n "$data_dir" && "$data_dir" != "$default_data" ]]; then
  if [[ ! -e "$data_dir" ]]; then
    install -d -m 0750 -o "$service" -g "$service" -- "$data_dir"
  fi
  if [[ ! -d "$data_dir" ]] || ! runuser -u "$service" -- test -w "$data_dir"; then
    die "数据目录 $data_dir 需要允许 $service 用户读写"
  fi
fi

if [[ -f "$unit_file" ]]; then
  cp -aT -- "$unit_file" "$work/unit.before"
fi
if [[ -n "$port" || -n "$data_dir" ]]; then
  config_changed=1
  touch "$work/env.after"
  if [[ -f "$env_file" ]]; then
    cp -aT -- "$env_file" "$work/env.before"
    awk -v port="$port" -v dir="${data_dir:+1}" '
      port != "" && /^[[:space:]]*CDT_LISTEN_PORT[[:space:]]*=/ { next }
      dir != "" && /^[[:space:]]*CDT_DATA_DIR[[:space:]]*=/ { next }
      { print }
    ' "$env_file" > "$work/env.after"
  fi
  if [[ -n "$port" ]]; then
    printf 'CDT_LISTEN_PORT=%s\n' "$port" >> "$work/env.after"
  fi
  if [[ -n "$data_dir" ]]; then
    escaped="${data_dir//\\/\\\\}"
    escaped="${escaped//\"/\\\"}"
    printf 'CDT_DATA_DIR="%s"\n' "$escaped" >> "$work/env.after"
  fi
fi
if systemctl is-enabled --quiet "$service"; then
  was_enabled=1
fi
if systemctl is-active --quiet "$service"; then
  was_active=1
fi
if (( was_active )) || [[ -e "$unit_file" ]]; then
  systemctl stop "$service"
fi
applying=1
if [[ -d "$install_dir" ]]; then
  mv -T -- "$install_dir" "$work/previous"
fi
mv -T -- "$bundle" "$install_dir"
new_installed=1
install -m 0644 -- "$install_dir/$service.service" "$unit_file"
if (( config_changed )); then
  install -m 0600 -- "$work/env.after" "$env_file"
fi
systemctl daemon-reload
systemctl start "$service"
systemctl enable "$service"
printf '安装完成，服务 %s 已启动。默认端口 8282，端口覆盖见 %s。\n' "$service" "$env_file"
