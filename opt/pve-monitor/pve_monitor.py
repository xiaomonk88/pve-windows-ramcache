#!/usr/bin/env python3
import os
import sys
import re
import glob
import json
import time
import socket
import subprocess
import urllib.request
import urllib.parse
import unicodedata

BASE_DIR = "/opt/pve-monitor"
CONFIG_PATH = os.path.join(BASE_DIR, "config.env")
STATE_PATH = os.path.join(BASE_DIR, ".alert_state.json")
IMAGES_BASE = "/var/lib/vz/images"

ANSI_RE = re.compile(r'\033\[[0-9;]*m')

def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()

def disp_width(s):
    clean = ANSI_RE.sub('', str(s))
    w = 0
    for ch in clean:
        if ord(ch) in (0xFE0F, 0xFE0E, 0x200D):
            continue
        eaw = unicodedata.east_asian_width(ch)
        if eaw in ('W', 'F') or ord(ch) >= 0x1F300:
            w += 2
        else:
            w += 1
    return w

def pad_l(s, width):
    s = str(s)
    pad = max(0, width - disp_width(s))
    return s + (' ' * pad)

def pad_r(s, width):
    s = str(s)
    pad = max(0, width - disp_width(s))
    return (' ' * pad) + s

def load_config():
    cfg = {
        "SERVER_NAME": "",
        "TG_ENABLED": "1",
        "TG_DAILY_ENABLED": "1",
        "TG_BOT_TOKEN": "",
        "TG_CHAT_ID": "",
        "ALERT_MAX_USED_PERCENT": "85",
        "ALERT_MIN_AVAILABLE_GB": "12",
        "ALERT_MAX_SWAP_MB": "200",
        "ALERT_CHECK_RAID": "1",
        "ALERT_COOLDOWN_MINUTES": "60",
        "FORCE_ENABLE_VMIDS": "",
        "FORCE_DISABLE_VMIDS": "",
    }
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                cfg[k] = v
    if not cfg.get("SERVER_NAME"):
        cfg["SERVER_NAME"] = socket.gethostname()
    return cfg

def update_config_kv(updates_dict):
    """Update one or more key=value pairs in /opt/pve-monitor/config.env preserving comments."""
    lines = []
    found_keys = set()
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                matched = False
                if s and not s.startswith("#") and "=" in s:
                    k = s.split("=", 1)[0].strip()
                    if k in updates_dict:
                        val = str(updates_dict[k])
                        # Quote string fields
                        if k in ("SERVER_NAME", "TG_BOT_TOKEN", "TG_CHAT_ID", "FORCE_ENABLE_VMIDS", "FORCE_DISABLE_VMIDS"):
                            lines.append(f'{k}="{val}"\n')
                        else:
                            lines.append(f'{k}={val}\n')
                        found_keys.add(k)
                        matched = True
                if not matched:
                    lines.append(line)
    for k, val in updates_dict.items():
        if k not in found_keys:
            if k in ("SERVER_NAME", "TG_BOT_TOKEN", "TG_CHAT_ID", "FORCE_ENABLE_VMIDS", "FORCE_DISABLE_VMIDS"):
                lines.append(f'{k}="{val}"\n')
            else:
                lines.append(f'{k}={val}\n')
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)

def parse_id_set(val):
    return {x.strip() for x in str(val or "").split(",") if x.strip()}

def save_accel_lists(force_en_set, force_dis_set):
    en_str = ",".join(sorted(force_en_set, key=lambda x: int(x) if x.isdigit() else x))
    dis_str = ",".join(sorted(force_dis_set, key=lambda x: int(x) if x.isdigit() else x))
    update_config_kv({
        "FORCE_ENABLE_VMIDS": en_str,
        "FORCE_DISABLE_VMIDS": dis_str,
    })

def get_vm_accel_state(vmid, is_windows, cfg):
    force_en = parse_id_set(cfg.get("FORCE_ENABLE_VMIDS", ""))
    force_dis = parse_id_set(cfg.get("FORCE_DISABLE_VMIDS", ""))
    vmid_s = str(vmid)
    if vmid_s in force_dis:
        return False, "🚫手动关闭"
    if vmid_s in force_en:
        return True, "🚀手动开启"
    if is_windows:
        return True, "🚀开启(默认)"
    return False, "⚪关闭(默认)"

def get_host_mem():
    mem = {}
    with open("/proc/meminfo", "r") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2:
                mem[parts[0].rstrip(":")] = int(parts[1]) # in kB
    total_gb = mem.get("MemTotal", 0) / (1024 * 1024)
    free_gb = mem.get("MemFree", 0) / (1024 * 1024)
    avail_gb = mem.get("MemAvailable", 0) / (1024 * 1024)
    buffers_gb = mem.get("Buffers", 0) / (1024 * 1024)
    cached_gb = (mem.get("Cached", 0) + mem.get("SReclaimable", 0)) / (1024 * 1024)
    pagecache_gb = buffers_gb + cached_gb
    used_hard_gb = max(0.0, total_gb - free_gb - pagecache_gb)
    used_hard_pct = (used_hard_gb / total_gb * 100.0) if total_gb > 0 else 0.0
    swap_total_mb = mem.get("SwapTotal", 0) / 1024.0
    swap_free_mb = mem.get("SwapFree", 0) / 1024.0
    swap_used_mb = max(0.0, swap_total_mb - swap_free_mb)
    return {
        "total_gb": total_gb,
        "used_hard_gb": used_hard_gb,
        "used_hard_pct": used_hard_pct,
        "pagecache_gb": pagecache_gb,
        "free_gb": free_gb,
        "avail_gb": avail_gb,
        "swap_total_mb": swap_total_mb,
        "swap_used_mb": swap_used_mb,
    }

