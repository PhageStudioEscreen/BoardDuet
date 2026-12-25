# BoardDuet · 已完成与验证证据

[目标](GOAL.md) · [待办与人工验收](TODO.md)

## 2026-12-25 · A 阶段实现，尚未实板验收

- 已迁移至 [PhageStudioEscreen/BoardDuet](https://github.com/PhageStudioEscreen/BoardDuet)，仓库 ID 1511140883、主分支与历史保留，仍为私有。更新检查与发布链接指向组织。
- 三平台内置 ADB / Fastboot 35.0.2、Windows 和 Linux upgrade_tool 2.36、macOS 2.44。Windows 附驱动包，Linux DEB 附 USB 规则。见[工具来源](tools/README.md)。
- [191 主线](docs/user-guide.md)：新增别名默认值、预期布局及普通镜像容量检查、引导链等操作接板端确认。保留既有别名与 Fastboot 兼容。界面显示档案、主用/兼容模式、容量及平台接板提示；使用统一网页和 Linux 桌面图标。
- [Agent Skill](integrations/skills/boardduet/SKILL.md) 已通过格式校验。新增 devices wait --mode rockusb；模拟测试覆盖无设备、歧义、错板、超容量和高风险审批。
- [CI](.github/workflows/ci.yml) 与[桌面工作流](.github/workflows/release.yml)已配置；试构建默认不发布。预览版由维护者在验收后明确选择。
- 本机 Ubuntu 22.04、CPython 3.12：离线测试 75 通过、Windows 专属 1 跳过；Chromium 7 通过。未连接或写入实板。
