# BoardDuet · 已完成与验证证据

[目标](GOAL.md) · [待办与人工验收](TODO.md)

## 2026-12-25 · A 阶段实现，尚未实板验收

- 已迁移至 [PhageStudioEscreen/BoardDuet](https://github.com/PhageStudioEscreen/BoardDuet)，仓库 ID 1511140883、主分支与历史保留，仍为私有。更新检查与发布链接指向组织。
- 三平台内置 ADB / Fastboot 35.0.2、Windows 和 Linux upgrade_tool 2.36、macOS 2.44。Windows 附驱动包，Linux DEB 附 USB 规则。见[工具来源](tools/README.md)。
- [191 主线](docs/user-guide.md)：新增别名默认值、预期布局及普通镜像容量检查、引导链等操作接板端确认。保留既有别名与 Fastboot 兼容。界面显示档案、主用/兼容模式、容量及平台接板提示；使用统一网页和 Linux 桌面图标。
- [Agent Skill](integrations/skills/boardduet/SKILL.md) 已通过格式校验。新增 devices wait --mode rockusb；模拟测试覆盖无设备、歧义、错板、超容量和高风险审批。
- [CI](.github/workflows/ci.yml) 与[桌面工作流](.github/workflows/release.yml)已配置；试构建默认不发布。预览版由维护者在验收后明确选择。
- 本机 Ubuntu 22.04、CPython 3.12：离线测试 75 通过、Windows 专属 1 跳过；Chromium 7 通过。未连接或写入实板。

### A 阶段试构建与离线联调

| 项目 | 证据与结论 |
| --- | --- |
| 远端试构建 | [Desktop packages #51771365757](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51771365757)，提交 `aff42a5`，preview=false。Windows x64、macOS Intel / ARM64、Ubuntu x86_64 原生构建及成品冒烟均通过，汇总成功。没有创建 Release。 |
| 下载核验 | [Actions 汇总包](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51771365757/artifacts/17843315524) 有保留期限。下载后核对 GitHub 提供的外层摘要和内部 SHA256SUMS，五个桌面包及 rkctl-remote.zip 全部匹配。Linux tar 包在本机再次通过启动、登录、工具版本及退出检查。DEB 版本 0.9.0，包含图标和 USB 规则。 |
| 持续集成 | 首次 CI 因 pip 参数内冒号导致 YAML 解析失败，已在 `54735d0` 修复（仅 CI 文件）。[Offline checks #51771428030](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51771428030) 含单元、集成及浏览器测试，已通过。 |
| SDK 只读验证 | 实际 191 eMMC 分区表、boot 7,138,816 B 和 rootfs 506,462,208 B 识别正常。现有两份版本化构建清单（boot / boot + rootfs）均通过摘要与暂存预检。229 SD 分区表被拒绝，错误码 WRONG_LAYOUT。 |
| Agent 模拟联调 | 临时 TLS 配对、真实单文件 CLI、真实 191 boot 文件；等待绑定设备、上传、核对摘要、请求审批、模拟 DI 和 RD、同请求号重试、查任务和模拟内核版本核验通过。硬件调用使用 FakeTools，未真实重启或写入。 |
| P2 第一轮 | [英文入口](README.en.md)、[工作台界面示例](docs/images/workstation.png)已加入。截图来自真实网页，串口及设备数据为模拟输入。 |

本阶段只确认能构建、能启动、模拟链路能工作。尚未在物理设备上验证驱动、权限、模式切换或烧录，亦未执行预览发布分支。

## 2026-12-25 · B 阶段私有预览版已发布

- [发布工作流 #51772786338](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51772786338) 四个原生构建和汇总发布均成功。[v0.9.0](https://github.com/PhageStudioEscreen/BoardDuet/releases/tag/v0.9.0) 指向 3786650，标记为 Pre-release，非草稿。仓库仍为私有。
- 使用 GitHub CLI 从 Release 重新下载全部七个附件，五个桌面包和一个 Agent 包均通过随附 SHA256SUMS 校验。请按[三平台下载说明](docs/download-0.9.0.md)使用发布附件，不混用 A 阶段试构建文件。
- 按维护者安排先发预览，再分机验收；人工体验、驱动与 191 实板结果仍待记录。

## 2026-12-26 · 公开仓库一键部署

- [安装入口](README.md#一键安装或升级)不需要 GitHub 登录。Windows PowerShell 与 macOS / Ubuntu Bash 脚本动态选择当前平台最高的完整发布版本，包括预览版；校验后安装。
- [四平台原生测试](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51892552627) 在 Windows Server 2025、macOS 15 ARM64 / Intel、Ubuntu 22.04 上各安装两次 v0.9.0，再隔离启动，检查登录、工具版本及退出。未替代 Windows 11 真机、桌面交互或实板验收。
- 本地离线测试 78 通过，1 项 Windows 专属测试跳过。模拟覆盖版本排序、跳过草稿与不完整发布、摘要错误拒绝安装、服务器用户服务配置和已有自定义服务保护；未在用户服务器上修改 sudo 权限或启用服务。

## 2026-12-26 · 0.9.1 升级候选（不等于已发布）

- 脚本改为默认只选正式版；Windows 显式传 `-Preview`、macOS / Linux 传 `--preview` 才安装最新预览版。只有预览时，默认命令停止并提示，不静默切换。网页也区分两种通道；提醒预览版时标明可能不稳定，安装需明确确认。
- 新增本机管理页安装、版本重查、下载校验、设备空闲复核、独立升级助手、重启与版本健康检查、失败回滚。源码版和远程管理仅提供下载。v0.9.0 需要先通过脚本或手动安装具备此功能的新版。
- [原生测试 #51898432371](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51898432371)：Windows x64、macOS Intel / ARM64、Linux 便携版均在隔离目录实际运行替换、重启、配置保留和故意制造版本不符后的回滚测试。只生成候选附件，不创建 Release。
- 本机 Chromium + Linux 独立版：以新代码生成临时低版本 0.8.9（未发布），通过真实 GitHub 接口检查正式版、看到预览警告、切换通道并确认，下载实际 v0.9.0，重启后按原密码登录，助手状态 updated。首次复测暴露助手运行时依赖原可执行文件，已改用独立副本并重测通过。
- 本机离线测试 86 通过、Windows 专属 1 项跳过；浏览器 8 通过。DEB 系统授权、回滚与 systemd 重启使用模拟验证，仍需实际部署环境验收。

## 2026-12-26 · v0.9.1 正式发布

- [GitHub 最新正式版 v0.9.1](https://github.com/PhageStudioEscreen/BoardDuet/releases/tag/v0.9.1) 指向 `1538f2f`，非预览、非草稿。v0.9.0 保持预览状态。
- [正式发布工作流](https://github.com/PhageStudioEscreen/BoardDuet/actions/runs/51903083242)：四个原生构建、启动、替换和故障回滚测试通过。五个桌面附件、一个 Agent 包及 SHA256SUMS 已上传。回下载后核对七个 GitHub 摘要及清单中的六项，全部匹配。
- 使用真实 Linux v0.9.0 在临时状态目录请求更新，识别出 v0.9.1 和两个 Linux 下载链接。公开默认脚本选中 v0.9.1 DEB，并通过隔离解包比对。正式版 Linux 便携包启动、首次密码、内置工具版本和退出测试通过。未在用户主机安装或写板。
