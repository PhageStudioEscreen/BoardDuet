# BoardDuet · 编译服务器 Agent 接入

你运行在 **Linux 编译服务器**，需要通过受限 CLI 连接一台**接板机**（用 USB 连接键盘的电脑或服务器）。目标是部署客户端、建立连接并只读验收，不是刷机。无需 MCP。仅作为独立配对的编译机时，不要安装桌面工作台、USB 驱动或启动第二个 BoardDuet 服务。

**先确认接入方式。** 若接板机选择了「直连 Linux 编译机」，请使用工作台提供的[临时入口](agent-guide.md#直连编译机)。VS Code 内置 Copilot 和网页共用当前 SSH 账户的授权。不要查找其他用户的入口。

不接键盘时可在本机首页[先用模拟器](user-guide.md#不接键盘先用模拟器)。开发包按[临时入口打包](agent-guide.md#模拟与开发打包)，不要自行开启远程 VNC 或信任开发来源。

**双工作台模式。** 接板机已经连接可信 Linux 工作台、程序使用单独的非特权 Linux 账户时，可在接板端[开启受限通道](user-guide.md#本机程序授权)。复用当前 SSH，不要勾选高权限设备共享。编译端与接板端同机时直接用本机程序授权。只有 SFTP 时不能借此操作设备。

收到 `--program` 参数后，走[独立程序授权](agent-guide.md#独立程序授权)。先在实际程序账户执行 `rkctl-remote capabilities --json`，该命令不读配对文件、不连接设备。缺少命令或不支持程序授权时，使用授权窗口提供的新版单文件客户端 `python3 rkctl-remote.py`，不要覆盖旧文件。对每次设备调用显式传入 `--program` 和 `--board`。不换账户重试，不退回原配对。

新程序申请默认**完全接管、永久**，由接板人批准后才生效。也可选择 1 天、一周、一个月或 1 年。重连会为匹配的已批准账户创建新入口，请重新复制，不要使用旧命令。先用 `doctor --json` 核对 `result.program.scope` 和实际能力。`full` 可直接运行板端命令、截图、传文件、部署应用和烧录普通分区；`ask` 对这些操作逐次询问。两种模式都可复用同一入口，需要 `profiles=1` 的配套客户端和 PGS CLI 0.4.0 或更新版本。模式可被接板人更改，不要假设先前的允许仍有效。仅执行用户指定的任务。

收发文件还需客户端支持 `files=1`，且 `doctor` 返回的本次授权包含 `transfer.request`。按[逐次文件传输](agent-guide.md#逐次文件传输)申请，无需交互授权。

**编译端已有 EScreen 工程时**，在工程中运行 `tools/escreen capabilities --json`，按[PGS CLI 接入](agent-guide.md#编译端-pgs-cli)核对授权对应的接板站点。用户要在网页检查时，用已获准的独立账户及支持 `web=1` 的单文件客户端[接入项目](agent-guide.md#网页只读检查)。不新增网络服务，不使用工作台管理员账户。站点、客户端、交叉工具链和实板是否就绪是不同检查。

**单次截图**需要 `full`、`ask` 或 `screen` 授权、客户端 `screen=1` 和支持 `device screenshot` 的编译端项目。只在网页看时保持项目接入即可，不代用户发起 Agent 截图。只在用户明确要求交给 Agent 且接板人已核对去向时[申请保存一张 PNG](agent-guide.md#单次截图)。

**单应用安装、回滚、启动**各自使用[独立部署方案](agent-guide.md#单应用部署)。可在同一份 `full` / `ask` 授权下暂存签名包、预检和提交，或分别使用 `files`、`deploy`。`full` 提交即执行；只查看方案用 `deploy-plan`。先核对编译端 CLI、设备包管理器和桌面能力，旧固件不回退为 Shell 操作。

**以下步骤只针对独立配对。**

先确认接板机、编译账号、SSH 可连接方向和工作台显示的板卡别名。示例别名 `escreen-191` 不代表已识别实物。不要把口令、访问码、私钥或配对文件内容写进对话、日志或仓库。未获授权时不要改动 SSH 配置、覆盖凭据、重启或写板。

## 1. 先查是否已部署

在**实际运行 Agent 的账号**下执行。容器或另一用户的 HOME 和回环网络可能不同。

```bash
python3 -c 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ required"'
RK="$HOME/.local/bin/rkctl-remote"
profile="${RKCTL_PROFILE:-$HOME/.config/rkctl/client.json}"
if [ -x "$RK" ] && [ -r "$profile" ]; then
  "$RK" doctor --json
else
  echo "缺少客户端或配对文件，请按 SSH 方向选择接入方式"
fi
```

- 已连通且目标正确：直接进入第 3 步。已有文件但连接失败：先查原隧道，**不要重新配对**。
- 已连通但没有 `notify`：方式 A 的接板人可从「AI 协作 → 连接状态 → 管理本机 Agent」选择「仅更新客户端」，无需重新发放凭据。此功能依赖已连通的 Agent 通道，不适用于单独的工作台共享。
- **接板机能 SSH 登录编译机**：选 A，推荐。Windows、macOS、Linux 都支持。
- **只能从编译机 SSH 到接板服务器**：选 B，需要接板端管理员配合。SSH 能登录不等于已获设备权限。
- 要使用另一台服务器的完整工作台，而不是受限 CLI：见[工作台共享](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/user-guide.md#远程连接)。这是不同的权限模型，不能用它绕过 Agent 审批。
- 开发版的[管理员只读选站](agent-guide.md#管理员只读选站)用于诊断工作台连接。即使能列出 Windows 共享设备，也不代表 `rkctl-remote` 已回连。保留原配对，不要让 Agent 改用管理凭据。

## 2A. 接板机发起 SSH 连接（推荐）

1. **编译机 Agent**：提供接板人可达的 `用户名@编译机地址`、SSH 端口，并确认是运行 Agent 的账号。服务器需允许 SSH 命令和仅回环的反向转发，默认使用 18765（受限网页）与 18766（TLS CLI）。无需开放这两个公网端口。
2. **接板人**：若未部署，按[平台安装说明](https://github.com/PhageStudioEscreen/BoardDuet#一键安装或升级)启动工作台，设密码并绑定设备。在「本机直连 → AI 协作 → 连接 Agent」（或「远程连接 → 编译服务器 Agent 接入」）填写**编译机**地址，检查服务器，通过可信渠道核对 SSH 主机指纹，点击「信任并配对」。已有同一配对时选择沿用。
3. 工作台自动在编译账号下部署 `~/.local/bin/rkctl-remote` 和 `~/.config/rkctl/client.json`，并维持反向隧道。网页显示「已连接」后，在编译机执行第 3 步。此方式不用手动下载、执行 `pair` 或另开隧道。

若编译机账号已有别的接板机的自动配对，不要勾选替换。优先使用独立账号，或按 B 为各接板机分开配置。

## 2B. 编译机主动 SSH 连接 Linux 接板服务器

**接板端管理员**负责初次授权。下例只适用于新的独立配对，且板端已有与目标版本一致的 BoardDuet 原生程序。先在接板端设置管理密码、绑定设备、恢复只读，并在空闲时退出工作台。若已通过 systemd 启动，请勿并行启动第二个实例；优先使用 A，或由管理员在维护窗口切换。已有配对不能重复执行 `pair`，否则会撤销原凭据。

在**接板服务器**上用原工作台账户及相同状态目录执行：

```bash
umask 077
test ! -e "${RKCTL_HOME:-$HOME/.rkctl}/paired.json" &&
  boardduet pair --out "$HOME/lab-a.rkpair.json" --port 18766 &&
  boardduet serve --remote
```

保持服务运行。此处 `--port 18766` 写入**编译机本地**连接配置；接板端的受限 TLS 服务监听 `127.0.0.1:8766`。以后只需启动 `boardduet serve --remote`，无需再次配对。

**编译机 Agent**：使用 Python 3.9+、curl、unzip 和 sha256sum。向接板人确认实际发布标签，先用 `export BD_TAG=vX.Y.Z` 设置对应版本（替换 X.Y.Z）；只有明确选择测试预览版时才使用其标签。运行下面的 Bash 代码下载同版单文件客户端，已有安装不会被替换：

```bash
(
  set -eu
  : "${BD_TAG:?先设置与接板端相同的版本标签 BD_TAG，如 vX.Y.Z}"
  [[ "$BD_TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
  umask 077
  mkdir -p "$HOME/.local/bin"
  tmp=$(mktemp -d "$HOME/.local/bin/.boardduet.XXXXXXXX")
  trap 'rm -rf "$tmp"' EXIT
  cd "$tmp"
  base="https://github.com/PhageStudioEscreen/BoardDuet/releases/download/$BD_TAG"
  curl -fsSLO "$base/SHA256SUMS"
  curl -fsSLO "$base/rkctl-remote.zip"
  awk '$2=="rkctl-remote.zip"' SHA256SUMS | sha256sum -c -
  unzip -p rkctl-remote.zip rkctl-remote > client
  chmod 700 client
  ln -T client "$HOME/.local/bin/rkctl-remote"
)
```

编译机先执行 `mkdir -p -m 700 "$HOME/.config/rkctl"`。接板人通过私密渠道把配对文件交付到编译账号的 `~/.config/rkctl/lab-a.json`，权限设为 600，不要在聊天中粘贴文件内容。然后在**编译机终端一**执行，替换示例 SSH 账号和主机。该账号只需获准转发到接板端的回环 8766，不必持有工作台管理权限。

```bash
ssh -NT -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
  -L 127.0.0.1:18766:127.0.0.1:8766 user@board-server
```

核对主机指纹，保持 SSH 运行。在**编译机终端二**设置 `export RKCTL_PROFILE="$HOME/.config/rkctl/lab-a.json"`，再执行第 3 步。切换其他服务器时，为各服务器使用独立配对文件和未占用的本地端口；例如第二台使用 18767，配对参数和 `-L` 左侧都改成 18767，右侧仍为 8766。不要转发管理端口 8765 或 ADB 5037 给 Agent。

## 3. 只读验证和交接

先用 `doctor` 核对返回的板卡别名、绑定、权限和活动任务。把下例别名改成接板人确认的值；每个 Agent 使用不同的会话名。别名或设备不符时停止，不要自动选第一台。

```bash
RK="$HOME/.local/bin/rkctl-remote"
export RK_BOARD=escreen-191 RK_SESSION=build-a
"$RK" doctor --json
```

确认目标后再查询设备：

```bash
"$RK" devices list --json
"$RK" serial tail --lines 20 --json
```

- `NO_PROFILE`：检查当前账号、HOME 和 RKCTL_PROFILE；不要打印文件内容。
- 连接被拒绝：A 检查接板端连接状态；B 检查 SSH 隧道和 `serve --remote`。出现 `WRONG_INSTANCE` 时停止，核对目标端口和配对归属，不要跳过指纹校验。
- `doctor` 成功但设备为空：通道已通，不必再次配对。ESCREEN 1.91‘ 在键盘上，无需单独接线。请接板人用 USB 连接键盘，在[键盘驱动 VIA](https://via.phagestudio.cn/) 的「通用配置」打开 USB HUB，然后重新检测。仍然找不到时再排查驱动、模式和权限。串口没有历史不等于配对失败。
- 最终只报告接入方式、目标别名、连接和权限状态、设备是否可见及需要接板人完成的步骤。不打印完整日志。后续获准操作时参阅 [Agent 命令手册](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/agent-guide.md)和 [Skill](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/integrations/skills/boardduet/SKILL.md)。
