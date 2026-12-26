# BoardDuet

**PGS escreen 191 · RK3506 eMMC · [v0.9.0 预览版](https://github.com/PhageStudioEscreen/BoardDuet/releases/tag/v0.9.0)**

[一键部署](#一键安装或升级) · [English](./README.en.md) · [目标](./GOAL.md) · [分阶段验收](./TODO.md) · [已完成及证据](./DONE.md) · [Agent Skill](./integrations/skills/boardduet/SKILL.md)

当前主线：ADB 检查 → 切换 Loader → Rockchip upgrade_tool 预览和写入 → 启动与 ADB 验证。229 未适配，Fastboot 仅保留兼容入口。三平台实板结果以验收记录为准。

**人与 AI 协作的嵌入式开发工作台。** 人在浏览器里选板、看串口、确认写入，AI Agent 从命令行提交固件、执行测试、读取结果。两边共用一块实板和同一份任务记录。

BoardDuet connects developers and AI agents to the same physical board. Build with your own toolchain, flash a reviewed image, then feed real device output back into the next change.

[安装与操作](./docs/user-guide.md) · [Agent 命令](./docs/agent-guide.md) · [安全边界](./SECURITY.md) · [项目结构与开发](./CONTRIBUTING.md#目录结构)

## 一键安装或升级

每次执行都从 [GitHub Releases](https://github.com/PhageStudioEscreen/BoardDuet/releases) 选择当前平台可用的最新**正式版**（无正式版时停止，不自动改装预览版），先核对 SHA-256，再安装。升级前请在工作台「设备设置 → 退出服务」，同一命令可重复使用。无需登录 GitHub 或克隆仓库。

> **预览版可能不稳定。** 如果发布页只有 Pre-release，或希望参与 191 验收，请使用下方「预览版」命令。正式版和预览版分别按版本号选择，不会混选。

### 正式版（默认）

**Windows 11 x64 · PowerShell**

```powershell
irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1 | iex
```

**macOS（Apple 芯片 / Intel）或 Ubuntu 桌面（x86_64）**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash
```

**Ubuntu 服务器（x86_64）** · 安装并启用仅监听本机的 systemd 用户服务：

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --server
```

### 预览版（显式选择）

**Windows 11 x64 · PowerShell**（`-Preview`）

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1))) -Preview
```

**macOS 或 Ubuntu 桌面**（`--preview`）

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --preview
```

**Ubuntu 服务器**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --server --preview
```

### 安装后

桌面版安装后自动启动，浏览器访问 [本机工作台](http://127.0.0.1:8765/)。Ubuntu 使用普通用户执行，安装时会请求 sudo，并按需加入 dialout / plugdev 组，权限变化后需重新登录。服务器模式还会启用 linger，使服务在注销后继续运行。

以上命令会执行公开仓库中的脚本，可先查看 [Windows 脚本](./install.ps1)、[macOS / Linux 脚本](./install.sh)和[部署说明](./docs/user-guide.md#一键部署)。也可手动下载安装包。

![191 工作台：串口、ADB 和 boot 单分区选择](./docs/images/workstation.png)

*界面示例使用模拟设备与日志，不代表实板验收结果。*

## 从一次修改到实板反馈

以修改内核为例。开发板可以接在开发者电脑上，编译和 Agent 留在 Linux 服务器。

| 阶段 | 人和 Agent 如何协作 |
| --- | --- |
| 修改与编译 | 你或 Agent 用现有 SDK 编译出 `boot.img`。BoardDuet 不代替编译器，也不要求绑定特定模型。 |
| 预览与烧录 | Agent 生成计划；你核对板卡、分区、镜像摘要，在网页确认，或限时授权指定的普通分区。 |
| 启动与测试 | 查看串口启动标志，通过 ADB 或串口执行板端测试，记录返回码和输出。烧录成功不等于测试通过。 |
| 反馈与迭代 | 用任务号查结果。把实际失败信息交给下一轮修改；断线先查原任务，不盲目重刷。 |

网页和 CLI 共用后端，只有接板端操作硬件。支持串口、ADB、Fastboot 和 Rockchip Rockusb；实际能力取决于板卡和已安装工具。当前每个本机实例绑定一块板，可通过 SSH 切换工作台或共享设备。

## 快速开始

**无需预装 Python，没接板也可以先打开工作台。** 从 [GitHub Releases](https://github.com/PhageStudioEscreen/BoardDuet/releases) 下载指定版本的附件（验收使用标记为 Pre-release 的预览版），而不是 GitHub 自动生成的 Source code。若尚无正式版，可以从源码运行。

| 平台 | 下载 | 启动 |
| --- | --- | --- |
| Windows 11 x64 | `BoardDuet-Windows-x86_64.exe` | 单文件，双击打开，无需安装 |
| macOS Apple 芯片 / Intel | `BoardDuet-macOS-arm64.zip` / `BoardDuet-macOS-x86_64.zip` | 解压，将 BoardDuet.app 拖入「应用程序」 |
| Linux x86_64 | `BoardDuet-Linux-x86_64.deb` 或 `.tar.gz` | 使用系统安装器，或解压运行 `./BoardDuet` |

1. 打开 [本机工作台](http://127.0.0.1:8765/)，首次输入两次密码，点击「确认」。
2. ADB、Fastboot 和 Rockchip `upgrade_tool` 已内置，无需配置 PATH。macOS 无需额外 ADB 驱动，Linux 推荐 DEB（自带 USB 规则），Windows 如未识别设备可从[设备工具与路径](./docs/user-guide.md#设备工具)获取驱动。点「检测设备 → 设备设置」，绑定串口、ADB 序列号或下载设备。只用串口不需要烧录工具。
3. 在网页操作，或从「远程连接 → 高级 · 编译服务器 Agent 接入」配对受限客户端。默认只读，按需授权。

> 首次设置没有邀请码，能访问管理页的第一位用户可以设置密码。默认只监听本机。先设密码再开放可信内网，不要把管理端口暴露到公网。

从 0.9.1 开始，支持在本机「设备设置 → 软件更新」查看正式版和预览提醒，并在确认后升级独立版。v0.9.0 用户需要先用安装脚本升级一次。详见[安装和更新](./docs/user-guide.md#软件更新)。

### 从源码运行

建议使用标准版 CPython 3.12，Windows 和 macOS 支持 3.11–3.14，Linux 支持 3.10–3.14。在项目根目录执行。Linux / macOS：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./BoardDuet.sh
```

Windows（PowerShell）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\BoardDuet.bat
```

### 让 Agent 先读，再写

在已配对的 Linux 编译服务器上运行。将板卡别名改为网页中显示的值：

```sh
export RK_BOARD=escreen-191 RK_SESSION=build-a
RK="$HOME/.local/bin/rkctl-remote"
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
```

以上命令不会写入固件。后续的镜像上传、计划预览、请求号去重、验证启动和板端测试见 [Agent 手册](./docs/agent-guide.md)。关闭网页不会停止服务；退出请用「设备设置 → 退出服务」。

## 许可

BoardDuet 自有代码采用 [MIT](./LICENSE)。[第三方声明](./THIRD_PARTY_NOTICES.md) 列出了离线终端、Python 依赖与外部工具的边界。项目独立开发，不代表芯片、板卡或工具厂商。

[旧版 Windows Tk 工具](./docs/legacy-gui.md) · [初版设计记录](./docs/design-history.md)