def check_raid_health():
    issues = []
    if not os.path.exists("/proc/mdstat"):
        return True, "无软RAID"
    with open("/proc/mdstat", "r") as f:
        content = f.read()
    blocks = content.split("\n\n")
    arrays = []
    for b in blocks:
        m = re.search(r"^(md\d+)\s*:\s*active\s+(\S+)", b, re.M)
        if m:
            md_name = m.group(1)
            m_u = re.search(r"\[([U_]+)\]", b)
            u_str = m_u.group(1) if m_u else "??"
            arrays.append(f"{md_name}[{u_str}]")
            if "_" in u_str:
                issues.append(f"{md_name} 阵列降级异常: [{u_str}]")
    if issues:
        return False, "; ".join(issues)
    return True, " ".join(arrays) if arrays else "正常"

def count_resident_pages(path):
    """Call vmtouch to accurately get resident pages in Page Cache."""
    try:
        out = subprocess.check_output(["/usr/bin/vmtouch", path], stderr=subprocess.DEVNULL, text=True)
        m = re.search(r"Resident Pages:\s*(\d+)/(\d+)", out)
        if m:
            pages = int(m.group(1))
            return pages * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        pass
    return 0

def audit_vm_config(conf_text, accel_enabled):
    active_lines = []
    for line in conf_text.splitlines():
        if line.strip().startswith("["):
            break
        active_lines.append(line)
    active_conf = "\n".join(active_lines)

    m_cores = re.search(r"^cores:\s*(\d+)", active_conf, re.M)
    cores = int(m_cores.group(1)) if m_cores else 4

    missing = []
    fixes = {}

    if not accel_enabled:
        return missing, fixes, cores

    m_cpu = re.search(r"^cpu:\s*(.+)$", active_conf, re.M)
    cpu_val = m_cpu.group(1).strip() if m_cpu else ""
    if not cpu_val.startswith("host"):
        missing.append(f"cpu=host(当前:{cpu_val or '默认'})")
        fixes["cpu"] = "host"

    m_scsihw = re.search(r"^scsihw:\s*(\S+)", active_conf, re.M)
    scsihw_val = m_scsihw.group(1).strip() if m_scsihw else ""
    if scsihw_val != "virtio-scsi-single":
        missing.append("scsihw=virtio-scsi-single")
        fixes["scsihw"] = "virtio-scsi-single"

    for m_disk in re.finditer(r"^(scsi\d+):\s*(.+)$", active_conf, re.M):
        d_key = m_disk.group(1)
        d_val = m_disk.group(2).strip()
        if "media=cdrom" in d_val:
            continue
        parts = [p.strip() for p in d_val.split(",")]
        kv = {}
        vol = parts[0]
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                kv[k.strip()] = v.strip()
        disk_missing = []
        changed = False
        if kv.get("cache") != "writeback":
            disk_missing.append("cache=writeback")
            kv["cache"] = "writeback"
            changed = True
        if kv.get("ssd") != "1":
            disk_missing.append("ssd=1")
            kv["ssd"] = "1"
            changed = True
        if kv.get("iothread") != "1":
            disk_missing.append("iothread=1")
            kv["iothread"] = "1"
            changed = True
        if kv.get("discard") != "on":
            disk_missing.append("discard=on")
            kv["discard"] = "on"
            changed = True
        if changed:
            missing.append(f"{d_key}缺({','.join(disk_missing)})")
            new_opts = ",".join(f"{k}={v}" for k, v in kv.items())
            fixes[d_key] = f"{vol},{new_opts}"

    for m_net in re.finditer(r"^(net\d+):\s*(.+)$", active_conf, re.M):
        n_key = m_net.group(1)
        n_val = m_net.group(2).strip()
        if "virtio=" not in n_val:
            continue
        parts = [p.strip() for p in n_val.split(",")]
        kv = {}
        first_part = parts[0]
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                kv[k.strip()] = v.strip()
        target_q = str(cores)
        if kv.get("queues") != target_q:
            missing.append(f"{n_key}缺(queues={target_q})")
            kv["queues"] = target_q
            new_opts = ",".join(f"{k}={v}" for k, v in kv.items())
            fixes[n_key] = f"{first_part},{new_opts}"

    return missing, fixes, cores

def apply_vm_fixes(vm):
    vmid = vm["vmid"]
    name = vm["name"]
    fixes = vm["fixes"]
    if not fixes:
        print(f"  ✅ 虚拟机 {vmid} ({name}) 所有加速项已全部到位，无需修改！")
        return True

    print(f"\n  🔧 正在为虚拟机 {vmid} ({name}) 一键应用满血优化配置...")
    cmd = ["/usr/sbin/qm", "set", str(vmid)]
    for k, v in fixes.items():
        cmd.extend([f"--{k}", v])
        print(f"     -> 设置 --{k} {v}")
    try:
        subprocess.run(cmd, check=True)
        if vm["running"]:
            print(f"  ✅ 修改成功！(注: 虚拟机 {vmid} 当前正在运行，部分硬件项将在下次关机再开机后完全生效)")
        else:
            print(f"  ✅ 修改成功！虚拟机 {vmid} 下次开机即可 100% 满血生效！")
        return True
    except Exception as e:
        print(f"  ❌ 修改失败: {e}")
        return False

