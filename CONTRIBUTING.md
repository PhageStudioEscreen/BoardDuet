# 参与 BoardDuet 开发

用模拟设备提交最小复现；安全问题请按 [安全说明](./SECURITY.md) 私下报告。

涉及设备路由、Agent 授权或 PGS CLI 的修改，先看[硬件接入架构](./docs/architecture.md)，区分已经可用的接口和目标设计。

## 从源码运行

建议使用标准版 CPython 3.12，Windows 和 macOS 支持 3.11–3.14，Linux 支持 3.10–3.14。在项目根目录执行。

Linux / macOS：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/launch/BoardDuet.sh
```

Windows（PowerShell）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\scripts\launch\BoardDuet.bat
```

## 目录结构

以下命令在仓库根目录运行。根目录保留两份命令行入口：[本机 CLI](./rkctl.py) 和 [Agent 单文件客户端](./rkctl_remote.py)。安装脚本用于部署已发布的版本；调试当前源码请使用启动器，不要运行安装脚本。

| 目录 | 职责 |
| --- | --- |
| [boardduet/](./boardduet/) | Python 应用包。`__main__.py` 启动桌面工作台，`server.py` 处理网页请求，`backend.py` 统一调度本机设备。 |
| [web/](./web/) | [会话和登录](./web/session.js)、[主界面与终端](./web/app.js)、[固件与任务](./web/firmware.js)、[协作](./web/collaboration.js)、[连接和设备设置](./web/workstation.js)；第三方静态文件放在 `vendor/`。 |
| [tests/](./tests/) | 单元测试、集成测试和浏览器回归；`fakes.py` 模拟设备，`fixtures.py` 提供临时 HTTP 和 SSH 服务。 |
| [scripts/install/](./scripts/install/) | Windows、macOS 和 Linux 的在线安装与升级脚本。 |
| [scripts/launch/](./scripts/launch/) | 源码启动器及 Windows 命令行包装脚本。兼容包仍将对应平台的启动器放在压缩包根目录。 |
| [scripts/](./scripts/) | 独立版、兼容包的构建脚本与[构建依赖](./scripts/requirements-build.txt)。 |
| [integrations/](./integrations/) | 随远程客户端分发的 Agent 技能与接入资源。 |
| [packaging/](./packaging/) | 操作系统安装资源，例如 Linux 桌面入口。 |
| [docs/](./docs/) | 硬件接入架构、工作台使用手册、Agent 接入与命令参考。 |
| [tools/](./tools/) | 按平台隔离的 ADB、Fastboot、Rockchip 工具、USB 支持文件和随附声明；打包前检查摘要。 |
| [licenses/](./licenses/) | 需额外随包分发的第三方许可。 |

`docs/local/` 只放本地工作笔记，不纳入 Git 或分发包。公共文档请勿链接到这里。`dist/` 是本地构建输出，不提交。运行状态默认保存在用户目录 `~/.rkctl`，不要放进源码或分发包。新增运行模块或资源时，同步检查[兼容包白名单](./scripts/build_packages.py)和[独立版资源收集](./scripts/build_native.py)。

新增网页资源时更新 [Web 资源白名单](./boardduet/web_assets.py)，HTTP 服务、兼容包与原生冒烟测试共用此清单。登录脚本最后加载，在各面板注册完成后启动页面。认证用例使用临时状态目录，禁止提交真实浏览器 Cookie、设备授权文件和登录令牌。

## 测试

在激活的虚拟环境中运行：

```sh
python -m unittest discover -v
```

测试使用临时目录、模拟工具、回环端口和临时 SSH 服务，不需要开发板。Linux / macOS 上可选浏览器回归：

```sh
python -m pip install playwright
python -m playwright install chromium
python -m tests.browser_qa
```

不要把真实设备、密钥或固件设为自动化测试的默认输入。涉及烧录、远程授权或设备选择的修改，请覆盖拒绝路径、任务去重和断线恢复；未进行实板测试时请明确说明。

### 编译端 PGS CLI 联调

[单端 SSH 回归](tests/test_direct.py)使用普通 Linux 账户、临时 SSH 服务、Unix 套接字、模拟 ADB 和串口回环，不启动第二个工作台。跨仓测试还会验证直连临时入口、二进制取回、网页与命令行截图。设置下方测试包及公钥后，可再指定 `ESCREEN_TEST_UPGRADE_PACKAGE` 为同一测试源、同一应用的较新签名包，验证真实包管理器在临时根目录中的两次安装、模拟桌面交接及回滚。不要提供正式私钥或真实设备目录。

Linux 下可显式运行[跨仓测试](tests/pgs_cli_qa.py)。指定可信 EScreen 检出的编译端入口，不从浏览器接收路径。下面使用临时的 SSH、TLS 和模拟设备，不需要当前工作台或开发板。

