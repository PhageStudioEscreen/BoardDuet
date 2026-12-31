# BoardDuet

[English](./README.en.md) · [Agent 接入](#编译服务器-agent-接入) · [安装部署](#一键安装或升级) · [使用手册](./docs/user-guide.md) · [下载发布包](https://github.com/PhageStudioEscreen/BoardDuet/releases)

BoardDuet 让你用熟悉的 AI 工具开发键盘屏幕上的功能。首页引导你连接屏幕、整理需求和核对更新方案；「专业工具」保留串口、ADB 调试和 Rockchip 烧录。当前适配 **ESCREEN 1.91‘（RK3506，eMMC）**，暂不支持 229。

> **开发版 · [AI 协作](./docs/user-guide.md#ai-协作)**：使用你原来的 AI 工具，无需另配模型或 API Key。新申请默认选中「完全接管」，接板人批准后才生效。想自己把关，可选「每次询问」、只读或单项权限。

[开发环境向导](docs/user-guide.md#开发环境)提供「仅应用开发」和「完整 SDK 开发」。先选开发内容，再选电脑；可独立检查 SDK 和 BoardDuet 工作台更新，不会自动升级键盘。

## 一键安装或升级

在**连接键盘的电脑**上，按系统选择一条命令。独立版内置 ADB、Fastboot 和 `upgrade_tool`，无需克隆仓库、登录 GitHub 或另装 Android SDK。

安装脚本默认只获取[正式发布的安装包](https://github.com/PhageStudioEscreen/BoardDuet/releases/latest)，安装前校验 SHA-256。体验当前开发代码请[从源码运行](./CONTRIBUTING.md#从源码运行)。

### Windows 11 x64

打开 PowerShell 执行。安装后自动启动，并在桌面创建快捷方式。

```powershell
irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.ps1 | iex
```

### macOS 或 Ubuntu 桌面

在终端执行。macOS 自动识别 Apple 芯片和 Intel，安装到 `~/Applications`。Ubuntu x86_64 使用 DEB 安装，可从应用菜单启动。

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash
```

### Ubuntu 服务器

在 x86_64 服务器上用普通用户执行。脚本启用 systemd 用户服务，退出 SSH 后仍会运行，默认仅监听本机。

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --server
```

从自己的电脑访问时，替换用户名和服务器地址，执行 `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:29191:127.0.0.1:29191 用户名@服务器IP`。保持连接，在浏览器打开 [http://127.0.0.1:29191](http://127.0.0.1:29191/)。

若端口已占用，工作台会自动选择并记住其他端口。桌面版会打开实际地址；服务器上用 `journalctl --user -u boardduet -n 10` 查看地址，转发命令两端和浏览器都使用该端口。

> Ubuntu 需要 curl 和系统 Python 3。安装时会按需请求 sudo；不要用 root 运行整条命令。脚本会配置 USB 规则和用户组，组权限变更后请注销并重新登录。

可先查看 [Windows 脚本](./scripts/install/install.ps1)或 [macOS / Linux 脚本](./scripts/install/install.sh)。不想执行在线脚本？请按[手动安装说明](./docs/user-guide.md#启动和退出)下载对应平台的附件，不要下载 Source code。

## 快速开始

**还没接键盘？** 在首页点[先用模拟器](./docs/user-guide.md#不接键盘先用模拟器)。已接入项目时直接选应用，不必重选电脑和工程。画面上方可切换「实时画面 / 模拟器」。编译机不需要物理声卡，模拟声音可在浏览器播放。授权后，Copilot 也能请求显示模拟应用、切回实机和发出验收提示。

1. **登录。** 打开[本机工作台](http://127.0.0.1:29191/)，点「使用 GitHub 登录」，按提示授权即可，无需注册工作台账号。新装和升级都只需 GitHub 账号。[查看登录帮助](./docs/user-guide.md#首次设置与登录)。服务器用户使用上面的 SSH 转发地址。请勿将管理端口暴露到公网。
2. **接键盘，不用给屏幕接线。** 用 USB 数据线将键盘连到电脑，打开[键盘驱动 VIA](https://via.phagestudio.cn/)，在「通用配置」里打开 **USB HUB**。[查看开关位置](./web/via-usb-hub.png)。
3. **开始连接。** 在首页点「开始连接 → 检测设备」。核对屏幕的 ADB 编号，点「确认绑定并继续」。首次绑定下载设备时，确认后工作台会让屏幕进入 Loader，识别后自动恢复 ADB，不烧录固件。只看画面或开发应用可以暂不绑定下载设备。串口仅用于高级调试。[查看操作说明](./docs/user-guide.md#首次连接键盘)
4. **准备开发。** 跟着右下角的主按钮连接编译机、核对设备授权、选择 EScreen 项目。检查通过后点「完成，继续开发」。选已有应用，或新建一个；写下想要的效果，复制给 VS Code 内置 Copilot。[查看四步引导](./docs/user-guide.md#首页与专业工具)

**[应用工作区](./docs/user-guide.md#应用工作区)**：只连接键盘就能查看实机应用、版本、作者、来源和简介，确认后可卸载，无需配置编译机。接入工程后，用「开发工程 / 实机应用」切换列表。选择开发工程，在左侧应用树中点开应用，查看工程版本、实机版本和作者。可以直接启动模拟器、运行实机已安装的版本，或点「继续开发」。点「新建应用」只需写用途，名称可以留空，Copilot 会确定中英文名称和目录名。工作台不保存需求草稿。完全接管下开发优先，Copilot 可直接退出前台游戏或停止旧模拟，完成当前应用的构建、安装和测试，只在关键取舍时询问。

**[本机实时预览](./docs/user-guide.md#本机实时预览)**：在接板机登录并绑定 ADB 后，首页的键盘图会换成 536 × 240 的实时画面。默认流畅、30 FPS，可从上方设置画质和帧率。左键点击画面即可使用方向键、回车和 Esc，支持触控的应用还可点按、长按和拖动。可暂停保留画面或截屏下载 PNG。无需连接编译机，画面不会自动发给 AI。

![实时预览布局示例，使用模拟设备和示例画面](./docs/images/live-preview.png)

## 编译服务器 Agent 接入

**[直连 Linux 编译机](./docs/user-guide.md#直连-linux-编译机)**：在连接键盘的电脑上打开 BoardDuet。编译机需要普通 SSH 账户、Python 3.10+、Unix 套接字反向转发和已有的 EScreen 工程。

1. 在接板机首页继续「连接编译机」，使用 VS Code Remote - SSH 的账户和地址。首次连接先核对 SSH 指纹。
2. 核对账户、键盘、权限和时长，再批准。只查连接可选「只读」；默认「完全接管」只给可信账户。
3. 点「选择项目文件夹」，逐层找到 VS Code 打开的 EScreen 目录，核对路径后点「信任并检查项目」。检查不会安装 SDK、更新应用或刷机。
4. 首次配置时核对开发账户的公钥，点「信任开发签名」。以后该账户的新应用复用它；另一个来源的已装应用或内置应用要按名称单独选择。把需求和连接说明粘贴到同一项目的 **VS Code 内置 GitHub Copilot**。

**键盘接在 Windows、已经连接 Linux 工作台？** 在「连接管理 → 本机程序授权 → 开启受限通道」中选择现有连接。为 Linux 上已有的独立程序账户[申请并批准权限](./docs/user-guide.md#本机程序授权)，再点「复制接入说明」；已接入的项目用「复制检查说明」。收到 `--program` 参数时按[程序授权说明](./docs/agent-guide.md#独立程序授权)操作，不走下面的独立配对。

**[授权模式](./docs/user-guide.md#本机程序授权)**：同一个账户、同一台键盘，一份授权即可调试、收发文件、截图和部署应用。默认永久，也可选 1 天、一周、一个月或 1 年。首次批准后，原编译机、账户和设备重新连接时可沿用批准。直连会自动接入上次信任的同一项目，重新检查设备。可随时撤销。请使用新版工作台、单文件客户端和 EScreen PGS CLI 0.4.0 或更新版本。

| 模式 | 批准后会发生什么 |
| --- | --- |
| **完全接管（默认）** | 允许直接执行板端 ADB 和串口命令、重启、传文件、取图和部署。可自动烧录 `boot`、`rootfs`。可能覆盖设备数据，只授权给可信账户。 |
| **每次询问** | 检测设备、查看串口和发送图文无需弹窗。命令、文件、截图、部署和烧录要逐次核对；拒绝或超时不执行。 |
| **只读或单项** | 仅查看，或只开放指定任务。现有授权不自动扩大。 |

只需要收发测试文件时，选[申请收发文件](./docs/user-guide.md#逐个确认文件)。每个文件都由接板人核对方向、账户和文件名，不需要给 AI 开放终端，也不会覆盖已有文件。

**想确认整条连接是否可用？** 在首页点[开发设置](./docs/user-guide.md#编译与设备)，分别选运行 EScreen 项目的电脑、接键盘的电脑和已批准的账户。直连模式可从本机网页接入已有工程；双工作台模式则点「复制接入说明」，让获准账户接入项目后检查。网页通过同一套 [PGS CLI](./docs/agent-guide.md#编译端-pgs-cli) 分别核对工具版本、编译环境和设备，不编译、不安装、不采集屏幕。

**需要在编译端处理截图？** 除本机实时预览外，开发版支持[单次截图](./docs/user-guide.md#单次截图)。编译账户通过 PGS CLI 请求画面，完全接管可直接取图，其他截图授权须逐张确认。只需自己保存时，点首页实时画面上方的「截屏」。无需打开通用终端。

**只更新一个应用？** 配套开发固件可在[单应用部署](./docs/user-guide.md#单应用部署)中读取已暂存的签名包，申请安装、回滚或启动。完全接管时预检通过即执行，其他模式由接板人逐次确认。不必刷整机。仅升级工作台不会给旧固件增加这项能力。

**仅在需要独立配对时**，才把以下内容发给编译机上的 Agent。已经从工作台复制过临时入口的用户跳过这一步。

> 只做连接设置和只读验证。接板电脑：[主机名或 SSH 别名]；设备别名：[escreen-191]。先检查现有连接，可用就复用；否则按 https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/docs/agent-setup.md 配置受限 CLI。请报告结果和需要我做的下一步，不覆盖配对、不输出凭据、不重启或烧录。

- **接板机能登录编译机**：推荐[网页自动配对](./docs/agent-setup.md#2a-接板机发起-ssh-连接推荐)，接板端填写编译机账号，自动安装 CLI 并建立反向隧道。
- **只有编译机能登录接板服务器**：按[主动连接说明](./docs/agent-setup.md#2b-编译机主动-ssh-连接-linux-接板服务器)配置专用配对文件和 SSH 本地转发。

[完整接入指南](./docs/agent-setup.md) · [配对后可用的命令](./docs/agent-guide.md) · [Agent Skill](./integrations/skills/boardduet/SKILL.md)

![BoardDuet 首页：Agent 图文与系统审批分开显示（模拟设备）](./docs/images/agent-notices.png)

## 退出与升级

关闭网页不会停止服务。升级前请等待烧录结束，在「设备设置 → 退出服务」停止桌面版；服务器使用 `systemctl --user stop boardduet`。然后重新执行对应的安装命令。使用同一系统账号并保留原状态目录，即可沿用密码和配置。

[软件更新](./docs/user-guide.md#软件更新) · [故障排查](./docs/user-guide.md#故障定位) · [安全说明](./SECURITY.md) · [从源码运行](./CONTRIBUTING.md#从源码运行) · [MIT 许可](./LICENSE) · [第三方声明](./THIRD_PARTY_NOTICES.md)

## 预览版

<details>
<summary>仅供测试：展开查看最新预览版安装命令</summary>

**预览版可能不稳定，请勿用于生产设备。** 以下命令只选择预览版。切回正式版时，请先核对目标版本，再使用上方不带预览参数的命令。

**Windows 11 x64 · PowerShell**

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.ps1))) -Preview
```

**macOS / Ubuntu 桌面**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --preview
```

**Ubuntu 服务器**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --server --preview
```

</details>
