# BoardDuet · Agent 命令手册

先看本次说明的任务。接入只负责连接，排查只读，只有明确的开发需求才进入模拟、实机与验收流程。命令示例不是待执行清单。

## 应用开发任务

**开发版本**：新建应用或开始修改已有应用时，先在目标应用的 `base/info.json` 中给当前 `version` 追加一次 `-dev`，例如 `0.1.1 → 0.1.1-dev`。后续迭代保持此版本，不能写成 `-dev-dev`。仅查看、运行、诊断不改号。默认不改公共框架；任务明确涉及并实际修改 pgs_core 时，给 `cmake/pgs-runtime.cmake` 的 `PGS_CORE_VERSION` 同样标记 `-dev`，同步目标应用的 `dependencies.pgs_core.version`，不要改其他应用或覆盖已有运行库。正式发布时再单独确定正式版本。

以说明中的 `apps/<id>/` 为临时工作区。已有应用就地修改；新建时按用途生成中英文名称和唯一英文目录名，用实际目录名替换所有 `APP_ID`。按说明中的 GitHub 用户名填写新应用作者，保留已有应用的作者。再按工程的 `docs/new-app.md` 复制模板。只在 `apps/<id>/docs/` 维护 `GOAL.md`、`TODO.md` 和 `DONE.md`，不在项目根或应用根另建副本。母版是 `apps/icon.png`，目标是 `apps/<id>/base/icon.png`，大小写不可混用。

完全接管时优先完成开发。需要占用屏幕或模拟器时，可直接退出前台游戏、结束旧模拟，继续构建、安装目标应用和测试。不等待用户手动退出，也不逐步询问。仅在关键开发取舍时提问。其他授权仍按实际权限执行，不把模拟成功当作实机验收。

## 直连编译机

若用户提供了本次临时入口，请在 VS Code 的远程终端、指定 Linux 账户和可信 EScreen 工程根目录使用它。**直接使用复制的完整命令**，无需安装 Copilot CLI、Linux 工作台、持久客户端或执行下方独立配对。以下 `ENTRY` 表示本次入口的绝对路径（`$BD_DIR/run.py`），不搜索其他会话目录。

```sh
python3 -I -B "$ENTRY" hardware doctor --json
python3 -I -B "$ENTRY" device status --json
```

- `hardware` 后面是硬件客户端子命令，例如 `serial tail`、`notify --text '已完成模拟预览'`。不要再传 `--program`、`--board`、`--station` 或 `--session`。先核对实际权限。
- `device` 后面使用下文 PGS CLI 的设备子命令和业务参数，省略 `TARGET`。入口已绑定站点、键盘、授权及会话。编译和打包仍使用已有工程工具，不需要设备凭据。
- 网页由接板人选「接入已有工程」，不再手动运行 `web serve`。若说明给出了 `$HOME/.cache/boardduet/…/run.py`，这是绑定可信项目和批准记录的短期指针。在原项目目录内重连后沿用该路径，重新核对 `doctor` 和 `device status`，预览用 `--project current`。裸 `/tmp` 入口断线即失效。换绑、撤销或到期须重新申请。丢失回执先查原请求，不能用新授权重发写入。

### 模拟与开发打包

使用当前账户的默认开发密钥。首次配置由接板人在「开发设置」核对开发签名，新应用无需再申请软件源信任。签名变化或应用超出范围时，说明原因并回到开发设置；不要另生成私钥、修改官方公钥、信任随包附带的公钥或扩大范围。

在直连 SSH 或本机独立开发账户下，先核对 `doctor` 包含 `preview.set`，授权为 `ask` 或 `full`，项目已在当前工作台接入。使用用户复制的当前项目编号，**分阶段**执行，不能一次全部发送。命令中的 APP 是应用 ID，不是路径。只有一个已接入项目时可省略 `--project`。本机独立账户使用 `rkctl-remote --program "$HANDLE" --board="$BOARD" --session=pgs` 替代下例的 `python3 -I -B "$ENTRY" hardware`。

```sh
# 模拟阶段：重新发起可显示修复后的版本。
python3 -I -B "$ENTRY" hardware preview simulator "$APP" --project "$PROJECT" --json
# 模拟测试通过后、实机安装前。
python3 -I -B "$ENTRY" hardware preview live --project "$PROJECT" --json
# 实机测试通过后，先发具体步骤，再邀请用户验收。
python3 -I -B "$ENTRY" hardware notify --text "$CHECK_STEPS" --json
python3 -I -B "$ENTRY" hardware preview ready --project "$PROJECT" --json
```

