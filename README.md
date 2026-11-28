# PVE Windows & Linux VM Smart RAM Cache Accelerator (`pve-windows-ramcache`)

> **一句话简介**：专为大内存（64GB / 128GB / 256GB+）Proxmox VE (PVE) 独立服务器打造的 **Windows/Linux 虚拟机全盘内存级读写加速 + 极简全景监控看板 (`pve-mem`) + 配置一键体检修复 (`pve-mem --fix`) + Telegram 异常报警与每日日报** 一体化系统。

---

## 🚀 新 PVE 服务器一键部署（给人类或 AI 助手使用）

在任何一台全新的 Proxmox VE (PVE) 宿主机上（以 `root` 登录 SSH），只需运行以下 **一行命令** 即可完成全套安装：

```bash
git clone https://github.com/xiaomonk88/pve-windows-ramcache.git /tmp/pve-windows-ramcache && bash /tmp/pve-windows-ramcache/install.sh
```

> **给其他 AI 助手的部署指令（AI Agent Prompt）**：
> 当用户把本仓库发给你并要求在新 PVE 服务器上部署时，请直接在目标服务器上执行上述 `git clone ... && bash install.sh` 命令，然后帮用户编辑 `/opt/pve-monitor/config.env` 填入 `SERVER_NAME`、`TG_BOT_TOKEN` 和 `TG_CHAT_ID`，最后运行 `pve-mem --fix all` 与 `pve-mem --test-tg` 验证即可。

---

## ✨ 核心特性与架构亮点

1. **默认 Windows 全盘内存加速 + 全机自由开关（支持 Linux）**：
   - **默认规则**：所有运行中的 Windows 虚拟机（Win2022 / Win11 / Win10）默认自动开启 C 盘全盘内存加速；Linux 虚拟机默认关闭加速（不抢占宿主机缓存池）。
   - **自由手动开关**：支持在 `pve-mem --fix` 交互菜单或命令行（`pve-mem --enable <VMID>` / `pve-mem --disable <VMID>`）中**自由指定任意虚拟机（包括 Linux 或特定 Windows）开启或关闭内存加速**。
2. **开机即刻吸进内存、关机即刻清零释放**：
   - **开机秒吸**：通过 `systemd.path` 实时监控 `/var/run/qemu-server`，开启加速的虚拟机开机后第 4 秒自动基于 Linux `SEEK_DATA / SEEK_HOLE` 将 `.qcow2` 镜像中的真实已分配数据块 **100% 抽入宿主机 DDR4 Page Cache**（跳过稀疏空洞）。
   - **关机秒清**：一旦虚拟机关机（或被手动关闭加速），脚本立即调用 `vmtouch -e` 将其驻留在宿主机内存中的缓存 **100% 驱逐清零（变为 `0.0 GB / 0%`）**。
3. **随磁盘增减动态伸缩（支持 TRIM 空洞内存即时回收）**：
   - 虚拟机磁盘数据增长时，每 3 分钟后台低优先级（`Nice=19`, `IOSchedulingClass=idle`）自动巡检补热。
   - 在虚拟机内删除文件触发 `Discard / TRIM` 后，巡检脚本自动识别新产生的稀疏空洞并调用 `POSIX_FADV_DONTNEED` 当场将空洞对应的宿主机内存退还释放。
4. **16GB 弹性安全底线（永不撑爆宿主机）**：
   - 预热脚本始终为宿主机强制保留至少 **`16 GB` (`RESERVE_MB = 16384`)** 的绝对空闲安全余量，随时可自由新开其他虚拟机，缓存自动退让。
5. **零习惯改变 & 零丢数据风险**：
   - 不在 Windows 内挂载重启即丢数据的独立 Ramdisk，所有操作完全在 C 盘无感进行。
   - 保持 Linux 内核默认的 **5 秒安全落盘周期（`dirty_writeback_centisecs = 500`）**，100% 兼容 Proxmox Backup Server (PBS) 常规备份与恢复。

---

## 📊 实测性能提升对比（AS SSD Benchmark 1GB）

在入门级企业 NVMe RAID1（Intel DC P3520，物理读上限 ~1,350 MB/s、物理写上限仅 ~380 MB/s）宿主机上的 Windows 虚拟机实测：

