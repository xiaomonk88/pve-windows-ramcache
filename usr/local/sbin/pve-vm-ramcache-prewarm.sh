#!/usr/bin/env python3
import os
import re
import glob
import time
import subprocess

# Configurable Sparse-Aware RAM Cache Prewarm & Evict for PVE VMs
# 1. Default rule: Windows VMs (ostype: win* / w2k* / wxp / wvista) are ENABLED by default;
#    Linux/Other VMs are DISABLED by default.
# 2. User overrides in /opt/pve-monitor/config.env:
#    - FORCE_ENABLE_VMIDS="101,..."   -> Forces RAM cache acceleration ON (even for Linux VMs)
#    - FORCE_DISABLE_VMIDS="80001,..." -> Forces RAM cache acceleration OFF (even for Windows VMs)
# 3. For STOPPED VMs or acceleration-DISABLED VMs: actively evicts their disk cache (vmtouch -e)
#    so they immediately return 100% of their RAM cache (0.0 GB resident).
# 4. For RUNNING + acceleration-ENABLED VMs: uses SEEK_DATA / SEEK_HOLE to prewarm ONLY actual
#    allocated data blocks into host RAM Page Cache, reclaims TRIMmed sparse holes via
#    POSIX_FADV_DONTNEED, and preserves at least 16GB free RAM headroom.

RESERVE_MB = 16384
IMAGES_BASE = "/var/lib/vz/images"
CONFIG_PATH = "/opt/pve-monitor/config.env"

def load_accel_overrides():
    force_en = set()
    force_dis = set()
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    items = {x.strip() for x in v.split(",") if x.strip()}
                    if k == "FORCE_ENABLE_VMIDS":
                        force_en = items
                    elif k == "FORCE_DISABLE_VMIDS":
                        force_dis = items
        except Exception:
            pass
    return force_en, force_dis

def is_vm_accel_enabled(vmid, is_windows, force_en, force_dis):
    if str(vmid) in force_dis:
        return False, "手动关闭"
    if str(vmid) in force_en:
        return True, "手动开启"
    if is_windows:
        return True, "默认开启(Win)"
    return False, "默认关闭(Linux)"

def get_mem_info_mb():
    mem = {}
    with open("/proc/meminfo", "r") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2:
                mem[parts[0].rstrip(":")] = int(parts[1]) // 1024
    return mem

def is_vm_running(vmid):
    pid_file = f"/var/run/qemu-server/{vmid}.pid"
    if not os.path.exists(pid_file):
        return False
    try:
        with open(pid_file, "r") as pf:
            pid = int(pf.read().strip())
        return os.path.exists(f"/proc/{pid}")
    except Exception:
        return False

def classify_vm_disks():
    force_en, force_dis = load_accel_overrides()
    running_accel_disks = []
    evict_disks = []

    for conf_path in sorted(glob.glob("/etc/pve/qemu-server/*.conf")):
        vmid = os.path.basename(conf_path).split(".")[0]
        if not vmid.isdigit():
            continue

        is_windows = False
        is_template = False
        vm_name = f"VM-{vmid}"
        os_type = "unknown"
        try:
            with open(conf_path, "r") as cf:
                conf_text = cf.read()
            if re.search(r"^template:\s*1", conf_text, re.M):
                is_template = True
            m_os = re.search(r"^ostype:\s*(\S+)", conf_text, re.M)
            if m_os:
                os_type = m_os.group(1).lower()
                if os_type.startswith(("win", "w2k", "wxp", "wvista")):
                    is_windows = True
            m_name = re.search(r"^name:\s*(\S+)", conf_text, re.M)
            if m_name:
                vm_name = f"{vmid} ({m_name.group(1)})"
        except Exception:
            pass

        if is_template:
            continue

        running = is_vm_running(vmid)
        accel_on, accel_reason = is_vm_accel_enabled(vmid, is_windows, force_en, force_dis)

        vm_dir = os.path.join(IMAGES_BASE, vmid)
        if not os.path.isdir(vm_dir):
            continue

        for img in sorted(glob.glob(os.path.join(vm_dir, "*"))):
            if not os.path.isfile(img) or "cloudinit" in os.path.basename(img):
                continue
            try:
                st = os.stat(img)
                actual_mb = (st.st_blocks * 512) / (1024 * 1024)
                if actual_mb < 50:
                    continue
            except Exception:
                continue

            if running and accel_on:
                running_accel_disks.append((vm_name, f"{os_type}/{accel_reason}", img))
            else:
                reason = "STOPPED" if not running else f"ACCEL_OFF({accel_reason})"
                evict_disks.append((vm_name, reason, img))

    return running_accel_disks, evict_disks