def toggle_vm_accel(cfg, vm, force_state=None):
    """Toggle or set RAM cache acceleration on/off for a specific VM."""
    vmid = str(vm["vmid"])
    is_win = vm["is_windows"]
    force_en = parse_id_set(cfg.get("FORCE_ENABLE_VMIDS", ""))
    force_dis = parse_id_set(cfg.get("FORCE_DISABLE_VMIDS", ""))

    new_state = (not vm["accel_enabled"]) if force_state is None else bool(force_state)

    if new_state:
        force_dis.discard(vmid)
        if not is_win:
            force_en.add(vmid)
        else:
            force_en.discard(vmid)
        save_accel_lists(force_en, force_dis)
        print(f"\n  🚀 已为虚拟机 {vmid} ({vm['name']}) 【开启】内存加速！")
        cfg_new = load_config()
        refreshed = [x for x in get_vms_info(cfg_new) if x["vmid"] == vmid]
        if refreshed and refreshed[0]["fixes"]:
            apply_vm_fixes(refreshed[0])
        if vm["running"]:
            print(f"  ⏳ 虚拟机 {vmid} 当前正在运行，正在后台将其磁盘吸进宿主机内存...")
        subprocess.run(["/usr/bin/systemctl", "start", "pve-vm-ramcache.service"], check=False)
    else:
        force_en.discard(vmid)
        if is_win:
            force_dis.add(vmid)
        else:
            force_dis.discard(vmid)
        save_accel_lists(force_en, force_dis)
        print(f"\n  🚫 已为虚拟机 {vmid} ({vm['name']}) 【关闭】内存加速，正在立即清零释放其驻留的宿主机加速内存...")
        subprocess.run(["/usr/bin/systemctl", "start", "pve-vm-ramcache.service"], check=False)
        print(f"  ✅ 虚拟机 {vmid} 的加速内存已 100% 清零退还宿主机！")

def get_vms_info(cfg=None):
    if cfg is None:
        cfg = load_config()
    vms = []
    for conf_path in sorted(glob.glob("/etc/pve/qemu-server/*.conf")):
        vmid = os.path.basename(conf_path).split(".")[0]
        if not vmid.isdigit():
            continue
        with open(conf_path, "r") as f:
            conf_text = f.read()
        is_template = bool(re.search(r"^template:\s*1", conf_text, re.M))
        m_name = re.search(r"^name:\s*(\S+)", conf_text, re.M)
        name = m_name.group(1) if m_name else f"vm-{vmid}"
        m_mem = re.search(r"^memory:\s*(\d+)", conf_text, re.M)
        alloc_gb = (int(m_mem.group(1)) / 1024.0) if m_mem else 0.0
        m_os = re.search(r"^ostype:\s*(\S+)", conf_text, re.M)
        ostype_raw = m_os.group(1).lower() if m_os else "other"
        is_windows = ostype_raw.startswith(("win", "w2k", "wxp", "wvista"))
        os_label = "Windows" if is_windows else "Linux"
        if is_template:
            os_label = "Template"

        accel_enabled, accel_label = (False, "-") if is_template else get_vm_accel_state(vmid, is_windows, cfg)

        pid_file = f"/var/run/qemu-server/{vmid}.pid"
        running = False
        rss_gb = 0.0
        if os.path.exists(pid_file):
            try:
                with open(pid_file, "r") as pf:
                    pid = int(pf.read().strip())
                status_file = f"/proc/{pid}/status"
                if os.path.exists(status_file):
                    running = True
                    with open(status_file, "r") as sf:
                        for line in sf:
                            if line.startswith("VmRSS:"):
                                rss_kb = int(line.split()[1])
                                rss_gb = rss_kb / (1024.0 * 1024.0)
                                break
            except Exception:
                pass

        disks = []
        disk_actual_gb = 0.0
        disk_res_gb = 0.0
        vm_dir = os.path.join(IMAGES_BASE, vmid)
        if os.path.isdir(vm_dir):
            for img in sorted(glob.glob(os.path.join(vm_dir, "*"))):
                if not os.path.isfile(img) or "cloudinit" in os.path.basename(img):
                    continue
                st = os.stat(img)
                actual_bytes = st.st_blocks * 512
                actual_gb = actual_bytes / (1024.0 ** 3)
                if actual_gb < 0.05:
                    continue
                res_bytes = count_resident_pages(img) if accel_enabled else 0
                res_gb = res_bytes / (1024.0 ** 3)
                hit_pct = min(100.0, (res_gb / actual_gb * 100.0)) if actual_gb > 0 else 0.0
                disk_actual_gb += actual_gb
                disk_res_gb += res_gb
                disks.append({
                    "file": os.path.basename(img),
                    "actual_gb": actual_gb,
                    "res_gb": res_gb,
                    "hit_pct": hit_pct,
                })

        hit_pct_total = min(100.0, (disk_res_gb / disk_actual_gb * 100.0)) if (accel_enabled and disk_actual_gb > 0) else 0.0
        total_used_gb = rss_gb + (disk_res_gb if accel_enabled else 0.0)
        missing, fixes, cores = audit_vm_config(conf_text, accel_enabled) if (accel_enabled and not is_template) else ([], {}, 0)

        vms.append({
            "vmid": vmid,
            "name": name,
            "os_label": os_label,
            "is_windows": is_windows,
            "is_template": is_template,
            "accel_enabled": accel_enabled,
            "accel_label": accel_label,
            "alloc_gb": alloc_gb,
            "rss_gb": rss_gb,
            "disk_actual_gb": disk_actual_gb,
            "disk_res_gb": disk_res_gb,
            "hit_pct": hit_pct_total,
            "total_used_gb": total_used_gb,
            "running": running,
            "disks": disks,
            "missing": missing,
            "fixes": fixes,
            "cores": cores,
        })
    vms.sort(key=lambda x: (0 if x["running"] else 1, 0 if x["accel_enabled"] else 1, int(x["vmid"])))
    return vms

