# BoardDuet · Agent 命令手册

尚未配对或需要连接另一台接板服务器？先读[编译服务器 Agent 接入指南](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/agent-setup.md)。

运行位置：Linux 编译服务器。需 Python 3.9+ 标准库、已安装的单文件客户端、配对文件和可用的 SSH 隧道。Windows 源码版的本机命令使用 `.\scripts\launch\rkctl.bat`（兼容包使用 `.\rkctl.bat`），macOS 和 Linux 为 `python3 rkctl.py`。先显式选板，给并发 Agent 分配不同的 `RK_SESSION`。

```sh
RK="$HOME/.local/bin/rkctl-remote"
export RK_BOARD=escreen-191 RK_SESSION=build-a
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
"$RK" serial tail --follow --jsonl --timeout 30s
```

`doctor` 列出绑定别名、工具、授权、串口状态和最近任务。核对目标后再写。默认只读，权限不足时请在本机工作台授权，不尝试绕过。退出码 0 表示该动作成功、2 表示命令/连接错误、3 表示任务未成功或串口命令非零退出。结构化结果在 stdout，`--json` 是一个对象，流式输出使用 `--jsonl`。设备命令前加 `--`，防止设备参数被客户端解析。

ESCREEN 1.91‘ 已连接到键盘，**不要要求用户单独接屏幕**。在连接键盘的电脑上打开[键盘驱动 VIA](https://via.phagestudio.cn/)，选择「通用配置 → USB HUB」。BoardDuet 的「新手指南」可查看开关示例。未发现 ADB 不代表开关一定关闭；结合 `devices list` 的各通道错误码和 Rockusb 的 `mode` 判断。只把明确报告的 `loader` 当作 Loader，`maskrom`、`unknown` 或没有模式字段时不要推断。设备别名以「设备设置」为准，不能用显示型号代替。

## 向接板人发送图文提示

使用已有配对的编译机单文件客户端，沿用上面的 `RK_BOARD` 和 `RK_SESSION`。先核对接板人确认的别名和 `doctor --json` 返回的 `result.can_notify`。适合在需要连接键盘、展示界面预览或解释失败时主动发送简短提示，不用轮询刷屏。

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

以 boot 单分区为例。**预览不会写板**。受限 Agent 上传或预览时需要限时授权，优先请接板人选择「仅提交方案」（`doctor` 的 `result.agent_propose` 为 true），不要为此申请 Shell 或自动烧录。交互、自动烧录授权也包含暂存能力。传入服务器文件时，客户端先分块上传并校验 SHA-256。也可单独 `artifact upload ./boot.img --json` 后通过 `--artifact boot=摘要` 引用。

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

- 明确获准直接烧录时才用 `flash run --plan PLAN_ID --request-id REQUEST_ID`。超出白名单时返回 `APPROVAL_REQUIRED`，使用原请求号查审批。已提交审批的方案不会因重试自动执行。接板端可在「任务记录」处理，或由本机管理员用原计划和请求号执行 `flash reject`，批准则用 `flash run` 并另加 `--confirm PLAN_ID`；远端的确认参数不代表本机授权。
- 提交成功不表示烧录成功。断线先 `job find` 或 `job get JOB_ID`，再 `job watch JOB_ID --after 事件序号 --jsonl`。任务列表 `job list --json`。请求取消 `job cancel JOB_ID` 只在步骤间生效；等待超时不会取消任务。
- verify 只验证最新成功任务。烧录前先连接串口并启用重启；启动标志按板卡设置，指定版本时额外等待 ADB 并核对 `uname -r`。没有合适启动标志时可单独查询 ADB。烧录状态、启动标志和版本匹配分开判断。报告原始失败原因，不能把烧录成功当作验证通过。
