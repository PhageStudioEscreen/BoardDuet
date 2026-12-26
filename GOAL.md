# BoardDuet · 目标

[待办与验收](TODO.md) · [完成证据](DONE.md) · [用户手册](docs/user-guide.md) · [Agent 手册](docs/agent-guide.md)

## 0.9.0 预览：只做 PGS escreen 191

希望接板人下载独立版即可打开工作台，不需要 Python、SDK 或手动设置 PATH。编译和 Agent 可以留在 Linux 服务器，硬件操作只在接板端执行。人和 Agent 看到同一个目标、镜像摘要、审批和执行结果。

| 范围 | 判定标准 |
| --- | --- |
| P0 · 主路径 | RK3506 / 191 eMMC。核对 ADB → 获准后切换 Loader → 等待唯一绑定的 Rockusb → 预览 boot → 接板人审批或限时授权 → upgrade_tool 写入与复位 → 串口启动记录、ADB 版本及业务测试分开判断。 |
| P1 · 协作 | 提供 191 档案、独立 Agent 客户端、Skill 与可复制命令；重试沿用原请求号，错误目标、摘要变化、超容量和未授权操作不能直接写入。 |
| P1 · 发布 | 公开组织仓库 [PhageStudioEscreen/BoardDuet](https://github.com/PhageStudioEscreen/BoardDuet)。先试构建，阶段验收后发布 GitHub Pre-release；五个桌面附件、一个 Agent 包和校验清单来自同一提交。 |
| P2 · 体验 | 优先展示 191、ADB、Rockusb 和风险提示；提供清晰的首次接板指引、品牌图标、界面示例和可复现的故障说明。 |

## 升级策略

默认安装正式版，绝不回退到预览版。脚本指定预览参数，或在工作台切换预览通道并确认风险，才允许安装预览版。提醒与安装分开，任何通道都不静默升级。写入设备期间不切换版本。

## 交付边界

- 先 191；229 SD 卡档案待硬件与 SDK 就绪后另行验收。固定档案不等于硬件自动识别。
- Fastboot 只保留已有兼容入口，不作为发布主线。不扩展到 Lyra、SPI NAND、AMP 或其他通用板卡。
- 预览前验证源码、模拟设备、真实 SDK 文件与打包；预览后才在 Windows、macOS、Linux 部署并实板验收。模拟结果不代表实板通过。
- 发布预览、切换仓库公开、发布稳定版是不同动作。仓库已公开，第三方分发范围另行核对。