def evict_disk_cache(vm_name, reason, path):
    try:
        out = subprocess.check_output(["/usr/bin/vmtouch", path], stderr=subprocess.DEVNULL, text=True)
        m = re.search(r"Resident Pages:\s*(\d+)/", out)
        pages = int(m.group(1)) if m else 0
        if pages > 0:
            evicted_mb = (pages * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024)
            subprocess.run(["/usr/bin/vmtouch", "-e", "-q", path], check=False)
            print(f"[{vm_name} | {reason}] Evicted {evicted_mb:.1f} MB RAM cache -> 0.0 MB ({path})")
    except Exception as e:
        print(f"[{vm_name}] Evict check error: {e}")

def prewarm_sparse_file(vm_name, os_type, path, remaining_budget_mb):
    t0 = time.time()
    fd = os.open(path, os.O_RDONLY)
    st = os.fstat(fd)
    logical_size = st.st_size
    actual_mb = (st.st_blocks * 512) / (1024 * 1024)

    SEEK_DATA = 3
    SEEK_HOLE = 4
    CHUNK = 4 * 1024 * 1024

    offset = 0
    total_data_bytes = 0
    extents = 0
    max_bytes = remaining_budget_mb * 1024 * 1024

    while offset < logical_size:
        try:
            data_start = os.lseek(fd, offset, SEEK_DATA)
        except OSError:
            if offset < logical_size:
                os.posix_fadvise(fd, offset, logical_size - offset, os.POSIX_FADV_DONTNEED)
            break
        if data_start > offset:
            os.posix_fadvise(fd, offset, data_start - offset, os.POSIX_FADV_DONTNEED)
        try:
            hole_start = os.lseek(fd, data_start, SEEK_HOLE)
        except OSError:
            hole_start = logical_size

        length = hole_start - data_start
        if total_data_bytes + length > max_bytes:
            length = max(0, max_bytes - total_data_bytes)
            hole_start = data_start + length

        if length > 0:
            os.posix_fadvise(fd, data_start, length, os.POSIX_FADV_WILLNEED)
            pos = data_start
            while pos < hole_start:
                to_read = min(CHUNK, hole_start - pos)
                os.pread(fd, to_read, pos)
                pos += to_read
            total_data_bytes += length
            extents += 1

        if total_data_bytes >= max_bytes:
            print(f"[{vm_name}] Reached safe RAM cache budget limit ({remaining_budget_mb} MB).")
            break
        offset = hole_start

    os.close(fd)
    elapsed = time.time() - t0
    warmed_mb = total_data_bytes / (1024 * 1024)
    print(f"[{vm_name} | {os_type}] Prewarmed {warmed_mb:.1f} MB / {actual_mb:.1f} MB actual across {extents} extents in {elapsed:.2f}s ({path})")
    return int(warmed_mb)

def main():
    running_accel_disks, evict_disks = classify_vm_disks()

    for vm_name, reason, disk_path in evict_disks:
        evict_disk_cache(vm_name, reason, disk_path)

    mem = get_mem_info_mb()
    avail_mb = mem.get("MemAvailable", 0)
    cached_mb = mem.get("Cached", 0)
    budget_mb = max(0, cached_mb + avail_mb - RESERVE_MB)
    print(f"MemAvailable={avail_mb}MB, Cached={cached_mb}MB, Reserve={RESERVE_MB}MB, TotalSafeCacheBudget={budget_mb}MB")

    if not running_accel_disks:
        print("No running acceleration-enabled VMs found. All stopped/disabled VM disk caches have been cleanly released.")
        return

    if budget_mb <= 0:
        print("Available memory is below reserve threshold, skipping prewarm.")
        return

    print(f"Auto-discovered {len(running_accel_disks)} active disk(s) from running acceleration-enabled VMs:")
    remaining_mb = budget_mb
    for vm_name, os_type, disk_path in running_accel_disks:
        if remaining_mb <= 0:
            print(f"Cache budget exhausted, skipping remaining disk: {disk_path}")
            break
        used_mb = prewarm_sparse_file(vm_name, os_type, disk_path, remaining_mb)
        subprocess.run(["/usr/bin/vmtouch", disk_path], check=False)
        remaining_mb = max(0, remaining_mb - used_mb)

if __name__ == "__main__":
    main()
