# BoardDuet

[中文](README.md) · [Acceptance checklist](TODO.md) · [Build evidence](DONE.md) · [Agent skill](integrations/skills/boardduet/SKILL.md)

BoardDuet lets a developer and a command-line agent share one physical embedded board. The computer connected to USB owns the device. A build server can send firmware and follow the same job over a paired SSH tunnel. Your existing SDK still builds the images.

**0.9.0 preview candidate:** PGS escreen 191, RK3506, eMMC. The normal path is ADB → Loader → Rockchip upgrade_tool → serial and ADB verification. The 229 SD layout is not supported. Fastboot is a compatibility option. Cross-platform physical tests are pending.

![BoardDuet showing simulated serial output and a boot-only selection](docs/images/workstation.png)

## One-line install or upgrade

Quit the running service first. These commands execute [PowerShell](install.ps1) or [Bash](install.sh) from this repository. By default these commands select the highest complete **stable release only** and check SHA-256. If there is no stable release, they stop instead of installing a preview.

Windows 11 x64 (PowerShell):

```powershell
irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1 | iex
```

macOS (Apple silicon or Intel) and Ubuntu desktop (x86_64):

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash
```

On Ubuntu, run as a regular user. The installer uses sudo for the DEB, udev and USB/serial groups. For a headless Ubuntu server replace the final `bash` with `bash -s -- --server` to enable a localhost-only systemd user service with lingering.

**Preview builds may be unstable.** To explicitly select the newest pre-release, use the following commands. Add `--server` after `--preview` for an Ubuntu user service.

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.ps1))) -Preview
```

```bash
curl -fsSL https://raw.githubusercontent.com/PhageStudioEscreen/BoardDuet/main/install.sh | bash -s -- --preview
```

Starting with 0.9.1, the local desktop update panel can show preview warnings alongside stable releases. Installation is never automatic. Switching to Preview and confirming the warning are required for preview installation. Users on 0.9.0 need the installer once to get this feature.

## First run

1. When a [preview](https://github.com/PhageStudioEscreen/BoardDuet/releases) is available, verify its SHA256SUMS. Choose the Windows x64 executable, the macOS app ZIP for your processor, or the Linux x86_64 DEB / tarball. Desktop packages include Python, ADB, Fastboot and upgrade_tool. Windows and macOS packages are not commercially signed or notarized.
2. Open the app on the USB host and set the first password at [localhost](http://127.0.0.1:8765/) before opening network access. Never expose the management port to the public internet.
3. Select **检测设备** (detect) and **设备设置** (settings). Windows driver archives and Linux USB rules are available under **设备工具与路径**. The DEB installs the rules. macOS usually needs no additional ADB driver.
4. Bind the serial port, ADB serial and Rockusb identity separately while the same test board is in each mode. The profile is not proof of hardware identity. Use only one Rockusb device.

## Working with an agent

After pairing through the advanced SSH panel, start with read-only checks on the build host:

```sh
export RK_BOARD=escreen-191 RK_SESSION=build-a
RK="$HOME/.local/bin/rkctl-remote"
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
```

Use the alias actually saved on the workstation. A preview does not write to the device. Check the target, partitions and hashes before approving any write. For a kernel-only change select **boot only**. Only boot and rootfs are eligible for time-limited automatic flashing. Shell access is a separate permission and can modify data. After a disconnect, find the original request rather than submitting a new write. Verify startup and application behavior separately.

See [security](SECURITY.md), [license](LICENSE) and [third-party notes](THIRD_PARTY_NOTICES.md).
