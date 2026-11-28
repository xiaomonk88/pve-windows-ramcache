#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# PVE + Windows 虚拟机大内存加速与全景监控系统 一键停用与回滚脚本
# ==============================================================================

echo "=== 1. 停止并禁用所有定时任务与实时监控器 ==="
systemctl disable --now pve-vm-ramcache.timer pve-vm-ramcache.path pve-monitor-alert.timer pve-monitor-daily.timer 2>/dev/null || true

echo "=== 2. 释放当前驻留的虚拟磁盘缓存 ==="
/usr/bin/vmtouch -e -q /var/lib/vz/images/*/* 2>/dev/null || true

echo "=== 3. 移除自定义内核缓存参数 ==="
rm -f /etc/sysctl.d/99-pve-ramcache.conf
sysctl --system >/dev/null

echo "✅ 已停用预热与监控定时服务，并恢复默认内核缓存参数。"
