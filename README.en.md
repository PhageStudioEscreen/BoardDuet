# BoardDuet

[中文](./README.md) · [Install](#one-line-install-or-upgrade) · [User guide (Chinese)](./docs/user-guide.md) · [Downloads](https://github.com/PhageStudioEscreen/BoardDuet/releases)

BoardDuet lets developers and AI agents share a physical board. Monitor serial output, debug over ADB, and review Rockchip firmware writes in your browser. The current target is **PGS escreen 191 (RK3506, eMMC)**. The 229 is not supported yet.

## One-line install or upgrade

Run **one** command on the computer connected to the board. Desktop packages include ADB, Fastboot and `upgrade_tool`. No GitHub login, repository checkout or Android SDK is required.

The installer checks SHA-256 and installs the latest **stable release only**. If you see `No stable release`, there is no complete stable package for your platform. For testing, see [Preview builds](#preview-builds) at the end.

### Windows 11 x64

Run in PowerShell. The installer starts BoardDuet and creates a desktop shortcut.

```powershell
irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1 | iex
```

### macOS or Ubuntu desktop

Run in Terminal. macOS automatically selects Apple silicon or Intel and installs to `~/Applications`. Ubuntu x86_64 installs a DEB with an application menu entry.

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash
```

### Ubuntu server

Run as a regular user on an x86_64 server. The systemd user service listens on localhost and continues running after SSH logout.

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --server
```

On your own computer, run `ssh -N -L 18765:127.0.0.1:8765 user@server` with your SSH account and server address. Keep the connection open and visit [http://127.0.0.1:18765](http://127.0.0.1:18765/).

> Ubuntu requires curl and system Python 3. The installer requests sudo when needed and configures USB rules and user groups. Do not run the whole command as root. Sign out and back in after group changes.

Review the [PowerShell](./install.ps1) or [Bash](./install.sh) script before running it. For manual installation, download a [release asset](https://github.com/PhageStudioEscreen/BoardDuet/releases) for your platform, not the source archive.

## First run

1. **Set a password.** Desktop installs open the [local workbench](http://127.0.0.1:8765/). For a remote server, use the forwarded address above. Never expose the management port to the public internet.
2. **Bind the board.** Choose **检测设备** (Detect) → **设备设置** (Settings). Bind ADB while the system is running and Rockusb when the same board is in Loader mode. For serial monitoring, select the port and baud rate. Windows drivers are under **设备工具与路径** (Device tools and paths).
3. **Optional: connect an agent.** Use the advanced SSH pairing panel under **远程连接** (Remote connection). BoardDuet deploys the restricted CLI automatically. Access starts read-only. See the [agent guide](./docs/agent-guide.md).

![BoardDuet showing simulated serial output, ADB status and a boot-only selection](./docs/images/workstation.png)

## Stop and upgrade

Closing the browser does not stop the service. Wait for flashing to finish, then choose **设备设置 → 退出服务** (Settings → Stop service) or run `systemctl --user stop boardduet` on the server. Repeat the installation command using the same account and state directory to retain your password and settings.

[Security](./SECURITY.md) · [Build from source](./CONTRIBUTING.md#从源码运行) · [MIT license](./LICENSE) · [Third-party notices](./THIRD_PARTY_NOTICES.md)

## Preview builds

<details>
<summary>For testing only: show commands for the latest preview</summary>

**Preview builds may be unstable. Do not use them on production devices.** These commands select only pre-releases. Check the target version before switching back to a stable build.

**Windows 11 x64 · PowerShell**

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1))) -Preview
```

**macOS / Ubuntu desktop**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --preview
```

**Ubuntu server**

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --server --preview
```

</details>
