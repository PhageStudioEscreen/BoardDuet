# BoardDuet · Agent 命令手册

尚未配对或需要连接另一台接板服务器？先读[编译服务器 Agent 接入指南](https://github.com/PhageStudioEscreen/BoardDuet/blob/main/docs/agent-setup.md)。

运行位置：Linux 编译服务器。需 Python 3.9+ 标准库、已安装的单文件客户端、配对文件和可用的 SSH 隧道。Windows 本机同名命令可换为 `.\rkctl.bat`，macOS 和 Linux 为 `python3 rkctl.py`。先显式选板，给并发 Agent 分配不同的 `RK_SESSION`。

```sh
RK="$HOME/.local/bin/rkctl-remote"
export RK_BOARD=escreen-191 RK_SESSION=build-a
"$RK" doctor --json
"$RK" devices list --json
"$RK" serial tail --lines 80 --json
"$RK" serial tail --follow --jsonl --timeout 30s
```

`doctor` 列出绑定别名、工具、授权、串口状态和最近任务。核对目标后再写。默认只读，权限不足时请在本机工作台授权，不尝试绕过。退出码 0 表示该动作成功、2 表示命令/连接错误、3 表示任务未成功或串口命令非零退出。结构化结果在 stdout，`--json` 是一个对象，流式输出使用 `--jsonl`。设备命令前加 `--`，防止设备参数被客户端解析。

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

191 eMMC 使用 ADB + Rockusb；Fastboot 仅保留兼容。可将 [BoardDuet Skill](../integrations/skills/boardduet/SKILL.md) 的目录放入 Agent 的技能目录，或使用发布附件 rkctl-remote.zip 中的 boardduet 目录。Skill 不含凭据，仍需配对。

确认已在接板端绑定过 ADB 和 Rockusb，核对实物为 191。仅在获得交互授权且允许重启时执行 `"$RK" adb reboot loader --json`，否则人工进入 Loader。随后执行 `"$RK" devices wait --mode rockusb --timeout 30s --json`。只等待已绑定且唯一的 Rockusb 目标，不自动重启、重试写入或把 Maskrom 当作 Loader。

以 boot 单分区为例。**预览不会写板**。传入服务器文件时，客户端先分块上传并校验 SHA-256；需要有效的交互或分区授权。也可单独 `artifact upload ./boot.img --json` 后通过 `--artifact boot=摘要` 引用。

```sh
"$RK" flash plan --mode rockusb --parts boot --image boot=./boot.img --reboot --json
# 或使用接板电脑已配置共享目录中的版本化产物
"$RK" flash plan --mode rockusb --source rockdev --build B42 --parts boot --reboot --json
```

第二种方式由构建端先写好源目录中的 B42/boot.img，再原子发布 B42/manifest.json（示意如下，sha256 替换为实际 64 位小写十六进制）：

```json
{"build":"B42","images":{"boot":{"file":"boot.img","size":123456,"sha256":"<sha256>"}}}
```

核对返回的 target、board、mode、parts、images、reboot、risks 后，使用其中**一个**计划的 plan_id。服务端重启、改配置或超过 15 分钟后需重新预览。使用真实、唯一、首次提交前就记录好的请求号；以下 ID 均为占位示例。

```sh
"$RK" flash run --plan PLAN_ID --request-id B42-bench1-boot-01 --json
"$RK" job find --request-id B42-bench1-boot-01 --json
"$RK" job watch JOB_ID --jsonl --timeout 900s
"$RK" job verify JOB_ID --text 'login:' --version '6.1.99' --timeout 90s --json
```

- 本机 CLI 提交另须 `--confirm PLAN_ID`；远端不接受此参数作为授权。Agent 提交超出白名单的计划后，请人在本机“任务记录”确认。不要把新的请求号用于重试。
- 提交成功不表示烧录成功。断线先 `job find` 或 `job get JOB_ID`，再 `job watch JOB_ID --after 事件序号 --jsonl`。任务列表 `job list --json`。请求取消 `job cancel JOB_ID` 只在步骤间生效；等待超时不会取消任务。
- verify 只验证最新成功任务。烧录前先连接串口并启用重启；启动标志按板卡设置，指定版本时额外等待 ADB 并核对 `uname -r`。没有合适启动标志时可单独查询 ADB。烧录状态、启动标志和版本匹配分开判断。报告原始失败原因，不能把烧录成功当作验证通过。
