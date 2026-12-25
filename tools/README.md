# 随附设备工具

BoardDuet 直接调用本目录下与运行平台匹配的程序，不需要将它们添加到 PATH。项目的 MIT 许可证不覆盖第三方二进制。

| 目录 | ADB / Fastboot | Rockchip upgrade_tool | 其他运行文件 |
| --- | --- | --- | --- |
| `windows/` | 35.0.2 | 2.36 | `AdbWinApi.dll`、`AdbWinUsbApi.dll`、`config.ini`、两个 USB 驱动 ZIP |
| `macos/` | 35.0.2 | 2.44 | Intel 和 Apple 芯片通用二进制、`config.ini` |
| `linux-x86_64/` | 35.0.2 | 2.36 | `config.ini`、`70-boardduet.rules` |

## 来源和校验

- ADB、Fastboot 与 Windows USB 库来自 Android SDK Platform Tools 35.0.2：[Windows](https://dl.google.com/android/repository/platform-tools_r35.0.2-win.zip)、[macOS](https://dl.google.com/android/repository/platform-tools_r35.0.2-darwin.zip)、[Linux](https://dl.google.com/android/repository/platform-tools_r35.0.2-linux.zip)。各目录保留对应归档的完整 `NOTICE.txt`，文件名为 `platform-tools.NOTICE.txt`。并非声明中所有组件都随包分发。
- Windows 的 `adb.exe` 与原 RK-Bench 的 Android 目录、Google 35.0.2 归档中的文件一致。为保持三平台版本一致，不混用 RKDevTool 或 [Luckfox 登录指南](https://wiki.luckfox.com/Luckfox-Lyra/Login/)提供的另一套 ADB。
- `DriverAssitant_v5.13.zip` 来自 RK3506 SDK，与 [Luckfox Lyra 烧录指南](https://wiki.luckfox.com/Luckfox-Lyra/Getting-Started/overview/)指向的 [Luckfox 驱动包](https://github.com/LuckfoxTECH/luckfox-aura-docs/releases/download/v0.0.1/DriverAssitant_v5.13.zip) 摘要一致。含 Rockusb、ADB 驱动和安装程序。
- [Google USB Driver r13](https://dl.google.com/android/repository/usb_driver_r13-windows.zip) 与原 RK-Bench 的 Android/driver 目录解压内容一致。只用于 INF 支持的硬件 ID，不替代 Rockusb 驱动。
- Linux 规则按 RK3506 U-Boot、Rockchip USB gadget 和常见 Google Fastboot 的 VID/PID 匹配，授予活动本地会话及 plugdev 组访问权限，不开放全局写入。
- Rockchip Windows 和 Linux 工具来自板卡 SDK 的 `upgrade_tool_v2.36.zip`、`upgrade_tool_v2.36_for_linux.zip`。macOS 使用 [Luckfox Lyra 官方烧录页](https://wiki.luckfox.com/zh/Luckfox-Lyra/Getting-Started/Image-flashing/)的 [2.44 通用版](https://wiki.luckfox.com/zh/assets/files/upgrade_tool_v2.44_for_mac-d34c9648a1c9bd0e965d598dc3183b67.zip)（ZIP SHA-256：`a6652ed71c2feeef5ccf54dacc0dda3104b1b0caa534bc0b5a00760138dfa80c`）。各平台仅提取原始程序，配置开启实时输出并关闭厂商日志。授权范围见[第三方声明](../THIRD_PARTY_NOTICES.md)。
- 每个子目录下的 `SHA256SUMS` 固定源码中的文件摘要。在对应目录执行 `sha256sum -c SHA256SUMS`（macOS 用 `shasum -a 256 -c SHA256SUMS`）。构建脚本只收集清单对应平台的白名单文件，在打包前验证摘要。最终安装包另有校验和。
- 升级工具时，先核对上游来源与授权、目标架构、运行库和版本，更新原始声明与摘要，再运行打包测试。不要直接把整个 SDK、日志、未经核对的驱动或固件放入本目录。

验证版本用 `adb version`、`fastboot --version` 和 `upgrade_tool -v`，不需要连接开发板。手动配置的可信目录优先于内置程序。
