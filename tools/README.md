# 随附烧录工具

BoardDuet 直接调用本目录下与运行平台匹配的程序，不需要将它们添加到 PATH。项目的 MIT 许可证不覆盖第三方二进制。

| 目录 | Fastboot | Rockchip upgrade_tool | 其他运行文件 |
| --- | --- | --- | --- |
| `windows/` | 35.0.2 | 2.36 | `AdbWinApi.dll`、`AdbWinUsbApi.dll`、`config.ini` |
| `macos/` | 35.0.2 | 2.13 | Intel 和 Apple 芯片通用二进制、`config.ini` |
| `linux-x86_64/` | 35.0.2 | 2.36 | `config.ini` |

## 来源和校验

- Fastboot 与 Windows USB 库来自 Android SDK Platform Tools 35.0.2：[Windows](https://dl.google.com/android/repository/platform-tools_r35.0.2-win.zip)、[macOS](https://dl.google.com/android/repository/platform-tools_r35.0.2-darwin.zip)、[Linux](https://dl.google.com/android/repository/platform-tools_r35.0.2-linux.zip)。各目录保留对应归档的完整 `NOTICE.txt`，文件名为 `platform-tools.NOTICE.txt`。并非声明中所有组件都随包分发。
- Rockchip 工具来自板卡 SDK 的 `upgrade_tool_v2.36.zip`、`upgrade_tool_v2.13_for_mac.zip`、`upgrade_tool_v2.36_for_linux.zip`，二进制未在源码树中改写。配置开启实时输出并关闭厂商日志。授权范围见[第三方声明](../THIRD_PARTY_NOTICES.md)。
- 每个子目录下的 `SHA256SUMS` 固定源码中的文件摘要。在对应目录执行 `sha256sum -c SHA256SUMS`（macOS 用 `shasum -a 256 -c SHA256SUMS`）。构建脚本只收集清单对应平台的白名单文件，在打包前验证摘要。最终安装包另有校验和。
- 升级工具时，先核对上游来源与授权、目标架构、运行库和版本，更新原始声明与摘要，再运行打包测试。不要直接把整个 SDK、日志、USB 驱动或固件放入本目录。

验证版本用 `fastboot --version` 和 `upgrade_tool -v`，不需要连接开发板。ADB 及系统 USB 驱动需按需安装，手动配置的可信目录优先于内置程序。