[单次截图专项](tests/test_screen.py)用内存中的模拟显示层验证取帧、切换、拒绝、过期和撤销。跨仓专项另外验证网页两端和 Agent 对同一合成帧生成的 PNG 一致。用 `python -m unittest -v tests.test_screen tests.test_pgs_web` 检查授权和传输；模拟结果不证明实际面板、ADB 权限或 Windows 驱动已验收。

```bash
export ESCREEN_TEST_CLI="$(realpath ../escreen/tools/escreen)"
python -m unittest -v tests.pgs_cli_qa
```

默认验证同机、无本机 USB 的同名跨站、两端网页通过同一项目检查设备、错误站点、单次内核版本、断线和文件取回。设置 `ESCREEN_TEST_PACKAGE` 为测试用签名应用包、`ESCREEN_TEST_PUBLIC_KEY` 为其已核对的公钥后，再运行同一命令，可验证逐笔审批、字节一致及重复请求不再次写入。**不要提供私钥。** 常规测试用单一用户模拟账户映射，Windows 标签也是模拟值，不代替独立账户或 Windows 实板验收。

单应用部署联调用临时非官方测试源，包旁保留同批签名索引和配套运行库，使用带 `deploy` 的 EScreen 工程。测试在临时设备根目录运行真实包管理器，覆盖来源未启用、依赖缺失、拒绝、批准、重复请求和安装核验，不触碰实板。另见[审批与中断测试](tests/test_deployment.py)。

## 桌面独立版与发布

本机使用 CPython 3.12 的干净虚拟环境，在目标系统上构建：

```sh
python -m pip install --only-binary=:all: -r scripts/requirements-build.txt
python -m scripts.build_native
```

[打包脚本](./scripts/build_native.py)将 Web 资源、远端单文件客户端、运行环境和许可声明打包，使用临时状态目录与随机端口启动成品，验证页面、版本、诊断和退出。产物写入 `dist/native/`，Linux 有 dpkg-deb 时额外生成 DEB。独立版仅内置当前平台的 ADB、Fastboot、Rockchip 工具及 USB 支持文件，不包含固件或账户数据。构建依赖和 Python 的许可证位于程序资源的 `licenses/` 下。

[桌面构建工作流](./.github/workflows/release.yml)支持两种入口：

- **试构建**：Actions → Desktop packages → Run workflow。版本来自 [VERSION](./VERSION)，默认不勾选 preview，只生成 Actions artifacts，不创建 Release。私有仓库的运行会消耗 Actions 用量。
- **验收预览版**：在 main 分支手动运行同一工作流并明确勾选 preview。使用 VERSION 中未占用的 0.x.y 版本号，四个构建全部通过后才创建对应提交的 GitHub Pre-release，附五个安装包、rkctl-remote.zip 和 SHA256SUMS。正式版更新检查不推送预览版。
- **正式发布**：从包含该工作流的提交在 GitHub 网页创建并发布 `vX.Y.Z` 格式的正式 Release。单独推送 tag 不触发；手动发布 GitHub Release（含预览）会触发附件构建。工作流将 tag 写入成品，Windows x64、macOS Intel / Apple 芯片、Linux x86_64 四个任务并行；都成功后才上传五个桌面附件和 Agent 包，最后上传 `SHA256SUMS` 供客户端判断是否已就绪。更新 [VERSION](./VERSION) 可使源码版显示相同版本。

当前流程需要允许发布后添加附件。若仓库启用不可变发行版，请先通过试构建获取附件，上传到草稿后再发布，并调整自动上传步骤。不要给应用分发 GitHub 令牌。更换签名方案后要对签名后的最终文件重新计算校验和。

## 升级验证

[原生升级测试](./scripts/test_native_update.py)在临时目录启动成品助手，分别验证替换成功及版本不符回滚，不安装系统软件或接触 USB。[安装工作流](./.github/workflows/install.yml)显式使用预览参数验证已有预览附件；安装通道、拒绝未确认预览、错误校验和、设备忙及系统授权失败另有离线测试。执行预览构建不会自动改变用户的软件更新通道。

## Python 兼容包

1. 从干净的检出构建，使用 `python -m scripts.build_packages`。已有可信 wheel 缓存时可改用 `python -m scripts.build_packages --wheels dist/wheels`。生成 DEB 需要 `dpkg-deb`。
2. 检查 `dist/release/SHA256SUMS`。在该目录运行 `sha256sum -c SHA256SUMS`。校验和用于检测文件变化，不代替发布者身份认证。
3. 核对许可证和[第三方声明](./THIRD_PARTY_NOTICES.md)，检查压缩包、DEB 和 Git 历史，仅纳入已核对授权和摘要的工具，不发布整个 SDK、白名单之外的驱动、私人配置、日志、密钥或固件。只使用本次清单列出的产物。
4. 在目标平台验证启动、登录、退出及无工具时的提示。实板写入仅在获准的测试板上进行，并事先准备恢复手段。

提交改动时描述目的、测试环境和已知限制。请确保有权贡献代码；第三方代码需标明来源与授权，不要用项目 MIT 声明替换上游版权信息。
