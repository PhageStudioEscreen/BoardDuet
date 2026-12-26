> **预览版可能不稳定，请勿用于生产设备。** 本版用于 PGS escreen 191 的三平台部署和实板验收。更新脚本需要显式选择预览版：Windows PowerShell 使用 `-Preview`，macOS / Ubuntu 使用 `--preview`。参见 [预览版安装命令](https://github.com/PhageStudioEscreen/BoardDuet#预览版)。

## BoardDuet v0.9.1 · PGS escreen 191

### 从 v0.9.0 升级

v0.9.0 还不能在应用内安装更新。请先等烧录结束，在「设备设置 → 退出服务」关闭旧版；使用 systemd 的用户先执行 `systemctl --user stop boardduet`。保留原账户与状态目录，使用[一键安装命令](https://github.com/PhageStudioEscreen/BoardDuet#一键安装或升级)或手动下载下方附件，安装后确认「软件更新」显示 v0.9.1。

### 本版变化

- **应用内升级**：在本机「设备设置 → 软件更新」检查新版，确认后下载、校验、安装并重启。升级前复核设备空闲状态；新版本启动验证失败时尝试回滚。DEB 安装与回滚需要系统授权。
- **正式版与预览版分开**：安装脚本默认只选正式版。工作台可提示预览版，但会标明不稳定风险，切换通道和确认后才安装。
- **编译机 Agent**：新增[部署与配对指南](https://github.com/PhageStudioEscreen/BoardDuet/blob/v0.9.1/docs/agent-setup.md)，覆盖接板机自动配对、编译机主动 SSH 连接和只读验证。

### 选择附件

| 平台 | 下载 |
| --- | --- |
| Windows 11 x64 | `BoardDuet-Windows-x86_64.exe` |
| Mac mini 等 Apple 芯片设备 | `BoardDuet-macOS-arm64.zip` |
| Intel Mac | `BoardDuet-macOS-x86_64.zip` |
| Ubuntu / Debian x86_64 | `BoardDuet-Linux-x86_64.deb`，便携版可选 `.tar.gz` |
| 编译服务器（可选） | `rkctl-remote.zip`，包含 CLI、手册与 Skill |

手动下载请核对本次发布的 `SHA256SUMS`。Windows 和 macOS 暂无商业签名或 Apple 公证。当前目标为 191 eMMC，229 未适配。自动化测试不替代[实板验收](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/TODO.md)。