def render_dashboard(cfg, color=True):
    # ==========================================================================
    # 【看板文字自定义区】如果你想修改看板上的任何标题或提示文字，直接改下面的中文即可
    # 文件路径: /opt/pve-monitor/pve_monitor.py
    # ==========================================================================
    C_RESET = "\033[0m" if color else ""
    C_BOLD = "\033[1m" if color else ""
    C_GREEN = "\033[32m" if color else ""
    C_CYAN = "\033[36m" if color else ""
    C_YELLOW = "\033[33m" if color else ""
    C_RED = "\033[31m" if color else ""
    C_GRAY = "\033[90m" if color else ""

    server_name = cfg.get("SERVER_NAME") or socket.gethostname()
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    hm = get_host_mem()
    raid_ok, raid_str = check_raid_health()
    vms = get_vms_info(cfg)

    running_vms = [v for v in vms if v["running"]]
    sum_alloc_running = sum(v["alloc_gb"] for v in running_vms)
    sum_rss = sum(v["rss_gb"] for v in vms)
    sum_win_cache = sum(v["disk_res_gb"] for v in vms if v["accel_enabled"])
    host_total_used = hm["used_hard_gb"] + hm["pagecache_gb"]

    tg_on = cfg.get("TG_ENABLED", "1") == "1" and bool(cfg.get("TG_BOT_TOKEN")) and bool(cfg.get("TG_CHAT_ID"))
    tg_str = f"{C_GREEN}开启{C_RESET}" if tg_on else f"{C_GRAY}未开启{C_RESET}"

    lines = []
    lines.append(f"{C_CYAN}{'='*122}{C_RESET}")
    lines.append(f"{C_BOLD}  服务器: {server_name}{C_RESET}   |   时间: {now_str}   |   RAID1: {C_GREEN if raid_ok else C_RED}{raid_str}{C_RESET}   |   Swap: {hm['swap_used_mb']:.1f}/{hm['swap_total_mb']:.0f} MB   |   TG通知: {tg_str}")
    lines.append(f"{C_CYAN}{'='*122}{C_RESET}")

    # 1. 虚拟机列表
    lines.append(f"{C_BOLD}【1. 虚拟机状态与内存明细】{C_RESET}")
    header = (
        "  "
        + pad_l("VMID", 7)
        + pad_l("虚拟机名称", 25)
        + pad_l("类型", 9)
        + pad_l("状态", 10)
        + pad_l("加速开关", 14)
        + pad_r("分配内存", 9) + "  "
        + pad_r("实占内存", 9) + "  "
        + pad_r("磁盘大小", 9) + "  "
        + pad_r("驻留加速", 15) + "  "
        + pad_r("实际总用", 9)
    )
    lines.append(header)
    lines.append(f"  {'-'*120}")

    for v in vms:
        c_val = f"{v['disk_actual_gb']:.1f} GB"
        alloc_val = f"{v['alloc_gb']:.1f} GB"
        if v["running"]:
            rss_val = f"{v['rss_gb']:.1f} GB"
            st_col = pad_l(f"{C_GREEN}🟢运行中{C_RESET}", 10)
            sw_color = C_CYAN if v["accel_enabled"] else C_GRAY
            sw_col = f"{sw_color}{pad_l(v['accel_label'], 14)}{C_RESET}"
            if v["accel_enabled"]:
                res_raw = f"{v['disk_res_gb']:.1f} GB ({v['hit_pct']:3.0f}%)"
                res_col = f"{C_CYAN}{pad_r(res_raw, 15)}{C_RESET}"
            else:
                res_col = f"{C_GRAY}{pad_r('-', 15)}{C_RESET}"
            tot_raw = f"{v['total_used_gb']:.1f} GB"
            tot_col = f"{C_YELLOW}{C_BOLD}{pad_r(tot_raw, 9)}{C_RESET}"
            row = (
                "  "
                + pad_l(v["vmid"], 7)
                + pad_l(v["name"][:23], 25)
                + pad_l(v["os_label"], 9)
                + st_col
                + sw_col
                + pad_r(alloc_val, 9) + "  "
                + pad_r(rss_val, 9) + "  "
                + pad_r(c_val, 9) + "  "
                + res_col + "  "
                + tot_col
            )
            lines.append(row)
        else:
            res_raw = "0.0 GB (  0%)" if v["accel_enabled"] else "-"
            row_inner = (
                pad_l(v["vmid"], 7)
                + pad_l(v["name"][:23], 25)
                + pad_l(v["os_label"], 9)
                + pad_l("⚪已关机", 10)
                + pad_l(v["accel_label"], 14)
                + pad_r(alloc_val, 9) + "  "
                + pad_r("0.0 GB", 9) + "  "
                + pad_r(c_val, 9) + "  "
                + pad_r(res_raw, 15) + "  "
                + pad_r("0.0 GB", 9)
            )
            lines.append(f"  {C_GRAY}{row_inner}{C_RESET}")

    lines.append(f"  {'-'*120}")
    sum_alloc_all = sum(v["alloc_gb"] for v in vms)
    sum_disk_all = sum(v["disk_actual_gb"] for v in vms)
    sum_total_used = sum(v["total_used_gb"] for v in vms)
    total_row = (
        "  "
        + pad_l(f"{C_BOLD}合计{C_RESET}", 7)
        + pad_l(f"{C_BOLD}运行 {len(running_vms)} 台 / 共 {len(vms)} 台{C_RESET}", 25)
        + pad_l(f"设定{sum_alloc_all:.0f}G", 9)
        + pad_l("", 10)
        + pad_l("", 14)
        + f"{C_BOLD}{pad_r(f'{sum_alloc_running:.1f} GB', 9)}{C_RESET}" + "  "
        + f"{C_BOLD}{pad_r(f'{sum_rss:.1f} GB', 9)}{C_RESET}" + "  "
        + pad_r(f"{sum_disk_all:.1f} GB", 9) + "  "
        + f"{C_CYAN}{C_BOLD}{pad_r(f'{sum_win_cache:.1f} GB', 15)}{C_RESET}" + "  "
        + f"{C_YELLOW}{C_BOLD}{pad_r(f'{sum_total_used:.1f} GB', 9)}{C_RESET}"
    )
    lines.append(total_row)
    lines.append(f"  {'-'*120}")
    lines.append("")

    # 2. 宿主机内存汇总
    avail_color = C_GREEN if hm["avail_gb"] >= 16 else (C_YELLOW if hm["avail_gb"] >= 10 else C_RED)
    lines.append(f"{C_BOLD}【2. 宿主机内存汇总】{C_RESET}")
    lines.append(
        f"  • 总内存: {C_BOLD}{hm['total_gb']:.1f} GB{C_RESET}   |   "
        f"运行中分配: {C_BOLD}{sum_alloc_running:.1f} GB{C_RESET}   |   "
        f"实际总占用: {C_YELLOW}{C_BOLD}{host_total_used:.1f} GB{C_RESET} (硬占用 {hm['used_hard_gb']:.1f}G [{hm['used_hard_pct']:.0f}%] + 加速缓存 {hm['pagecache_gb']:.1f}G)"
    )
    lines.append(
        f"  • 剩余空闲: {C_GREEN}{C_BOLD}{hm['free_gb']:.1f} GB{C_RESET}   |   "
        f"真实可用余量: {avail_color}{C_BOLD}{hm['avail_gb']:.1f} GB{C_RESET}"
    )
    lines.append("")

    # 3. 已开启加速的虚拟机配置检测
    accel_vms = [v for v in vms if v["accel_enabled"] and not v["is_template"]]
    lines.append(f"{C_BOLD}【3. 加速配置检测】{C_RESET}  (管理菜单: {C_GREEN}pve-mem --fix{C_RESET})")
    for v in accel_vms:
        st_txt = pad_l(f"{C_GREEN}🟢运行中{C_RESET}", 10) if v["running"] else pad_l(f"{C_GRAY}⚪已关机{C_RESET}", 10)
        if not v["missing"]:
            res_str = f"{C_GREEN}✅ 已到位{C_RESET}"
        else:
            res_str = f"{C_YELLOW}⚠️ 缺: {' | '.join(v['missing'])}{C_RESET}"
        lines.append("  " + pad_l(v["vmid"], 7) + pad_l(v["name"][:24], 26) + pad_l(v["os_label"], 9) + st_txt + res_str)
    lines.append("")

    # 4. 新建虚拟机配置备忘
    lines.append(f"{C_BOLD}【4. 加速虚拟机配置备忘】{C_RESET}")
    lines.append(f"  OS: {C_GREEN}Windows{C_RESET}  |  CPU: {C_GREEN}host{C_RESET}  |  控制器: {C_GREEN}VirtIO SCSI single{C_RESET}  |  硬盘: {C_GREEN}SCSI + Write back + SSD仿真 + 丢弃 + IO thread{C_RESET}  |  网卡: {C_GREEN}VirtIO (多队列=核数){C_RESET}")
    lines.append(f"{C_CYAN}{'='*122}{C_RESET}")
    return "\n".join(lines), hm, raid_ok, raid_str, vms, sum_win_cache