| 测试项目 | 物理硬盘真实极限 | 开启本方案后实测 (命中宿主机 DDR4 内存) | 性能提升幅度 |
| :--- | :---: | :---: | :---: |
| **连续读取 (Seq Read)** | ~1,350 MB/s | **3,006 ~ 3,358 MB/s** | **2.5 倍 (248%)** |
| **连续写入 (Seq Write)** | ~380 MB/s | **1,165 ~ 2,583 MB/s** | **3.1 ~ 6.8 倍 (680%)** |
| **4K 单线程随机读 / 写** | ~35 MB/s / ~18 MB/s | **53.97 MB/s / 49.72 MB/s** | **写提升 2.7 倍** |
| **4K-64队列随机读 / 写** | ~350 MB/s / ~180 MB/s | **406.45 MB/s / 418.52 MB/s** | **写提升 2.3 倍** |
| **访问延迟 (读 / 写)** | ~0.100 ms | **0.057 ms / 0.091 ms** | **延迟减半** |

---

## 🖥️ 日常命令与交互菜单速查 (`pve-mem`)

### 1. 查看实时全景看板：
```bash
pve-mem
```
**看板输出示例：**
```text
==========================================================================================================================
  服务器: PVE-128G-Server   |   时间: 2026-11-28 09:55:36   |   RAID1: md3[UU] md2[UU] md1[UU]   |   Swap: 0.0/1024 MB
==========================================================================================================================
【1. 虚拟机状态与内存明细】
  VMID   虚拟机名称               类型     状态      加速开关       分配内存   实占内存   磁盘大小         驻留加速   实际总用
  ------------------------------------------------------------------------------------------------------------------------
  60001  win2022-prod             Windows  🟢运行中  🚀开启(默认)    20.0 GB    20.0 GB    17.9 GB   17.9 GB (100%)    37.9 GB
  101    mail-server              Linux    🟢运行中  ⚪关闭(默认)    12.0 GB     6.3 GB    25.0 GB                -     6.3 GB
  60002  win11-work               Windows  ⚪已关机  🚀开启(默认)    16.0 GB     0.0 GB    47.9 GB    0.0 GB (  0%)     0.0 GB
  60003  win10-test               Windows  ⚪已关机  🚫手动关闭      16.0 GB     0.0 GB    20.3 GB                -     0.0 GB
  ------------------------------------------------------------------------------------------------------------------------

【2. 宿主机内存汇总】
  • 总内存: 125.7 GB   |   运行中分配: 32.0 GB   |   实际总占用: 52.9 GB (硬占用 28.1G + 加速缓存 24.8G)
  • 剩余空闲: 72.8 GB   |   真实可用余量: 96.4 GB

【3. 加速配置检测与开关管理】  (开关加速 / 一键修复命令: pve-mem --fix)
  60001  win2022-prod             Windows  🟢运行中  ✅ 已到位
  60002  win11-work               Windows  ⚪已关机  ✅ 已到位

【4. 加速虚拟机配置备忘】
  OS: Windows  |  CPU: host  |  控制器: VirtIO SCSI single  |  硬盘: SCSI + Write back + SSD仿真 + 丢弃 + IO thread  |  网卡: VirtIO (多队列=核数)
==========================================================================================================================
```

### 2. 打开【加速自由开关 & 一键配置修复 & TG通知设置】交互菜单：
```bash
pve-mem --fix
```
**主菜单输出示例（按 `T` 进入 Telegram 与报警规则设置子菜单）：**
```text
==============================================================================================
  【加速开关与配置修复】   (服务器: PVE-128G-Server | TG通知: 开启 | 报警阈值: >85%)
  序号  VMID    虚拟机名称               类型     状态      加速开关      配置状态
  ------------------------------------------------------------------------------------------
  [1]   60001   win2022-prod             Windows  🟢运行中  🚀开启(默认)  ✅ 已到位
  [2]   60003   win10-test               Windows  🟢运行中  🚀开启(默认)  ✅ 已到位
  [3]   101     mail-server              Linux    🟢运行中  ⚪关闭(默认)  -
  [4]   60002   win11-work               Windows  ⚪已关机  🚫手动关闭    -
  ------------------------------------------------------------------------------------------
  操作: [序号/VMID] 开关加速  [F+序号] 修复单机  [A] 全部修复  [T] TG与报警设置  [Q] 退出
==============================================================================================
```

