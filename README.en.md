# BoardDuet

[中文](./README.md) · [Agent setup](#build-server-agent-setup) · [Install](#one-line-install-or-upgrade) · [User guide (Chinese)](./docs/user-guide.md) · [Downloads](https://github.com/PhageStudioEscreen/BoardDuet/releases)

BoardDuet lets developers and AI agents share a physical board. Monitor serial output, debug over ADB, and review Rockchip firmware writes in your browser. The current target is **ESCREEN 1.91‘ (RK3506, eMMC)**. The 229 is not supported yet.

> **Development build only**: the existing paired CLI can send text and screenshots without a separate model or API key. With [proposal-only access](./docs/user-guide.md#让-ai-准备由你决定是否更新), it can stage firmware for your review without shell access or automatic flashing. Use matching workbench and client versions.

The [development wizard](./docs/user-guide.md#开发环境) offers app-only development or a complete RK3506 SDK. Choose where to work and check SDK updates independently of BoardDuet releases. Neither operation flashes the keyboard.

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

On your own computer, run `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:29191:127.0.0.1:29191 user@server` with your SSH account and server address. Keep the connection open and visit [http://127.0.0.1:29191](http://127.0.0.1:29191/).

If the port is busy, BoardDuet chooses and remembers another one. Desktop builds open the actual address. On a server check `journalctl --user -u boardduet -n 10` and use the same port on both sides of the tunnel and in the browser.

> Ubuntu requires curl and system Python 3. The installer requests sudo when needed and configures USB rules and user groups. Do not run the whole command as root. Sign out and back in after group changes.

Review the [PowerShell](./scripts/install/install.ps1) or [Bash](./scripts/install/install.sh) script before running it. For manual installation, download a [release asset](https://github.com/PhageStudioEscreen/BoardDuet/releases) for your platform, not the source archive.

## First run

**No keyboard yet?** Open the simulator on Home. The live/simulator selector reuses the connected project. A private virtual sound card sends simulated audio to the browser, even on a headless Linux host. For sound on Ubuntu, install `pulseaudio`, `pulseaudio-utils` and `libasound2-plugins` on the build host. Approved Copilot sessions can request a preview, return to the physical screen and signal that a feature is ready for review. See the [preview guide](./docs/user-guide.md#不接键盘先用模拟器).

1. **Sign in.** Open the [local workbench](http://127.0.0.1:29191/) and sign in with GitHub. No separate account or OAuth configuration is required. On upgrade, sign in directly with GitHub; no previous password is needed. For a remote server, use the forwarded address above. Never expose the management port to the public internet.
2. **Connect the keyboard by USB.** The screen needs no separate cable. On the computer with the keyboard, open [VIA](https://via.phagestudio.cn/), select the keyboard and enable **USB HUB** under **通用配置** (General settings). [See the switch](./web/via-usb-hub.png).
3. **Check the device.** On Home, choose **开始连接 → 检测设备** (Start → Detect), check the ADB identifier, then choose **确认绑定并继续** (Bind and continue). For firmware flashing, **重启并绑定** restarts the screen in Loader mode, identifies the download device and restores ADB without flashing. Choose **暂不绑定** to skip this for preview or application development. Serial is only needed for advanced debugging.
4. **Set up development.** Follow the main button at the bottom right to connect the Linux build host, review and approve device access, and select the trusted EScreen project. After the checks pass, choose **完成，继续开发** and paste the instructions into VS Code’s built-in Copilot. Home shows where to resume if you close the guide.

![BoardDuet development build: guided keyboard setup, AI handoff and update status](./docs/images/home.png)

**[App workspace](./docs/user-guide.md#应用工作区)**: With only the keyboard connected, inspect installed apps and confirm uninstalls locally, without a compiler or agent grant. When a project is attached, switch between **开发工程** (project) and **实机应用** (installed). Expand one app in the tree to compare the checkout and installed versions. Run the checkout in the simulator or launch the installed version on the keyboard without replacing it. Choose **继续开发** to continue, or describe a new app. Copilot can choose both display names and a unique folder name. No drafts are saved. The simulator follows the selected app. Under Full control, development can interrupt a foreground game or simulation without repeated prompts.

**[Live screen on the USB host](./docs/user-guide.md#本机实时预览)**: the signed-in local home view replaces the keyboard illustration with a 536 × 240 preview when the bound ADB device is online. Click the screen to focus it for navigation keys and left-button touch gestures. Preview settings default to Smooth at 30 FPS. Pause holds the last frame; Screenshot downloads it as a PNG. Frames stay between the keyboard and the local management page. This is separate from per-request project screenshots.

## Build server agent setup

**[Direct Linux connection](./docs/user-guide.md#直连-linux-编译机).** On the computer with the keyboard, continue from **连接编译机** (Connect build host) on Home. Use the same account as VS Code Remote - SSH. Verify the host fingerprint and review the account, device, permissions and duration before approving. Linux needs a non-root SSH login with Unix socket forwarding, Python 3.10+ and an existing EScreen checkout. Use **选择项目文件夹** to browse to that checkout and **信任并检查项目** to run its CLI. The check does not provision an SDK or flash the board. Review the development account’s public key in the guide before the first install. New apps share this identity. Updating a built-in app or taking over an existing app from another source requires selecting that app explicitly. Reconnecting the same account and keyboard restores the trusted checkout and checks it again with a fresh handle.

Already connected to a trusted Linux workstation? On the USB host, choose **连接管理 → 本机程序授权 → 开启受限通道** to reuse SSH without another login or full device sharing. Request [program access](./docs/agent-guide.md#独立程序授权) for a separate Linux account and approve it on the USB host. Use the resulting `--program` handle with `rkctl-remote` instead of the independent pairing flow below. Never give the program workstation credentials. Program access defaults to permanent after explicit approval. You can instead choose 1, 7, 30 or 365 days. A verified reconnect can reuse the approval, but always issues a new handle. Revoke access on the USB host, even while disconnected.

**New requests preselect Full control (完全接管), not automatic trust.** The USB host must first approve the account and bound device. One grant covers board commands, file exchange, screenshots, app deployment and firmware. Full control can modify device data, including automatic flashing of `boot` and `rootfs`. **Ask every time (每次询问)** prompts for each operation beyond diagnostics, serial observation and notices. The USB host can switch these modes or revoke access. Read-only and single-purpose grants remain available; existing grants are not upgraded. Use matching workstations, the single-file client and PGS CLI 0.4.0 or newer.

To exchange a test file without granting terminal access, choose [per-file approval](./docs/user-guide.md#逐个确认文件). The USB host approves each direction and file separately. The program cannot overwrite an existing file.

With a matching EScreen checkout, use the [home page check](./docs/user-guide.md#编译与设备) to select the build host, USB workstation and approved account separately. In direct mode, attach the trusted checkout on the USB computer. With two workstations, copy the setup instructions to your existing agent. Once the account has registered the project, the web page can ask the same [PGS CLI](./docs/agent-guide.md#编译端-pgs-cli) to check the CLI version, SDK and bound device separately. This does not start a build, install software or capture the screen.

Development builds also support [one screenshot at a time](./docs/user-guide.md#单次截图) with the same grant or a screenshot-only grant. Unless full control is active, the USB host approves each frame and its destination. Use the screenshot button on the live preview to save a local PNG without involving the build account. A preview is not automatically sent to an AI conversation.

With matching development firmware, [single-app deployment](./docs/user-guide.md#单应用部署) executes the verified plan under full control; otherwise the USB host reviews each installation, rollback or launch separately. Transferring a signed package is not approval to install it. Updating the workstation alone does not enable this on older firmware.

Only for independent pairing, give the agent the following prompt. Skip this if you already received a BoardDuet session command.

> Set up read-only access to [host or SSH alias], board [escreen-191]. Reuse a working connection. Otherwise follow https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/docs/agent-setup.md to set up the restricted CLI. Report the result and the next step for me. Do not replace credentials, print secrets, reboot or flash.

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
