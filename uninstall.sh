#!/usr/bin/env bash
# 卸载 systemd 安装。PURGE=1 同时删除默认数据目录和环境文件。
set -euo pipefail

service=cdt-management
install_dir=/opt/cdt-management
unit_file=/etc/systemd/system/cdt-management.service

die() { printf '错误：%s\n' "$*" >&2; exit 1; }

[[ $(uname -s) == Linux && $(id -u) == 0 ]] || die "请在 Linux 上使用 sudo bash 运行卸载脚本"
[[ ${PURGE:-0} == 0 || ${PURGE:-0} == 1 ]] || die "PURGE 只接受 0 或 1"
[[ -d /run/systemd/system ]] || die "卸载服务需要正在运行的 systemd"

mkdir -p -- /run/lock
exec 9>/run/lock/cdt-management-install.lock
flock -x 9
[[ ! -L "$install_dir" && ( ! -e "$install_dir" || -x "$install_dir/cdt-management" ) ]] ||
  die "$install_dir 不是可以识别的 CDT-Management 程序目录"
[[ ! -e "$install_dir/data" && ! -L "$install_dir/data" ]] ||
  die "程序目录含 data，请先备份并移出该目录再卸载"

if [[ -e "$unit_file" || -L "$unit_file" ]]; then
  systemctl disable --now "$service"
  rm -f -- "$unit_file"
elif systemctl is-active --quiet "$service"; then
  systemctl stop "$service"
fi
rm -rf -- "$install_dir"
systemctl daemon-reload

if [[ ${PURGE:-0} == 1 ]]; then
  rm -rf -- /var/lib/cdt-management
  rm -f -- /etc/cdt-management.env
  printf '%s\n' '已卸载程序，已清理默认数据目录和环境配置。'
else
  printf '%s\n' '已卸载程序，数据和环境配置已保留。'
fi
