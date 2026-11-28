#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# PVE + Windows 虚拟机大内存加速与全景监控系统 (pve-mem) 一键安装脚本
# 用法: 将整个 pve-windows-ramcache 文件夹上传至新 PVE 服务器后，运行:
#       bash install.sh
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== [1/6] 安装基础依赖 (vmtouch, python3) ==="
DEBIAN_FRONTEND=noninteractive apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq vmtouch python3

echo "=== [2/6] 部署宿主机内核缓存参数 (/etc/sysctl.d/99-pve-ramcache.conf) ==="
cp -f "$SCRIPT_DIR/etc/sysctl.d/99-pve-ramcache.conf" /etc/sysctl.d/99-pve-ramcache.conf
sysctl --system >/dev/null

echo "=== [3/6] 开启根分区 noatime 挂载与 GRUB mitigations=off ==="
if ! grep -q "noatime" /etc/fstab; then
    cp -n /etc/fstab /etc/fstab.bak || true
    sed -i 's/\(ext4[[:space:]]*defaults\)\([[:space:]]\)/\1,noatime\2/' /etc/fstab
fi
mount -o remount,noatime / || true

if [ -f /etc/default/grub ] && ! grep -q "mitigations=off" /etc/default/grub; then
    cp -n /etc/default/grub /etc/default/grub.bak || true
    sed -i 's/GRUB_CMDLINE_LINUX="/GRUB_CMDLINE_LINUX="mitigations=off /' /etc/default/grub
    update-grub || true
fi

echo "=== [4/6] 部署智能稀疏预热与关机秒清零引擎 ==="
cp -f "$SCRIPT_DIR/usr/local/sbin/pve-vm-ramcache-prewarm.sh" /usr/local/sbin/pve-vm-ramcache-prewarm.sh
chmod +x /usr/local/sbin/pve-vm-ramcache-prewarm.sh

echo "=== [5/6] 部署 /opt/pve-monitor 看板、配置体检修复与 Telegram 报警系统 ==="
mkdir -p /opt/pve-monitor
cp -f "$SCRIPT_DIR/opt/pve-monitor/pve_monitor.py" /opt/pve-monitor/pve_monitor.py
cp -f "$SCRIPT_DIR/README.md" /opt/pve-monitor/README.md
chmod +x /opt/pve-monitor/pve_monitor.py
if [ ! -f /opt/pve-monitor/config.env ]; then
    cp -f "$SCRIPT_DIR/opt/pve-monitor/config.env" /opt/pve-monitor/config.env
    chmod 600 /opt/pve-monitor/config.env
fi
ln -sf /opt/pve-monitor/pve_monitor.py /usr/local/bin/pve-mem

echo "=== [6/6] 注册并启动 Systemd 监控与定时任务 ==="
cp -f "$SCRIPT_DIR/etc/systemd/system/"pve-* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now pve-vm-ramcache.timer pve-vm-ramcache.path pve-monitor-alert.timer pve-monitor-daily.timer
systemctl start pve-vm-ramcache.service || true

echo ""
echo "✅ 部署完成！你现在可以运行以下命令："
echo "   • 查看实时看板与配置体检 : pve-mem"
echo "   • 一键修复 Windows 配置  : pve-mem --fix"
echo "   • 修改服务器名与 TG 配置 : nano /opt/pve-monitor/config.env"
echo "   • 测试发送 Telegram 报表 : pve-mem --test-tg"
