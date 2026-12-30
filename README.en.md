# BoardDuet

[中文](./README.md) · [Agent setup](#build-server-agent-setup) · [Install](#one-line-install-or-upgrade) · [User guide (Chinese)](./docs/user-guide.md) · [Downloads](https://github.com/PhageStudioEscreen/BoardDuet/releases)

BoardDuet lets developers and AI agents share a physical board. Monitor serial output, debug over ADB, and review Rockchip firmware writes in your browser. The current target is **ESCREEN 1.91‘ (RK3506, eMMC)**. The 229 is not supported yet.

> **Development build only**: the existing paired CLI can send text and screenshots without a separate model or API key. With [proposal-only access](./docs/user-guide.md#让-ai-准备由你决定是否更新), it can stage firmware for your review without shell access or automatic flashing. Use matching workbench and client versions.

## One-line install or upgrade

Run **one** command on the computer connected to the keyboard. Desktop packages include ADB, Fastboot and `upgrade_tool`. No GitHub login, repository checkout or Android SDK is required.

The installer verifies SHA-256 and selects the [latest stable release](https://github.com/PhageStudioEscreen/BoardDuet/releases/latest) by default. To try the current development code, [run from source](./CONTRIBUTING.md#从源码运行).

### Windows 11 x64

Run in PowerShell. The installer starts BoardDuet and creates a desktop shortcut.

```powershell
irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.ps1 | iex
```

### macOS or Ubuntu desktop

Run in Terminal. macOS automatically selects Apple silicon or Intel and installs to `~/Applications`. Ubuntu x86_64 installs a DEB with an application menu entry.

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash
```

### Ubuntu server

Run as a regular user on an x86_64 server. The systemd user service listens on localhost and continues running after SSH logout.

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --server
```

On your own computer, run `ssh -N -L 18765:127.0.0.1:8765 user@server` with your SSH account and server address. Keep the connection open and visit [http://127.0.0.1:18765](http://127.0.0.1:18765/).

> Ubuntu requires curl and system Python 3. The installer requests sudo when needed and configures USB rules and user groups. Do not run the whole command as root. Sign out and back in after group changes.

Review the [PowerShell](./scripts/install/install.ps1) or [Bash](./scripts/install/install.sh) script before running it. For manual installation, download a [release asset](https://github.com/PhageStudioEscreen/BoardDuet/releases) for your platform, not the source archive.

## First run

**No keyboard yet?** Open the simulator on Home. Choose a trusted EScreen project on your local Linux PC or direct SSH host, then choose an app. BoardDuet runs a private noVNC preview with keyboard, mouse and PNG export. This does not install an app on the keyboard or grant access to hardware.

1. **Set a password.** Desktop installs open the [local workbench](http://127.0.0.1:8765/). For a remote server, use the forwarded address above. Never expose the management port to the public internet.
2. **Connect the keyboard by USB.** The screen needs no separate cable. On the computer with the keyboard, open [VIA](https://via.phagestudio.cn/), select the keyboard and enable **USB HUB** under **通用配置** (General settings). [See the switch](./web/via-usb-hub.png).
3. **Check the device.** Select the computer with the keyboard in BoardDuet. Go to **新手指南 → 检测设备** (Guide → Detect), check the ADB identifier, then choose **确认绑定** (Confirm binding). You do not need upgrade mode for normal use.
4. **Describe what you want.** On **首页** (Home), choose a new feature, a revision or troubleshooting. Edit the prompt and copy it into your existing AI tool. Pairing is optional. Switch to **专业工具** (Professional tools) for a terminal, firmware or event logs.

![BoardDuet development build: guided keyboard setup, AI handoff and update status](./docs/images/home.png)

**[Live screen on the USB host](./docs/user-guide.md#本机实时预览)**: the signed-in local home view replaces the keyboard illustration with a 536 × 240 preview when the bound ADB device is online. Click the screen to focus it for navigation keys and left-button touch gestures. Preview settings default to Smooth at 30 FPS. Pause holds the last frame; Screenshot downloads it as a PNG. Frames stay between the keyboard and the local management page. This is separate from per-request project screenshots.

## Build server agent setup

**[Direct Linux connection](./docs/user-guide.md#直连-linux-编译机).** Open BoardDuet on the computer connected to the keyboard. Select **远程连接 → 直连 Linux 编译机**, verify the SSH fingerprint and approve the login account and device. Linux needs a non-root SSH login with Unix socket forwarding, Python 3.10+ and an existing EScreen checkout. Open the checkout in VS Code over Remote - SSH and use **复制给 Copilot** with the editor's built-in GitHub Copilot. Use **接入已有工程** to select a trusted checkout and check it from the desktop. This does not provision an SDK or flash the board.

Already connected to a trusted Linux workstation? On the USB host, choose **连接管理 → 本机程序授权 → 开启受限通道** to reuse SSH without another login or full device sharing. Request [program access](./docs/agent-guide.md#独立程序授权) for a separate Linux account and approve it on the USB host. Use the resulting `--program` handle with `rkctl-remote` instead of the independent pairing flow below. Never give the program workstation credentials. Program access defaults to permanent after explicit approval. You can instead choose 1, 7, 30 or 365 days. A verified reconnect can reuse the approval, but always issues a new handle. Revoke access on the USB host, even while disconnected.

**New requests preselect Full control (完全接管), not automatic trust.** The USB host must first approve the account and bound device. One grant covers board commands, file exchange, screenshots, app deployment and firmware. Full control can modify device data, including automatic flashing of `boot` and `rootfs`. **Ask every time (每次询问)** prompts for each operation beyond diagnostics, serial observation and notices. The USB host can switch these modes or revoke access. Read-only and single-purpose grants remain available; existing grants are not upgraded. Use matching workstations, the single-file client and PGS CLI 0.4.0 or newer.

To exchange a test file without granting terminal access, choose [per-file approval](./docs/user-guide.md#逐个确认文件). The USB host approves each direction and file separately. The program cannot overwrite an existing file.

With a matching EScreen checkout, use the [home page check](./docs/user-guide.md#编译与设备) to select the build host, USB workstation and approved account separately. In direct mode, attach the trusted checkout on the USB computer. With two workstations, copy the setup instructions to your existing agent. Once the account has registered the project, the web page can ask the same [PGS CLI](./docs/agent-guide.md#编译端-pgs-cli) to check the CLI version, SDK and bound device separately. This does not start a build, install software or capture the screen.

Development builds also support [one screenshot at a time](./docs/user-guide.md#单次截图) with the same grant or a screenshot-only grant. Unless full control is active, the USB host approves each frame and its destination. The build account processes the pixels for both web previews and agent requests. A preview is not automatically sent to an AI conversation.

With matching development firmware, [single-app deployment](./docs/user-guide.md#单应用部署) executes the verified plan under full control; otherwise the USB host reviews each installation, rollback or launch separately. Transferring a signed package is not approval to install it. Updating the workstation alone does not enable this on older firmware.

A build-only host needs the restricted CLI, not the desktop app or a second BoardDuet service. Give the agent this prompt, replacing the placeholders:

> Read https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/docs/agent-setup.md and follow it on this build server. The USB host is [host or SSH alias] and the board alias is [escreen-191]. Check existing connections first. Choose the correct SSH direction, set up the restricted CLI, and tell me which steps need the board operator. Verify read-only access. Do not overwrite credentials, print secrets, reboot, or flash.

Use automatic pairing if the USB host can SSH into the build server. If SSH works only in the opposite direction, use a dedicated profile and local forwarding to the Linux USB host. See the [setup guide](./docs/agent-setup.md), [CLI reference](./docs/agent-guide.md) and [Agent Skill](./integrations/skills/boardduet/SKILL.md).

![BoardDuet showing Agent notices separately from system approvals with simulated devices](./docs/images/agent-notices.png)

## Stop and upgrade

Closing the browser does not stop the service. Wait for flashing to finish, then choose **设备设置 → 退出服务** (Settings → Stop service) or run `systemctl --user stop boardduet` on the server. Repeat the installation command using the same account and state directory to retain your password and settings.

[Security](./SECURITY.md) · [Build from source](./CONTRIBUTING.md#从源码运行) · [MIT license](./LICENSE) · [Third-party notices](./THIRD_PARTY_NOTICES.md)

## Preview builds

<details>
<summary>For testing only: show commands for the latest preview</summary>

**Preview builds may be unstable. Do not use them on production devices.** These commands select only pre-releases. Check the target version before switching back to a stable build.

**Windows 11 x64 · PowerShell**

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.ps1))) -Preview
```

**macOS / Ubuntu desktop**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --preview
```

**Ubuntu server**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/scripts/install/install.sh | bash -s -- --server --preview
```

</details>
