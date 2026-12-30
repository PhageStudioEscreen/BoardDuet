# BoardDuet 第三方组件与外部工具

[MIT 许可](./LICENSE)适用于 BoardDuet 自有代码，不改变下列组件的许可。随附的原始声明和许可文本应与对应组件一起保留。

## 仓库内的离线终端

| 组件 | 版本 | 许可与来源 |
| --- | --- | --- |
| [@xterm/xterm](https://www.npmjs.com/package/@xterm/xterm/v/6.0.0) | 6.0.0 | [MIT](./web/vendor/xterm.LICENSE)，含终端样式 |
| [@xterm/addon-fit](https://www.npmjs.com/package/@xterm/addon-fit/v/0.11.0) | 0.11.0 | [MIT](./web/vendor/addon-fit.LICENSE) |

## 离线模拟器

[noVNC 1.7.0](https://github.com/novnc/noVNC/tree/v1.7.0)（[MPL-2.0、附带许可与作者](web/vendor/novnc.LICENSE)）仅在打开模拟预览时加载。可获取[对应未修改的源码](https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz)，在解包目录使用 esbuild 0.25.12 从 `core/rfb.js` 以 `--bundle --format=esm --target=es2022 --minify --legal-comments=inline` 生成 `novnc.mjs`。Xvfb 和 x11vnc 使用 Linux 系统已有版本，不包含在本软件包中。

## 桌面独立版

原生构建包含 [CPython](https://www.python.org/psf/license/) 运行时、[PyInstaller 启动程序](https://pyinstaller.org/en/stable/license.html)（GPL 及其打包例外）和 [certifi](https://pypi.org/project/certifi/)（MPL-2.0，供 GitHub HTTPS 证书校验）。构建时从实际使用的 Python 与安装包复制版权和许可文本到程序资源的 `licenses/`，不改变这些组件的许可。

## 工作台运行依赖

源码安装使用 [requirements.txt](./requirements.txt)。Python 兼容包从对应 wheel 复制运行文件和许可文本，保留在 `*.dist-info/` 或其 `licenses/` 下。下表链接指向对应版本的上游下载页（含源码）。受限 Agent 单文件客户端只使用 Python 标准库。

| 组件 | 许可 |
| --- | --- |
| [pySerial 3.5](https://pypi.org/project/pyserial/3.5/#files) | BSD-3-Clause；wheel 未包含完整文本，另附[上游许可](./licenses/pyserial.LICENSE) |
| [simple-websocket 1.1.0](https://pypi.org/project/simple-websocket/1.1.0/#files) | MIT |
| [wsproto 1.3.2](https://pypi.org/project/wsproto/1.3.2/#files) | MIT |
| [h11 0.16.0](https://pypi.org/project/h11/0.16.0/#files) | MIT |
| [AsyncSSH 2.25.0](https://pypi.org/project/asyncssh/2.25.0/#files) | EPL-2.0 OR GPL-2.0-or-later；按 EPL-2.0 分发，保留源码、LICENSE 和 COPYRIGHT |
| [cryptography 48.0.1](https://pypi.org/project/cryptography/48.0.1/#files) | Apache-2.0 OR BSD-3-Clause |
| [CFFI 2.1.1](https://pypi.org/project/cffi/2.1.1/#files) | MIT-0 |
| [pycparser 3.0](https://pypi.org/project/pycparser/3.0/#files) | BSD-3-Clause |
| [typing_extensions 4.16.0](https://pypi.org/project/typing-extensions/4.16.0/#files) | PSF-2.0 |

原生 wheel 可能包含静态链接组件，另附 [OpenSSL](./licenses/OpenSSL.LICENSE) 和 [libffi](./licenses/libffi.LICENSE) 许可。更换依赖版本、构建来源或架构后需要重新核对随包声明。

## 随附烧录工具

- **ADB、Fastboot 35.0.2 和 Windows USB 动态库**：取自 Android SDK Platform Tools，原始声明见对应平台目录内的 `platform-tools.NOTICE.txt`。参见 [AOSP Fastboot 源码](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fastboot/)和 [Android SDK 条款第 3.4、3.5 条](https://developer.android.com/studio/terms)。单独开源的组件按其自身许可处理，不能把整个 SDK 视为可自由再分发。
- **Rockchip upgrade_tool**：Windows / Linux 2.36，macOS 2.44。工具版权归 Rockchip 等权利人所有。具体来源见[工具清单](./tools/README.md)。SDK 压缩包未附独立再分发条款；不能推定另一个 [rkbin 仓库的许可](https://github.com/rockchip-linux/rkbin/blob/master/LICENSE)覆盖这些版本。公开分发前应确认相应授权。
- **Windows USB 驱动包**：Rockchip DriverAssitant 5.13 和 Google USB Driver r13，保留原始 ZIP，具体来源见[工具清单](./tools/README.md)。工作台提供下载，不自动执行安装程序。
- 以上文件不属于 BoardDuet 的 MIT 授权范围。打包仅包含目标平台所需的程序、库、USB 支持文件、声明和配置。厂商手册、固件、编译环境和 AI 模型均不随包分发。