def tg_settings_submenu():
    C_RESET = "\033[0m"
    C_BOLD = "\033[1m"
    C_GREEN = "\033[32m"
    C_CYAN = "\033[36m"
    C_YELLOW = "\033[33m"
    C_GRAY = "\033[90m"

    while True:
        cfg = load_config()
        srv_name = cfg.get("SERVER_NAME", "")
        tg_en = cfg.get("TG_ENABLED", "1") == "1"
        daily_en = cfg.get("TG_DAILY_ENABLED", "1") == "1"
        token = cfg.get("TG_BOT_TOKEN", "")
        chat_id = cfg.get("TG_CHAT_ID", "")
        max_pct = cfg.get("ALERT_MAX_USED_PERCENT", "85")
        min_avail = cfg.get("ALERT_MIN_AVAILABLE_GB", "12")

        tok_disp = (token[:8] + "****..." + token[-4:]) if len(token) > 12 else (token or "未设置")
        tg_st = f"{C_GREEN}🟢 开启{C_RESET}" if tg_en else f"{C_GRAY}🚫 关闭{C_RESET}"
        daily_st = f"{C_GREEN}🟢 开启 (北京00:00){C_RESET}" if daily_en else f"{C_GRAY}🚫 关闭{C_RESET}"

        clear_screen()
        print(f"{C_CYAN}{'='*80}{C_RESET}")
        print(f"{C_BOLD}  【Telegram 通知与报警设置】{C_RESET}")
        print(f"  {'-'*76}")
        print(f"  [1] 服务器名称       : {C_BOLD}{srv_name}{C_RESET}")
        print(f"  [2] TG 通知总开关    : {tg_st}")
        print(f"  [3] TG Bot Token     : {tok_disp}")
        print(f"  [4] TG Chat ID       : {chat_id or '未设置'}")
        print(f"  [5] 每日00:00日报    : {daily_st}")
        print(f"  [6] 内存报警阈值(%)  : 硬内存占用 > {C_YELLOW}{max_pct}%{C_RESET} (或可用余量 < {min_avail}GB)")
        print(f"  [7] 发送测试消息     : 立即发一条 TG 测试报表")
        print(f"  {'-'*76}")
        print(f"  操作: [1-7] 修改/执行   [{C_CYAN}B/Q{C_RESET}] 返回上级菜单")
        print(f"{C_CYAN}{'='*80}{C_RESET}")

        try:
            c = input("👉 输入: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            break
        if not c or c.lower() in ("b", "q"):
            break
        elif c == "1":
            val = input(f"👉 输入新的服务器名称 (当前 {srv_name}): ").strip()
            if val:
                update_config_kv({"SERVER_NAME": val})
                print(f"  ✅ 服务器名称已更新为: {val}")
        elif c == "2":
            new_v = "0" if tg_en else "1"
            update_config_kv({"TG_ENABLED": new_v})
            print(f"  ✅ TG 通知总开关已设为: {'开启' if new_v == '1' else '关闭'}")
        elif c == "3":
            val = input("👉 粘贴新的 TG Bot Token: ").strip()
            if val:
                update_config_kv({"TG_BOT_TOKEN": val})
                print("  ✅ TG Bot Token 已保存！")
        elif c == "4":
            val = input("👉 输入新的 TG Chat ID: ").strip()
            if val:
                update_config_kv({"TG_CHAT_ID": val})
                print("  ✅ TG Chat ID 已保存！")
        elif c == "5":
            new_v = "0" if daily_en else "1"
            update_config_kv({"TG_DAILY_ENABLED": new_v})
            print(f"  ✅ 每日日报已设为: {'开启' if new_v == '1' else '关闭'}")
        elif c == "6":
            val = input(f"👉 输入报警触发的硬内存占用百分比 (10-99, 当前 {max_pct}%): ").strip().rstrip("%")
            if val.isdigit() and 10 <= int(val) <= 99:
                update_config_kv({"ALERT_MAX_USED_PERCENT": val})
                print(f"  ✅ 内存报警阈值已设为: > {val}%")
            else:
                print("  ❌ 请输入 10 到 99 之间的整数。")
        elif c == "7":
            cfg = load_config()
            msg = format_tg_report(cfg, "Telegram 连通性测试报表")
            ok, resp = send_telegram(cfg, msg, ignore_switch=True)
            if ok:
                print("  ✅ Telegram 测试消息发送成功！")
            else:
                print(f"  ❌ 发送失败: {resp}")

def interactive_fix_menu(cfg, target_arg=None):
    C_RESET = "\033[0m"
    C_BOLD = "\033[1m"
    C_GREEN = "\033[32m"
    C_CYAN = "\033[36m"
    C_YELLOW = "\033[33m"
    C_GRAY = "\033[90m"

    vms = [v for v in get_vms_info(cfg) if not v["is_template"]]

    if target_arg:
        if target_arg.lower() == "all":
            targets = [v for v in vms if v["accel_enabled"] and v["missing"]]
            if not targets:
                print(f"{C_GREEN}✅ 所有已开启加速的虚拟机均已满血设置到位，无需修复！{C_RESET}")
                return
            for v in targets:
                apply_vm_fixes(v)
            subprocess.run(["/usr/bin/systemctl", "start", "pve-vm-ramcache.service"], check=False)
            return
        else:
            matches = [v for v in vms if v["vmid"] == target_arg]
            if not matches:
                print(f"❌ 未找到 VMID={target_arg} 的虚拟机。")
                return
            apply_vm_fixes(matches[0])
            subprocess.run(["/usr/bin/systemctl", "start", "pve-vm-ramcache.service"], check=False)
            return

    while True:
        cfg = load_config()
        vms = [v for v in get_vms_info(cfg) if not v["is_template"]]
        tg_en = cfg.get("TG_ENABLED", "1") == "1" and bool(cfg.get("TG_BOT_TOKEN"))
        tg_badge = f"{C_GREEN}开启{C_RESET}" if tg_en else f"{C_GRAY}关闭{C_RESET}"
        max_pct = cfg.get("ALERT_MAX_USED_PERCENT", "85")

        clear_screen()
        print(f"{C_CYAN}{'='*94}{C_RESET}")
        print(f"{C_BOLD}  【加速开关与配置修复】{C_RESET}   (服务器: {cfg.get('SERVER_NAME')} | TG通知: {tg_badge} | 报警阈值: >{max_pct}%)")
        header = (
            "  "
            + pad_l("序号", 6)
            + pad_l("VMID", 8)
            + pad_l("虚拟机名称", 25)
            + pad_l("类型", 9)
            + pad_l("状态", 10)
            + pad_l("加速开关", 14)
            + "配置状态"
        )
        print(header)
        print(f"  {'-'*90}")
        for idx, v in enumerate(vms, 1):
            st_run = f"{C_GREEN}🟢运行中{C_RESET}" if v["running"] else f"{C_GRAY}⚪已关机{C_RESET}"
            sw_txt = f"{C_CYAN}{v['accel_label']}{C_RESET}" if v["accel_enabled"] else f"{C_GRAY}{v['accel_label']}{C_RESET}"
            if not v["accel_enabled"]:
                cfg_st = f"{C_GRAY}-{C_RESET}"
            elif not v["missing"]:
                cfg_st = f"{C_GREEN}✅ 已到位{C_RESET}"
            else:
                cfg_st = f"{C_YELLOW}⚠️ 缺: {' | '.join(v['missing'])}{C_RESET}"
            row = (
                "  "
                + pad_l(f"[{idx}]", 6)
                + pad_l(v["vmid"], 8)
                + pad_l(v["name"][:23], 25)
                + pad_l(v["os_label"], 9)
                + pad_l(st_run, 10)
                + pad_l(sw_txt, 14)
                + cfg_st
            )
            print(row)
        print(f"  {'-'*90}")
        print(f"  操作: [{C_GREEN}序号/VMID{C_RESET}] 开关加速  [{C_YELLOW}F+序号{C_RESET}] 修复单机  [{C_GREEN}A{C_RESET}] 全部修复  [{C_CYAN}T{C_RESET}] TG与报警设置  [{C_CYAN}Q{C_RESET}] 退出")
        print(f"{C_CYAN}{'='*94}{C_RESET}")

        try:
            choice = input("👉 输入: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            break

        if not choice or choice.lower() == "q":
            print("已退出菜单。")
            break
        elif choice.lower() == "t":
            tg_settings_submenu()
        elif choice.lower() == "a":
            targets = [v for v in vms if v["accel_enabled"] and v["missing"]]
            if not targets:
                print(f"\n  {C_GREEN}🎉 所有已开启加速的虚拟机配置均已到位！{C_RESET}")
            else:
                for v in targets:
                    apply_vm_fixes(v)
                subprocess.run(["/usr/bin/systemctl", "start", "pve-vm-ramcache.service"], check=False)
        elif choice.lower().startswith("f") and len(choice) > 1:
            sub = choice[1:].strip()
            target_vm = None
            if sub.isdigit() and 1 <= int(sub) <= len(vms):
                target_vm = vms[int(sub) - 1]
            else:
                for v in vms:
                    if v["vmid"] == sub:
                        target_vm = v
                        break
            if target_vm:
                with open(f"/etc/pve/qemu-server/{target_vm['vmid']}.conf", "r") as cf:
                     _, fixes, _ = audit_vm_config(cf.read(), True)
                target_vm["fixes"] = fixes
                apply_vm_fixes(target_vm)
            else:
                print("  ❌ 未找到对应的虚拟机。")
        else:
            target_vm = None
            if choice.isdigit() and 1 <= int(choice) <= len(vms):
                target_vm = vms[int(choice) - 1]
            else:
                for v in vms:
                    if v["vmid"] == choice:
                        target_vm = v
                        break
            if target_vm:
                toggle_vm_accel(cfg, target_vm)
            else:
                print("  ❌ 无效的输入，请输入序号、VMID、A、T 或 Q。")

def send_telegram(cfg, text, ignore_switch=False):
    if not ignore_switch and cfg.get("TG_ENABLED", "1") != "1":
        return False, "TG 通知总开关已关闭 (TG_ENABLED=0)"
    token = cfg.get("TG_BOT_TOKEN", "").strip()
    chat_id = cfg.get("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "未配置 TG_BOT_TOKEN 或 TG_CHAT_ID (请运行 pve-mem --fix 按 T 设置)"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return True, body
    except Exception as e:
        return False, str(e)

def format_tg_report(cfg, title):
    server_name = cfg.get("SERVER_NAME") or socket.gethostname()
    now_str = time.strftime("%Y-%m-%d %H:%M")
    _, hm, raid_ok, raid_str, vms, sum_win_cache = render_dashboard(cfg, color=False)
    running_vms = [v for v in vms if v["running"]]

    sum_alloc_running = sum(v["alloc_gb"] for v in running_vms)
    host_total_used = hm["used_hard_gb"] + hm["pagecache_gb"]

    # Use pad_l / pad_r (which accounts for CJK 2-col width vs ASCII 1-col width)
    t_lines = []
    hdr = (
        pad_l("状态", 4) + " "
        + pad_l("ID", 6) + " "
        + pad_l("名称", 17) + " "
        + pad_r("分配", 5) + " "
        + pad_r("实占", 6) + " "
        + pad_r("C盘", 5) + " "
        + pad_r("加速", 6) + " "
        + pad_r("总用", 6)
    )
    t_lines.append(hdr)
    t_lines.append("-" * 62)

    for v in vms:
        if v["is_template"]:
            continue
        st_txt = "🟢" if v["running"] else "⚪"
        vname = v["name"][:16]
        alloc_s = f"{v['alloc_gb']:.0f}G"
        disk_s = f"{v['disk_actual_gb']:.0f}G"
        if v["running"]:
            rss_s = f"{v['rss_gb']:.1f}G"
            res_s = f"{v['disk_res_gb']:.1f}G" if v["accel_enabled"] else "-"
            tot_s = f"{v['total_used_gb']:.1f}G"
        else:
            rss_s = "0G"
            res_s = "0G" if v["accel_enabled"] else "-"
            tot_s = "0G"
        row = (
            " " + st_txt + "  "
            + pad_l(v["vmid"], 6) + " "
            + pad_l(vname, 17) + " "
            + pad_r(alloc_s, 5) + " "
            + pad_r(rss_s, 6) + " "
            + pad_r(disk_s, 5) + " "
            + pad_r(res_s, 6) + " "
            + pad_r(tot_s, 6)
        )
        t_lines.append(row)

    t_lines.append("-" * 62)
    non_tpl = [v for v in vms if not v["is_template"]]
    tg_sum_rss = sum(v["rss_gb"] for v in non_tpl)
    tg_sum_disk = sum(v["disk_actual_gb"] for v in non_tpl)
    tg_sum_res = sum(v["disk_res_gb"] for v in non_tpl if v["accel_enabled"])
    tg_sum_tot = sum(v["total_used_gb"] for v in non_tpl)
    tot_line = (
        pad_l("合计", 4) + " "
        + pad_l(f"{len(running_vms)}/{len(non_tpl)}台", 6) + " "
        + pad_l("运行中汇总", 17) + " "
        + pad_r(f"{sum_alloc_running:.0f}G", 5) + " "
        + pad_r(f"{tg_sum_rss:.1f}G", 6) + " "
        + pad_r(f"{tg_sum_disk:.0f}G", 5) + " "
        + pad_r(f"{tg_sum_res:.1f}G", 6) + " "
        + pad_r(f"{tg_sum_tot:.1f}G", 6)
    )
    t_lines.append(tot_line)
    t_lines.append("-" * 62)
    table_block = "\n".join(t_lines)

    summary_lines = [
        f"总内存  : {hm['total_gb']:.1f} GB",
        f"运行分配: {sum_alloc_running:.1f} GB ({len(running_vms)}台运行)",
        f"实际总用: {host_total_used:.1f} GB (硬占 {hm['used_hard_gb']:.1f}G[{hm['used_hard_pct']:.0f}%] + 加速 {hm['pagecache_gb']:.1f}G)",
        f"剩余空闲: {hm['free_gb']:.1f} GB (可用余量 {hm['avail_gb']:.1f} GB)",
        f"RAID/SWP: {raid_str} | Swap {hm['swap_used_mb']:.0f}MB",
    ]
    summary_block = "\n".join(summary_lines)

    msg = [
        f"<b>📊 {title}</b>",
        f"🖥️ <b>{server_name}</b>  |  🕒 <code>{now_str}</code>",
        f"<pre>{table_block}</pre>",
        f"<pre>{summary_block}</pre>",
    ]
    return "\n".join(msg)

def check_alerts(cfg):
    if cfg.get("TG_ENABLED", "1") != "1":
        return
    server_name = cfg.get("SERVER_NAME") or socket.gethostname()
    _, hm, raid_ok, raid_str, vms, _ = render_dashboard(cfg, color=False)
    max_pct = float(cfg.get("ALERT_MAX_USED_PERCENT", "85") or 85)
    min_avail = float(cfg.get("ALERT_MIN_AVAILABLE_GB", "12") or 12)
    max_swap = float(cfg.get("ALERT_MAX_SWAP_MB", "200") or 200)
    chk_raid = cfg.get("ALERT_CHECK_RAID", "1") == "1"
    cooldown_sec = int(cfg.get("ALERT_COOLDOWN_MINUTES", "60") or 60) * 60

    alerts = []
    if hm["used_hard_pct"] > max_pct:
        alerts.append(f"⚠️ 宿主机硬内存占用超过阈值: 当前 {hm['used_hard_pct']:.1f}% ({hm['used_hard_gb']:.1f} GB) > 阈值 {max_pct:.0f}%")
    if hm["avail_gb"] < min_avail:
        alerts.append(f"⚠️ 宿主机真实可用内存余量不足: 当前仅剩 {hm['avail_gb']:.1f} GB (阈值 < {min_avail} GB)")
    if hm["swap_used_mb"] > max_swap:
        alerts.append(f"⚠️ 宿主机 Swap 交换分区占用过高: 当前 {hm['swap_used_mb']:.1f} MB (阈值 > {max_swap} MB)")
    if chk_raid and not raid_ok:
        alerts.append(f"🚨 宿主机 NVMe RAID1 阵列异常: {raid_str}")

    if not alerts:
        return

    now = time.time()
    state = {}
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r") as f:
                state = json.load(f)
        except Exception:
            state = {}

    last_sent = state.get("last_alert_ts", 0)
    if now - last_sent < cooldown_sec:
        print("Alert condition active, within cooldown window.")
        return

    header = f"<b>🚨 PVE 宿主机异常报警！【{server_name}】</b>\n" + "\n".join(f"<b>{a}</b>" for a in alerts) + "\n\n"
    full_msg = header + format_tg_report(cfg, "异常时刻内存快照")
    ok, resp = send_telegram(cfg, full_msg)
    if ok:
        state["last_alert_ts"] = now
        with open(STATE_PATH, "w") as f:
            json.dump(state, f)
        print("Alert sent via Telegram.")
    else:
        print(f"Alert triggered but Telegram send skipped/failed: {resp}")

def main():
    cfg = load_config()
    if "--check-alert" in sys.argv:
        check_alerts(cfg)
    elif "--daily-report" in sys.argv:
        if cfg.get("TG_DAILY_ENABLED", "1") != "1":
            print("Daily report disabled (TG_DAILY_ENABLED=0).")
            return
        msg = format_tg_report(cfg, "PVE 每日内存与磁盘加速日报")
        ok, resp = send_telegram(cfg, msg)
        print("Daily report:", ok, resp)
    elif "--test-tg" in sys.argv:
        msg = format_tg_report(cfg, "Telegram 连通性测试报表")
        ok, resp = send_telegram(cfg, msg, ignore_switch=True)
        if ok:
            print("✅ Telegram 测试消息发送成功！请查看你的 Telegram。")
        else:
            print(f"❌ Telegram 发送失败: {resp}")
    elif "--enable" in sys.argv:
        idx = sys.argv.index("--enable")
        if idx + 1 < len(sys.argv):
            vmid = sys.argv[idx + 1]
            matches = [v for v in get_vms_info(cfg) if v["vmid"] == vmid]
            if matches:
                toggle_vm_accel(cfg, matches[0], force_state=True)
            else:
                print(f"❌ 未找到 VMID={vmid}")
    elif "--disable" in sys.argv:
        idx = sys.argv.index("--disable")
        if idx + 1 < len(sys.argv):
            vmid = sys.argv[idx + 1]
            matches = [v for v in get_vms_info(cfg) if v["vmid"] == vmid]
            if matches:
                toggle_vm_accel(cfg, matches[0], force_state=False)
            else:
                print(f"❌ 未找到 VMID={vmid}")
    elif "--fix" in sys.argv or "-f" in sys.argv or "--toggle" in sys.argv:
        flag = "--fix" if "--fix" in sys.argv else ("-f" if "-f" in sys.argv else "--toggle")
        idx = sys.argv.index(flag)
        target_arg = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else None
        interactive_fix_menu(cfg, target_arg)
    else:
        text, *_ = render_dashboard(cfg, color=True)
        clear_screen()
        print(text)

if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已退出。")
        sys.exit(0)