`queued` 是接收请求，不是测试通过。保持本机首页打开，通过 `hardware doctor --json` 的 `result.program.preview` 核对请求编号及显示状态。关闭模拟会清理本次进程。不要另开 VNC 端口、传路径、从普通图文解析指令，或把模拟画面当作实机证据。验收提示音由工作台按授权和静音状态处理，不改设备音量。

用户明确要求打包时，核对工程支持 `dev-package`（PGS CLI 0.5.0）且本次 `doctor` 返回 `build.progress`。例如在工程根目录使用：

```sh
python3 -I -B "$ENTRY" build pomodoro --out ./out-pomodoro-01
```

入口调用工程的打包工具，只上报当前应用和编译状态；输出目录须为空或不存在。支持 `developer-key` 的项目按 Linux 账户复用开发签名，**打包不改变键盘信任**。优先在初始配置中完成一次公钥核对，不要为每个应用重新生成密钥。暂存、安装、启动、截图、回滚各有独立操作和回执。断线后核对原输出及原请求号，不推断失败或重发。

### 开发版与正式版备份

从工程构建的签名包始终带一次 `-dev`。不要先卸载。开发版安装方案中 `original` 是设备要保护的正式版，连续构建时仍会保留。开发期间收到同 ID 正式包时，先核对 `backup_only=true`、现有备份 `backup_current` 和目标版本。成功回执为 `verified=backed_up`，**不能据此启动或切换应用**，也不要重试安装。

只有用户要求切回正式版时才提交 `restore:<id>`，事先核对设备列表返回的 `restore`、`original` 和预检，再以 `verified=restored` 确认。恢复目标是最近一次保存的正式版，而不是上次开发迭代。没有备份时不要用同名下载或别的发布者代替。

### 工作区编辑和卸载

应用信息、编译安装和从实机卸载均可在左侧工作区完成。编译端 PGS CLI 0.8 提供 `app-info` 与 `device build-stage`，后者只构建和暂存，安装以实机部署回执为准。卸载只用设备列表中对应应用返回的 `uninstall` 选项，先核对应用和版本，不使用 Shell 递归删除。此操作删除安装和回滚副本，不是退出应用。只有 `verified=removed` 表示已核对卸载。

## 兼容入口

尚未配对或需要连接另一台接板服务器？先读[编译服务器 Agent 接入指南](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/agent-setup.md)。

