# RK3506 SDK · 系统源码

**这是用于编译系统的 SDK 源码，不是预编译的应用工具链。** 在新的 Linux 目录使用，不要解压到已有 SDK。Ubuntu 22.04 x86-64 需要 Git、GNU tar、gzip、Python 3.10、Python 2.7 和支持软链接的文件系统。自动下载底包需要 curl，不需要 GitHub 账号、GitHub CLI 或 SSH 密钥。建议预留至少 15 GiB 用于下载和展开，编译及依赖缓存另计。Windows 请使用 Linux 卷，不要把 Repo 元数据直接解压到 NTFS 工作目录。

## 一次准备完整源码

在新的工作目录执行：

```sh
git clone https://github.com/PhageStudioEscreen/sdk.git sdk
cd sdk
python3 prepare.py --sync
```

本仓库同时发布 [工程清单](default.xml)、[底包锁文件](sdk.lock.json) 和 [初始化脚本](prepare.py)。无需另外克隆清单仓库或执行 `repo init`。

脚本按锁文件从本仓库的 Release 下载底包，核对大小和 SHA-256，再按清单从 GitHub 获取四个项目的指定提交。最后用 Python 2.7 运行底包中的 Repo 工具进行本地同步，检查 45 个项目和 14 条链接。不替换系统 Python。

如需手动下载，可从 [Releases](https://github.com/PhageStudioEscreen/sdk/releases) 获取与锁文件匹配的附件，在引导仓库根目录执行：

```sh
python3 prepare.py --assets /path/to/assets --sync
```

## 分步初始化 SDK

1. 克隆本仓库，按 [sdk.lock.json](sdk.lock.json) 的 `tag` 和 `parts` 下载对应的 Release 底包到 `/path/to/assets`。后续命令在克隆的仓库根目录执行。
2. 仅还原不变的 41 个项目，整个过程可以断网：

```sh
python3 prepare.py --offline-only --assets /path/to/assets
.repo/repo/repo sync -l
python3 prepare.py --verify
```

3. 补齐四个在线项目。只有第一条命令需要联网。也可以跳过第 2 步，直接执行本段：

```sh
python3 prepare.py --assets /path/to/assets
.repo/repo/repo sync -l
python3 prepare.py --verify
```

若 `python` 不是 Python 2.7，改用 `python2 .repo/repo/repo sync -l` 或前面的 `--sync` 方式。底包中的 Repo 工具依赖 Python 3.10 已移除的 formatter 模块。**不要使用不带 -l 的全量 repo sync**：其余 41 个项目没有对外可用的 Git 地址。

## 内容和边界

| SDK 目录 | 取自 |
|---|---|
| u-boot | [u-boot](https://github.com/PhageStudioEscreen/u-boot) |
| kernel-6.1 | [kernel](https://github.com/PhageStudioEscreen/kernel) |
| buildroot | [buildroot](https://github.com/PhageStudioEscreen/buildroot) |
| device/rockchip | [device-rockchip](https://github.com/PhageStudioEscreen/device-rockchip) |
| 其余 41 个路径 | 底包中的 35 组离线 Git 对象，仅保留各自锁定的提交及其文件树 |

## 版本与更新

- [default.xml](default.xml) 是完整清单，记录工程目录、提交和软链接。更新上表四个在线项目时，维护者只需修改对应的 `revision`，验证后发布新的 SDK 版本。分支前进不会改变已发布版本。
- [sdk.lock.json](sdk.lock.json) 锁定可复用的离线底包。底包包含 [Repo 工具](https://github.com/PhageStudioEscreen/repo) 及本地清单基线。只更新四个在线项目的提交，不需要重新打包；更改固定项目、路径、链接或 Repo 工具时，需要配套的新底包。
- 初始化先使用离线清单，四个在线项目校验通过后才切换到完整清单。下载中断后重复原命令，已就绪的对象可复用。脚本不会自动迁移已初始化的工程；要试用另一版本，请在新目录检出该版本，可用 `--assets` 复用已下载的匹配底包。

完整源码还需单独准备同级 [escreen](https://github.com/PhageStudioEscreen/escreen) 工程及其子模块，然后按板型配置 Buildroot。这里的离线同步不代表首次构建也能断网，不包含编译后的 host、staging、下载缓存或固件。原厂源码、工具、固件二进制及示例密钥保留各自的许可和使用约束；不要把原厂示例密钥用于正式签名。
