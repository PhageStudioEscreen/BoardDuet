# BoardDuet

**人与 AI 协作的嵌入式开发工作台。** 人在浏览器里选板、看串口、确认写入，AI Agent 从命令行提交固件、执行测试、读取结果。两边共用一块实板和同一份任务记录。

BoardDuet connects developers and AI agents to the same physical board. Build with your own toolchain, flash a reviewed image, then feed real device output back into the next change.

[安装与操作](./USER_GUIDE.md) · [Agent 命令](./AGENT_GUIDE.md) · [安全边界](./SECURITY.md) · [参与开发](./CONTRIBUTING.md)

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

**没有板子也可以启动网页。** 建议使用标准版 CPython 3.12。Windows 11 x64 和 macOS 11+ 支持 3.11–3.14，Linux x86_64 支持 3.10–3.14。

### 从源码运行

在项目根目录执行。Linux / macOS：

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

### 使用分发包

如已获取构建好的 ZIP，完整解压后启动，无需安装 Python 依赖包。Windows 打开 [BoardDuet.bat](./BoardDuet.bat)，macOS 打开 [BoardDuet.command](./BoardDuet.command)，Linux 运行 [BoardDuet.sh](./BoardDuet.sh) 或安装 amd64 DEB。分发包不含 Python 解释器、固件或厂商设备工具。

1. 打开 [本机工作台](http://127.0.0.1:8765/)，首次输入两次密码，点击「确认」。
2. 在接板电脑上按需[安装设备工具](./USER_GUIDE.md#设备工具)。点「检测设备 → 设备设置」，绑定串口、ADB 序列号或下载设备。只用串口不需要烧录工具。
3. 在网页操作，或从「远程连接 → 高级 · 编译服务器 Agent 接入」配对受限客户端。默认只读，按需授权。

> 首次设置没有邀请码，能访问管理页的第一位用户可以设置密码。默认只监听本机。先设密码再开放可信内网，不要把管理端口暴露到公网。

### 让 Agent 先读，再写

在已配对的 Linux 编译服务器上运行。将板卡别名改为网页中显示的值：

```sh
export RK_BOARD=bench-1 RK_SESSION=build-a
RK="$HOME/.local/bin/rkctl-remote"
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
```

以上命令不会写入固件。后续的镜像上传、计划预览、请求号去重、验证启动和板端测试见 [Agent 手册](./AGENT_GUIDE.md)。关闭网页不会停止服务；退出请用「设备设置 → 退出服务」。

## 许可

BoardDuet 自有代码采用 [MIT](./LICENSE)。[第三方声明](./THIRD_PARTY_NOTICES.md) 列出了离线终端、Python 依赖与外部工具的边界。项目独立开发，不代表芯片、板卡或工具厂商。

[旧版 Windows Tk 工具](./LEGACY_GUI.md) · [初版设计记录](./INTEGRATION_PLAN.md)