运行位置：Linux 编译服务器。单文件客户端只需 Python 3.9+ 标准库。收到 `--program` 参数时直接看[独立程序授权](#独立程序授权)，不要运行下面的默认配对命令。**原独立配对**需要配对文件和可用的 SSH 隧道。Windows 源码版的本机命令使用 `.\scripts\launch\rkctl.bat`（兼容包使用 `.\rkctl.bat`），macOS 和 Linux 为 `python3 rkctl.py`。先显式选板，给并发 Agent 分配不同的 `RK_SESSION`。

```sh
RK="$HOME/.local/bin/rkctl-remote"
export RK_BOARD=escreen-191 RK_SESSION=build-a
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
"$RK" serial tail --follow --jsonl --timeout 30s
```

`doctor` 列出绑定别名、工具、授权、串口状态和最近任务。核对目标后再写。独立配对在接板人保存授权前只读，权限不足时请在本机工作台授权，不尝试绕过。退出码 0 表示该动作成功、2 表示命令/连接错误、3 表示任务未成功或串口命令非零退出。结构化结果在 stdout，`--json` 是一个对象，流式输出使用 `--jsonl`。设备命令前加 `--`，防止设备参数被客户端解析。

ESCREEN 1.91‘ 已连接到键盘，**不要要求用户单独接屏幕**。在连接键盘的电脑上打开[键盘驱动 VIA](https://via.phagestudio.cn/)，选择「通用配置 → USB HUB」。BoardDuet 的「新手指南」可查看开关示例。未发现 ADB 不代表开关一定关闭；结合 `devices list` 的各通道错误码和 Rockusb 的 `mode` 判断。只把明确报告的 `loader` 当作 Loader，`maskrom`、`unknown` 或没有模式字段时不要推断。设备别名以「设备设置」为准，不能用显示型号代替。

## 管理员只读选站

**开发版，仅适用于运行 BoardDuet 服务的可信工作台账户。** 以下示例在源码目录执行，Windows 可用 `.\scripts\launch\rkctl.bat` 替代 `python3 rkctl.py`。独立配对的 `rkctl-remote` 仍只访问原接板机，不支持 `station list` 或 `--station`。不要把工作台账户或管理凭据交给 Agent。

1. 在已启动工作台的电脑上列出站点，不需要打开网页：

   ```sh
   python3 rkctl.py station list --json
   ```

2. 在 `result.stations` 中确认接板电脑。每项有 `id`、`kind`、`name` 和 `board`。`local` 是当前工作台；`server-…` 是主动连接的服务器；`shared-…` 是对方共享过来的设备。主机名和板卡别名可能重复，**只用完整 ID 选站**。不要按数组下标自动选第一台。
3. 例如键盘接在 Windows 上并已共享给 Linux，在 Linux 上使用相应的 `shared-…` 完整 ID 和实际板卡别名。下例为 Bash，变量通过输入取得，避免抄错默认目标：

   ```sh
   read -r -p '站点完整 ID：' STATION
   read -r -p '板卡别名：' BOARD
   python3 rkctl.py --station "$STATION" --board "$BOARD" doctor --json &&
     python3 rkctl.py --station "$STATION" --board "$BOARD" devices list --json
   ```

也可以明确选 `--station local`。`--board` 可由 `RK_BOARD` 提供。不指定 `--station` 时，原命令仍使用本机或原配对，**不会跟随网页切换**。不要为了执行不支持的跨站命令而删掉 `--station`，那会改变目标。

- `doctor` 不扫描设备。核对 `result.station`（来源及实际别名）、`result.workspace`（已保存的绑定）、`result.tools`（工具是否可用）和 `result.capabilities`（本入口支持的查询）。绑定不是在线证明，工具可用也不是操作授权。
- `devices list` 重新枚举并核对目标。检查 `result.adb`、`serial`、`fastboot`、`rockusb` 与对应的 `*_code`。某项检测失败时，即使整体请求成功也不能把空列表当作没接设备。返回值可能包含设备编号，不要把完整结果公开。
- 错误返回退出码 2，`--json` 下读取 `code`：`BAD_INPUT` 检查选项，`STATION_OFFLINE` 重新列站，`WRONG_BOARD` 核对接板端别名，`UNVERIFIED_STATION` 检查对端版本，`TARGET_CHANGED` 重新确认连接和绑定。不会自动换机、连接新设备、执行 Shell 或传文件。

## 独立程序授权

开发版使用同一个单文件客户端，不重配、不覆盖既有客户端。**程序账户不运行管理命令。** Linux 编译端已运行可信工作台，程序使用不同的非特权系统账户；先按[安全说明](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/SECURITY.md#实板与-agent)隔离管理凭据、可执行文件和直接设备访问。两端先完成工作台首次登录。Linux 本机接板可直接选 `local`；Windows 接板时，先在 Windows 管理网页选择「连接管理 → 本机程序授权 → 开启受限通道」，无需再登录 SSH 或选择高权限共享。只有 SFTP 时无法接入设备。

1. **管理者**可在[接板端网页](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/user-guide.md#本机程序授权)选已连接的 Linux 编译电脑、填独立账户并申请。也可在 Linux 工作台执行以下管理命令。替换示例账户和别名，跨机时把 `local` 换成 `program targets` 的完整目标 ID。优先使用 `program-…`，这种仅限程序的目标不会出现在 `station list` 或普通设备选择器里。新申请默认 `full`、永久。`--minutes` 取 `0`（永久）、`1440`、`10080`、`43200` 或 `525600`（1、7、30、365 天）。限时从申请时算起。下面的示例显式限定为只读；使用 `--scope ask` 可逐次确认。

   ```sh
   python3 rkctl.py program targets --json
   python3 rkctl.py program request --station local --board escreen-191 --user builder --scope read --minutes 1440 --json
   ```

2. **接板人**在接键盘的电脑上核对 `result.id`、账户、绑定和范围，选择批准或拒绝。也可以在接板端本机执行 `python3 rkctl.py program list --json`，再执行 `python3 rkctl.py program approve --board escreen-191 --id 申请编号 --json`；将 `approve` 换成 `revoke` 即拒绝申请或撤销授权。编译端不能代替另一台接板机批准。
3. **程序账户**使用 `result.handle`（不是单独的申请编号）及明确的板卡别名。先运行 `rkctl-remote capabilities --json`：`result.program=1` 和 `result.notify=true` 是客户端本身的能力，不代表已授权。旧客户端没有该命令时，可在授权窗口底部下载 `rkctl-remote.py`，将下例的源码入口 `python3 rkctl_remote.py` 替换成 `python3 rkctl-remote.py` 或支持该入口的 `rkctl-remote`。以下示例为 Bash：

   ```bash
   read -r -p '程序入口标识：' HANDLE
   RK=(python3 rkctl_remote.py --program "$HANDLE" --board escreen-191 --session build-a)
   "${RK[@]}" doctor --json
   "${RK[@]}" devices list --json
   "${RK[@]}" serial tail --lines 80 --json
   ```

首次批准后，工作台可以在核对同一编译机、账户和设备后记住批准。`expires=null` 表示程序授权不限时。`program list` 中 `status=saved` 是当前不在线的批准，只能撤销，不能当作入口。重连后原 `handle` 和 `/tmp` 入口不能再用。只有已确认的直连项目指针可解析到新入口。不恢复旧操作请求。

核对 `result.program.id`、`result.workspace` 和 `result.capabilities`。程序不使用网页选站、配对文件或 `--station`。下面的操作都沿用上面的完整参数：

| 范围 | 可执行的操作 |
| --- | --- |
| `full`（默认申请） | 接板人批准后，可执行 ADB、串口命令、重启、文件交换、截图、单应用部署和固件任务。`flash run` 仍须绑定本次 `--plan`、相同的 `--confirm` 和唯一 `--request-id`；仅 `boot`、`rootfs` 可自动写入，`flash request` 始终提交人工审批。 |
| `ask` | 同一组功能。命令、文件、截图、部署及烧录逐次核对；诊断、串口观察、图文提示、查询任务和部署预检不需再次确认。不会开放持续输入的终端。 |
| `read` | 上述三项，只列出已绑定设备，只能读批准之后的串口输出，不会打开串口或抢占输入。若 `doctor` 返回 `result.can_notify=true`，还可向接板人发送图文。 |
| `version` | 在只读基础上增加一次 `"${RK[@]}" adb version --json`，由接板端固定执行 `uname -r`。尝试后即消耗，不允许传 Shell 参数。 |
| `screen` | 仅核对设备、发送提示和[逐张申请截图](#单次截图)。不含串口跟随、文件访问或任意 Shell。批准程序不等于批准截图。 |
| `deploy` | 查询设备、发提示、读取候选、预检、提交[单应用方案](#单应用部署)和查自己的回执。无终端、文件和直接执行权限。 |
| `propose` | 在只读基础上增加镜像上传、`flash plan --image 分区=文件`、`flash request`、`flash withdraw` 和本人任务查询。只用本授权、本会话已上传的镜像。另需接板人确认写入，不能 `flash run`。 |
| `files` | 在只读基础上增加[逐次文件传输](#逐次文件传输)和本人任务查询。批准程序并不批准任何文件。 |

`full` / `ask` 共用一个 `--program` 入口，需要新版两端工作台、`profiles=1` 客户端和 PGS CLI 0.4.0 或更新版本。接板人可以将完全接管申请直接按每次询问批准，也可在有效期内切换两种模式，不续期。以 `doctor` 返回的 `result.program.scope` 和 `result.capabilities` 为准。`adb shell` 和 `serial exec` 是**设备端命令**，不是电脑 Shell；批准一条脚本也可能造成多项更改。`ask` 的单次设备命令最多等待 40 秒，`REJECTED` / `APPROVAL_EXPIRED` 均表示未执行。其他单项权限不开放通用 Shell。

`PENDING_APPROVAL` 表示等待接板人；`WRONG_ACCOUNT` / `UNSAFE_ACCOUNT` 需核对实际账户；`GRANT_EXPIRED` / `STATION_OFFLINE` 不会自动续权；`ALREADY_USED` 表示本次查询已经消耗；`UPGRADE_REQUIRED` 表示运行中的本机或对端服务尚不支持，请按提示更新并重启。遇到 `BAD_FORWARD` 核对 SSH 反向转发和回环监听；主机指纹有变化时先核实身份。不要删掉 `--program` 再试，否则将换到原配对。申请和回执丢失时先核对原请求，不重放写入。

### 编译端 PGS CLI

开发版的业务入口在 **EScreen 工程**，不是 BoardDuet 安装目录。Linux 下使用 `tools/escreen`；已经加载该工程的 `env.sh` 时，也可以写作 `pgs device …`。不要求编译端本机连接 USB，不手工转发 ADB 端口。单文件客户端从 PATH 或默认安装位置查找；使用独立下载的新版时，把 `PGS_RKCTL_REMOTE` 设为该可信 Python 文件的绝对路径。

以下变量来自接板端的接入或检查说明，或创建授权的管理者。**STATION 是 Linux 编译端看到的站点**，同机为 `local`，Windows 接板且只开受限通道时为完整的 `program-…`。它也可从已授权的 `rkctl-remote --program "$HANDLE" --board "$BOARD" doctor --json` 响应顶层 `station` 核对。不要给单文件客户端传 `--station`。

```bash
tools/escreen capabilities --json
tools/escreen doctor --device --json   # 仅检查编译环境，不连接设备
TARGET=(--station "$STATION" --program "$HANDLE" --board "$BOARD" --session build-a)
tools/escreen device status "${TARGET[@]}" --json
```

核对 `status=ok`、`result.station`、`result.system` 和 `result.adb=online`。`system` 为接板电脑的平台，型号是设备档案，不是实物鉴定。诊断不消耗版本授权；仅在需要时执行 `tools/escreen device version "${TARGET[@]}" --json`。看到 `WRONG_STATION` 时重新核对入口和站点，不改用本机；`WORKSTATION_INCOMPATIBLE` 时更新并重启工作台，`CLIENT_INCOMPATIBLE` 时改用新版单文件脚本。不要删除授权参数重试。

`full`、`ask` 和 `files` 均支持 `device stage`（校验并暂存签名应用包，不安装）、`device fetch`（取回已有文件，不采集屏幕）和 `device receipt`（只查原文件请求）。使用 `tools/escreen device <操作> --help` 查看参数。仅有 `files` 时，安装还需部署授权。

### 网页只读检查

以下为双工作台 / 本机独立账户方式。用户需要在网页检查时，先确认两端工作台已更新并重启，接板人已批准该账户的程序申请（仅查看即可）。在**获准的独立 Linux 账户、可信 EScreen 工程根目录**中使用 Python 3.10+。沿用该申请的 `HANDLE` 和 `BOARD`：

```bash
rkctl-remote capabilities --json   # result.web 应为 1
rkctl-remote web serve --program "$HANDLE" --board="$BOARD" --project EScreen
```

没有新版命令时用 `python3 /可信位置/rkctl-remote.py` 替代上述两处 `rkctl-remote`。不要在工作台管理账户中代跑。该命令从授权自动核对站点，不接受 `--station`。`--project` 只是显示名，默认 EScreen，不接受路径；同一授权下最多四个不同名字。进程在前台等待，不监听网络端口，不读取配对文件。看到项目名只表示已接入。

用户在[网页](user-guide.md#编译与设备)点检查后，进程用自身 Python 运行当前工程的 `tools/escreen`，依次核对能力、交叉编译环境和设备状态。设备调用固定使用启动进程的单文件脚本，不需要另设 `PGS_RKCTL_REMOTE`。没有 SDK 不妨碍核对设备。不会调用单次内核查询、安装或传输命令。

按 Ctrl+C 退出项目；退出不撤销程序授权，关闭网页也不会结束进程。项目重新接入会得到新编号，须重新选择。授权撤销、到期、换绑或原通道断开后不能继续使用。不要自动换账号或重连旧授权。

### 单应用部署

开发版需两端工作台、`rkctl-remote capabilities --json` 的 `deploy=1`、编译端 PGS CLI 0.3.0 的部署命令及板端支持 `pgs-pkg deploy` 的固件。旧固件不会自动更新。配套设备端可通过同一笔 `launch:<id>` 自动切换，预检中的 `switch_app` 表示执行时会退出当前应用，未保存进度可能丢失。不要另外发按键、终止进程或直接从 ADB 运行应用。

安装时先用 `full`、`ask` 或 `files` 入口及独立核对的公钥，在工程中执行下面的暂存命令。为每一步生成独立请求号。若设备没有精确版本的运行库，也没有匹配的本地缓存，按[逐次文件传输](#逐次文件传输)另行发送配套的 `.pgslib` 至同一交换目录，保留签名清单指定的文件名。

```bash
STAGE_ID=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
tools/escreen device stage "${TARGET[@]}" "$PACKAGE" --public-key "$VERIFIED_PUB" --request-id "$STAGE_ID" --json
```

`full` / `ask` 复用同一个 `TARGET`；如只有 `files`，换用 `deploy` 授权并重设入口、站点和板卡。网页操作只需按上节接入项目；用户明确要求 Agent 提交时，先从列表选择原样的 `pick`，不传脚本、密钥或路径。

```bash
TARGET=(--station "$STATION" --program "$HANDLE" --board "$BOARD" --session build-a)
tools/escreen device deploy-list "${TARGET[@]}" --json
tools/escreen device deploy-plan "${TARGET[@]}" --pick "$PICK" --json
REQUEST_ID=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
tools/escreen device deploy "${TARGET[@]}" --pick "$PICK" --request-id "$REQUEST_ID" --json
tools/escreen device deploy-receipt "${TARGET[@]}" --request-id "$REQUEST_ID" --json
```

`full` 下 `deploy` 预检后立即执行，包括降级、非官方可信源或覆盖备份。需要只读预检时使用 `deploy-plan`。`ask` / `deploy` 下 `pending` 只表示交给接板人，只有接板端管理网页可以决定本次操作。只认本次 `result.deployment.state=succeeded`，核对 `plan.version` 和 `verified`：安装或回滚为 `installed`，只更新正式版备份为 `backed_up`，恢复为 `restored`，启动为 `running`，卸载为 `removed`。拒绝、失效或未知都不自动重试。响应丢失保留原会话，只查 `deploy-receipt`；授权结束后由接板人按原请求号查任务。文件 `receipt` 和部署 `deploy-receipt` 不通用。

### 单次截图

复用 `full` / `ask`，也可单独申请 `--scope screen`。`full` 直接取图，其他两种逐张审批。仅有只读或文件授权不能截图。核对单文件客户端 `capabilities --json` 返回 `screen=1`、EScreen 工程的 `tools/escreen capabilities --json` 包含 `device screenshot`、本次 `device status` 的 `can_request_screen=true`。

- **仅网页查看**：在首页实时画面上方点「截屏」即可本地下载，不另发 Agent 请求。
- **用户明确要交给 Agent**：在可信工程根目录，沿用上文的 `TARGET`，每次生成新请求号及新文件名。逐次核对时请接板人确认「编译端程序 / Agent」及请求号。

```bash
REQUEST_ID=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
tools/escreen device screenshot "${TARGET[@]}" --request-id "$REQUEST_ID" \
  --out "./screen-$REQUEST_ID.png" --json
```

等待确认最长 120 秒。拒绝、超时、断线或失败都不自动重试。仅在本次成功时使用 `artifacts` 中的新文件并核对长度、SHA-256，勿把图片或字节流写进日志。不要使用网页保留会话或底层 `adb frame` 代替业务命令。

**设备条件**：ESCREEN 1.91‘ 的 Buildroot 固件、支持无终端二进制通道的 ADB、设备上的 Python 3（含 fcntl、mmap、array、hashlib）及可读取当前 DRM 显示帧的权限。只接受固定显示节点、单层全屏、线性 XR24/RG16。遇到 `FRAME_BUSY` 等画面稳定；`FRAME_LAYERS` 不拼凑图层；`FRAME_PERMISSION` / `FRAME_UNAVAILABLE` 请核对固件，不自动提权、不改用其他设备节点。

### 逐次文件传输

先核对离线 `capabilities --json` 返回 `result.files=1`，且受限入口的 `doctor` 返回 `result.program.scope` 为 `files`、`ask` 或 `full`，并有 `transfer.request` 能力。沿用上面的 Bash 数组，保留 `--program`、`--board` 和同一 `--session`。不要换用本机 ADB、原配对或管理员客户端。

示例中的请求号仅作示范。每次新操作分配唯一请求号（1–128 字符，字母、数字及 `_.:-`），执行前记录。两条命令彼此独立，非完全接管时分别需要接板人确认：

```bash
"${RK[@]}" adb pull /tmp/boardduet/result.bin ./result.bin \
  --request-id test-42-read --max-bytes 2097152 --purpose '取回本次测试输出' --json
"${RK[@]}" adb push ./sample.bin /tmp/boardduet/sample-42.bin \
  --request-id test-42-write --purpose '发送本次测试数据，不执行' --json
```

- 设备仅限 `/tmp/boardduet/` 下的文件。文件名以英文字母或数字开头，后续可带点、横线、下划线，最长 128 字符。要求支持无 PTY 的 ADB Shell v2、标准文件工具、SHA-256 和硬链接。交换目录归 ADB 账户所有，权限 700，首次批准新建文件时可创建。取回只接受同账户持有的单链接普通文件。两端均不覆盖目标。非空文件最大 64 MiB；取回默认上限 16 MiB，`--max-bytes` 以字节指定。用途为可选单行，最多 160 字。
- 客户端先提交元数据。`full` 自动批准，`files` 和 `ask` 等待确认。只提交加 `--submit-only`；状态为 `approved` 后，在有效期内用**相同参数、同一请求号**去掉该选项开始传输。每个授权同时最多一笔未完成的文件请求。接板人可在网页批准或拒绝，也可在接板电脑查 `program list`，用 `program approve-file --board 别名 --id 授权编号 --job-id 文件任务号 --request-id 请求号`；拒绝用 `reject-file`。
- 申请最长 300 秒且不超过程序授权期限。客户端 `--timeout` 控制等待和传输检查，默认 120 秒、最大 300 秒；设备传输限 45 秒，文件分块空闲 30 秒失效。分块最多 512 KiB。接板端校验后才新建文件，取回端校验并再次核对授权后才发布本地文件。临时副本在完成、中断或过期时清理，不可通过普通固件缓存取回。
- `--json` 返回 `result.kind=transfer`、`job_id`、`request_id`、`direction`、`state` 等，不将二进制内容写到终端。成功含 `size`（字节）、`sha256`、`exit_code=0`。设备结果不明时退出码可能为空。传输命令成功为 0，申请被拒绝、校验失败或连接异常为 2，Ctrl+C 为 130。仅提交或查询返回 0 时仍须看状态，不能据此宣称已写入。
- `pending` 等待审批，`approved` 等待程序开始，`reading/downloading` 为取回，`uploading/writing` 为发送，`succeeded` 表示双方已核对数据。拒绝、过期、撤销或中断时不要改用其他通道。写入丢回复时客户端只查询原请求。收到 `RESULT_UNKNOWN` 或 `unknown` 时不重试写入，也不生成新号；通道已失效时由接板人在本机查原请求。

### 跟踪本人任务

仅 `files` 和 `propose` 可以查询自己在该授权、该会话下的相应任务。文件申请立即有任务号；烧录要实际批准执行后才有。每个分块、日志批次和串口跟随都使用同一个授权，不跟随网页切站。

```bash
"${RK[@]}" job find --request-id test-42-write --json
"${RK[@]}" job get "$JOB_ID" --json
"${RK[@]}" job logs "$JOB_ID" --after 0 --json
"${RK[@]}" job watch "$JOB_ID" --after 0 --timeout 60s --jsonl
"${RK[@]}" serial tail --follow --timeout 15s --jsonl
```

`job watch` 只观察，不启动传输；结束时成功返回 0，任务未成功返回 3，等待超时返回 2，不会取消任务。串口只读批准之后的输出，Ctrl+C 停止订阅。

## 向接板人发送图文提示

先核对接板人确认的别名和 `doctor --json` 返回的 `result.can_notify`。**程序授权**使用上面的 Bash 数组，例如 `"${RK[@]}" notify --text '这是模拟预览' --image ./clock.png --json`。提示只送达批准本次申请的接板端，标记申请编号末 8 位。不要省略数组中的授权参数。

以下示例仅用于**原独立配对**，沿用本页开头的 `RK`、`RK_BOARD` 和 `RK_SESSION`。

```sh
"$RK" notify --text '请用 USB 数据线连接键盘，在 VIA 的「通用配置」开启 USB HUB，再回到工作台点「检测设备」。屏幕不用单独接线。' --json
"$RK" notify --title '时钟界面预览' --text '这是模拟器截图，还未安装到设备。' --image ./clock.png --json
"$RK" notify --image ./via-usb-hub.png --json
```

- 正文最多 2000 字，可选单行标题最多 80 字。正文与图片至少提供一项。单张本地静态 PNG 或 JPEG，最多 720 KiB，每边不超过 4096 像素且总像素不超过 900 万。不要传 URL、HTML、凭据、私密截图或包含敏感元数据的照片。
- 回执只有提示 ID 和接收时间；成功表示工作台收到，不代表用户已读、同意、安装或验证。不会请求设备控制权，也不能借此上传固件、操作终端或批准任务。使用原沟通渠道确认反馈。
- 这是开发版功能。如果服务支持但 `"$RK" --help` 里没有 `notify`，请接板人在[管理界面仅更新客户端](user-guide.md#检查连接和更新-agent-客户端)。也可用本版仓库中的 `python3 rkctl_remote.py` 代替 `"$RK"`，沿用原配对文件。不要为升级单个脚本撤销或重建配对。服务不支持时，继续在原 AI 工具里说明。

## 串口和 ADB

```sh
"$RK" serial open --json
"$RK" serial exec --timeout 10s --json -- uname -r
"$RK" serial send --text 'version' --json
# 使用 send 返回的 result.cursor，只匹配该次输入之后的输出
"$RK" serial expect --after 123 --text '=>' --timeout 10s --json
"$RK" adb wait --timeout 60s --json
"$RK" adb shell --json -- uname -r
"$RK" adb push ./test.bin /tmp/test.bin --timeout 120s --json
"$RK" adb pull /tmp/result.log ./result.log --timeout 120s --json
```

- `serial exec` 需要已登录的 POSIX Shell，自动加入唯一结束标记和返回码。Bootloader 改用 `send`、`expect`；多次交互先 `serial claim`，完毕 `serial release`。发送原始字节如 `serial send --hex 03`，纯文本不换行可加 `--no-eol`；读取原始字节用 `serial tail --raw --json`，事件 raw 为 Base64。输入权过期、被接管或掉线后不自动重发。关闭端口用 `serial close`。
- 串口历史按字节和事件数双重限额淘汰。读取时 `gap: true` 表示旧记录已被丢弃，`expect` 遇到缺口返回 `LOG_GAP`。连续大输出时，`exec` 和 `expect` 只保留最近约 200 万字符，`truncated: true` 表示结果前段已被截去。不要依赖缺失内容做成功判定。
- ADB 默认走 USB；已绑定网络地址时可用 `adb connect` 和 `adb disconnect`。支持 `adb log --lines 200`（板端需有 logcat）、`adb reboot [bootloader|loader|recovery|fastboot]`。仅在确认板支持且任务需要时重启。不要假定所有板都能软件切换模式。
- push 的源与 pull 的目的都是编译服务器文件；另一端是板上绝对路径。pull 不覆盖已有文件。shell 参数按字面量传入，确需管道时显式使用板端 `sh -c`。没有接板电脑的 Shell 通道。

## 下载与核验

ESCREEN 1.91‘ eMMC 使用 ADB + Rockusb；Fastboot 仅保留兼容。可将 [BoardDuet Skill](../integrations/skills/boardduet/SKILL.md) 的目录放入 Agent 的技能目录，或使用发布附件 rkctl-remote.zip 中的 boardduet 目录。Skill 不含凭据，仍需配对。

确认已在接板端绑定过 ADB 和 Rockusb，核对实物为 ESCREEN 1.91‘。仅在获得交互授权且允许重启时执行 `"$RK" adb reboot loader --json`，否则人工进入 Loader。随后执行 `"$RK" devices wait --mode rockusb --timeout 30s --json`。只等待已绑定且唯一的 Rockusb 目标，不自动重启、重试写入或把 Maskrom 当作 Loader。

以 boot 单分区为例。**预览不会写板**。受限 Agent 上传或预览时需要有效授权，优先请接板人选择「仅提交方案」（`doctor` 的 `result.agent_propose` 为 true），不要为此申请 Shell 或自动烧录。交互、自动烧录授权也包含暂存能力。传入服务器文件时，客户端先分块上传并校验 SHA-256。也可单独 `artifact upload ./boot.img --json` 后通过 `--artifact boot=摘要` 引用。

```sh
"$RK" flash plan --mode rockusb --parts boot --image boot=./boot.img --purpose '更新显示驱动，验证开机画面' --reboot --json
# 或使用接板电脑已配置共享目录中的版本化产物
"$RK" flash plan --mode rockusb --source rockdev --build B42 --parts boot --reboot --json
```

第二种方式由构建端先写好源目录中的 B42/boot.img，再原子发布 B42/manifest.json（示意如下，sha256 替换为实际 64 位小写十六进制）：

```json
{"build":"B42","images":{"boot":{"file":"boot.img","size":123456,"sha256":"<sha256>"}}}
```

核对返回的 target、board、mode、parts、images、reboot、risks 后，使用其中**一个**计划的 plan_id。用途可选，单行最多 160 字，不含秘密。方案最多有效 15 分钟，不超过本次 Agent 授权期限。首次提交前记录会话名、plan_id 和唯一请求号；以下 ID 均为占位示例。

**优先提交审批**，同一会话用原请求号查询。即使有自动烧录权限，`flash request` 也不会启动任务。不要以 `flash run` 代替不支持的审批命令。

```sh
"$RK" flash request --plan PLAN_ID --request-id B42-bench1-boot-01 --json
"$RK" job find --request-id B42-bench1-boot-01 --json
# 仅在需要撤回、仍待确认时使用：
# "$RK" flash withdraw --plan PLAN_ID --request-id B42-bench1-boot-01 --json
```

- `kind=approval` 是审批回执，不是烧录任务。`pending` 等待接板人；`rejected` 已拒绝、`withdrawn` 已撤回、`expired` 已过期、`invalidated` 已失效（如更改配置、撤权或重启服务），均未执行。不要换请求号重试。
- 批准后同一个 `job find` 返回真实的 `job_id` 和执行状态。这时不能撤回，只能在步骤之间取消。只有取得任务号后才跟踪执行和验证：

```sh
"$RK" job watch JOB_ID --jsonl --timeout 900s
"$RK" job verify JOB_ID --text 'login:' --version '6.1.99' --timeout 90s --json
```

- 明确获准直接烧录时才用 `flash run --plan PLAN_ID --confirm PLAN_ID --request-id REQUEST_ID`。超出白名单时返回 `APPROVAL_REQUIRED`，使用原请求号查审批。已提交审批的方案不会因重试自动执行。接板端可在「任务记录」处理，或由本机管理员用原计划和请求号执行 `flash reject`，批准则用 `flash run` 并另加 `--confirm PLAN_ID`；远端的确认参数不代表本机授权。
- 提交成功不表示烧录成功。断线先 `job find` 或 `job get JOB_ID`，再 `job watch JOB_ID --after 事件序号 --jsonl`。任务列表 `job list --json`。请求取消 `job cancel JOB_ID` 只在步骤间生效；等待超时不会取消任务。
- verify 只验证最新成功任务。烧录前先连接串口并启用重启；启动标志按板卡设置，指定版本时额外等待 ADB 并核对 `uname -r`。没有合适启动标志时可单独查询 ADB。烧录状态、启动标志和版本匹配分开判断。报告原始失败原因，不能把烧录成功当作验证通过。