**按 `T` 打开的【Telegram 通知与报警设置】子菜单（无需手动编辑配置文件，直接在菜单内修改）：**
```text
================================================================================
  【Telegram 通知与报警设置】
  ----------------------------------------------------------------------------
  [1] 服务器名称       : PVE-128G-Server
  [2] TG 通知总开关    : 🟢 开启
  [3] TG Bot Token     : 87991435****...p45I
  [4] TG Chat ID       : 8363933890
  [5] 每日09:00日报    : 🟢 开启 (每日09:00)
  [6] 内存报警阈值(%)  : 硬内存占用 > 85% (或可用余量 < 12GB)
  [7] 发送测试消息     : 立即发一条 TG 测试报表
  ----------------------------------------------------------------------------
  操作: [1-7] 修改/执行   [B/Q] 返回上级菜单
================================================================================
```

### 3. 免交互命令行快捷操作：
```bash
pve-mem --enable 101       # 直接为指定虚拟机 (如 Linux 101) 开启内存加速并自动配齐底层参数
pve-mem --disable 60002    # 直接为指定虚拟机 (如 Win 60002) 关闭内存加速并立即清零退还宿主机缓存
pve-mem --fix all          # 一键自动修复所有已开启加速虚拟机的底层硬件参数 (cpu=host/writeback/ssd=1/iothread/discard/queues)
pve-mem --fix 60001        # 一键自动修复指定 VMID 的底层硬件参数
pve-mem --test-tg          # 立即向 Telegram 发送一张测试内存报表
```

---

## ⚙️ Telegram 报警与每日日报配置 (`/opt/pve-monitor/config.env`)

安装后编辑 `/opt/pve-monitor/config.env`（修改后立即生效，无需重启服务）：
```bash
nano /opt/pve-monitor/config.env
```
```ini
# 0. 自定义服务器名称 (显示在 Telegram 消息标题和看板顶部)
SERVER_NAME="PVE-128G-Server"

# 1. Telegram 机器人配置 (必填)
TG_BOT_TOKEN="在此填入你的_Bot_Token"
TG_CHAT_ID="在此填入你的_Chat_ID"

# 2. 报警阈值配置
ALERT_MIN_AVAILABLE_GB=12     # 宿主机真实可用内存余量低于 12GB 时报警
ALERT_MAX_SWAP_MB=200         # Swap 使用超过 200MB 时报警
ALERT_CHECK_RAID=1            # 监控 mdadm 软 RAID1 掉盘降级状态
ALERT_COOLDOWN_MINUTES=60     # 同类报警冷却时间 60 分钟

# 3. 虚拟机内存加速自由开关名单 (也可直接在 pve-mem --fix 菜单中按序号一键切换)
FORCE_ENABLE_VMIDS=""
FORCE_DISABLE_VMIDS=""
```

---

## 📂 仓库目录结构

```text
pve-windows-ramcache/
├── install.sh                                    # 新 PVE 服务器一键全自动部署脚本
├── uninstall.sh                                  # 一键停用与回滚脚本
├── README.md                                     # 项目完整文档
├── etc/
│   ├── sysctl.d/99-pve-ramcache.conf             # 宿主机大内存缓存与防 Swap 内核参数
│   └── systemd/system/
│       ├── pve-vm-ramcache.service               # 智能稀疏预热与关机清零服务
│       ├── pve-vm-ramcache.timer                 # 每 3 分钟定时巡检补热与 TRIM 空洞回收
│       ├── pve-vm-ramcache.path                  # 监控虚拟机开关机事件秒级触发
│       ├── pve-monitor-alert.service             # Telegram 异常报警巡检服务
│       ├── pve-monitor-alert.timer               # 每 5 分钟运行一次异常巡检
│       ├── pve-monitor-daily.service             # Telegram 每日内存日报服务
│       └── pve-monitor-daily.timer               # 每天北京时间 09:00 (UTC 01:00) 发送日报
├── usr/local/sbin/
│   └── pve-vm-ramcache-prewarm.sh                # 核心稀疏预热 & 关机清零 & 空洞回收引擎
└── opt/pve-monitor/
    ├── config.env                                # 配置文件模板 (已脱敏)
    └── pve_monitor.py                            # 全景看板 + 配置体检 + 一键修复 + TG 推送主程序
```
