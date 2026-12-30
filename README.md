# BoardDuet

[English](./README.en.md) · [Agent 接入](#编译服务器-agent-接入) · [安装部署](#一键安装或升级) · [使用手册](./docs/user-guide.md) · [下载发布包](https://github.com/PhageStudioEscreen/BoardDuet/releases)

BoardDuet 让你用熟悉的 AI 工具开发键盘屏幕上的功能。首页引导你连接屏幕、整理需求和核对更新方案；「专业工具」保留串口、ADB 调试和 Rockchip 烧录。当前适配 **ESCREEN 1.91‘（RK3506，eMMC）**，暂不支持 229。

> **开发版 · [AI 协作](./docs/user-guide.md#ai-协作)**：继续使用你原来的 AI 工具，无需额外模型或 API Key。配对后只读即可接收提示和截图。需要 AI 准备固件时，可选[仅提交方案](./docs/user-guide.md#让-ai-准备由你决定是否更新)，不开终端、不自动烧录。请使用配套版本的工作台和客户端。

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

从自己的电脑访问时，替换用户名和服务器地址，执行 `ssh -N -L 18765:127.0.0.1:8765 用户名@服务器IP`。保持连接，在浏览器打开 [http://127.0.0.1:18765](http://127.0.0.1:18765/)。

> Ubuntu 需要 curl 和系统 Python 3。安装时会按需请求 sudo；不要用 root 运行整条命令。脚本会配置 USB 规则和用户组，组权限变更后请注销并重新登录。

可先查看 [Windows 脚本](./scripts/install/install.ps1)或 [macOS / Linux 脚本](./scripts/install/install.sh)。不想执行在线脚本？请按[手动安装说明](./docs/user-guide.md#启动和退出)下载对应平台的附件，不要下载 Source code。

## 快速开始

1. **设置密码。** 桌面版安装后会自动打开[本机工作台](http://127.0.0.1:8765/)。首次输入两次密码并确认。服务器用户使用上面的 SSH 转发地址。请勿将管理端口暴露到公网。
2. **接键盘，不用给屏幕接线。** 用 USB 数据线将键盘连到电脑，打开[键盘驱动 VIA](https://via.phagestudio.cn/)，在「通用配置」里打开 **USB HUB**。[查看开关位置](./web/via-usb-hub.png)。
3. **检测并确认。** 在 BoardDuet 左上角选择连接键盘的电脑，打开「新手指南 → 检测设备」。核对屏幕的 ADB 编号，点「确认绑定」。日常使用不需要进入升级模式。[看检测结果说明](./docs/user-guide.md#首次连接键盘)
4. **把需求交给 AI。** 在[首页](./docs/user-guide.md#首页与专业工具)选「开发新功能」「继续修改」或「排查问题」，补充你的需求，核对后复制到自己的 AI 工具。想在这里接收图文提示时，再按下方说明接入 Agent。

![BoardDuet 开发版首页：键盘连接、AI 协作与更新任务](./docs/images/home.png)

## 编译服务器 Agent 接入

**把下面这段话直接发给编译服务器上的 Agent**，将方括号替换成实际信息。只作为编译机时，无需安装上面的桌面版或服务器服务。

> 请先阅读 https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/docs/agent-setup.md 。你在编译服务器上，目标接板机是 [主机名或 SSH 别名]，板卡别名是 [escreen-191]。检查现有连接，按可用的 SSH 方向部署受限 CLI 并配对。需要我操作接板机时列出具体步骤。只做只读验证，不覆盖已有配对，不重启、不烧录，不输出凭据。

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
