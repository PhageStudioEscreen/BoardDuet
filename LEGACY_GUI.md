# Windows 旧版 Tk 烧录工具

基于 Rockchip `upgrade_tool` + `fastboot` 双模式的 Windows 图形化烧录工具，
等价替代 SDK 中的 `update.sh` 烧录脚本，每个分区可单独勾选，支持从 SMB 网络共享读取固件。

> 以下说明仅适用于原图形化工具。使用前先关闭 BoardDuet 服务；[rkcore.py](./rkcore.py) 为两者共用模块。

## 双烧录模式

顶部 **“⚡ 一键准备”** 按钮（快捷键 F6）**一次点击**自动完成整个就绪流程：

> 扫描固件来源 → 识别设备模式 → 自动切换标签页 → fastboot 自动查询设备分区 → 勾选就绪

| 设备状态 | 模式 |
|----------|------|
| Rockusb / Loader / Maskrom | upgrade_tool 标签页 |
| fastboot (bootloader) | fastboot 标签页 |

**自动链接（减少手动点击）**：
- 识别到 fastboot 设备 → 自动查询设备分区 (getvar all)
- 识别到 Rockchip 设备且尚未扫描固件 → 自动扫描固件来源
- 点击"开始烧录"时若未检测设备/未扫描固件 → 自动补全前置步骤后再弹出确认框
- 同一台设备重复识别不会重复查询分区，也不会覆盖你手动调整的勾选
- 两个标签页均提供 **全选 / 清空 / 反选** 按钮；勾选状态用 ✓ / — 显示

### 模式一：upgrade_tool 烧录

- **逐项勾选烧录**：Loader / Parameter / U-Boot / Trust / Boot / Recovery / Misc /
  OEM / Userdata / Rootfs 均可单独勾选或取消，执行顺序与原脚本 `all` 模式一致：
  `loader → parameter → uboot → trust → boot → recovery → misc → oem → userdata → rootfs`
- **整包升级**：勾选 `update.img` 时使用 `uf` 命令整包烧录（与分区项互斥）
- **擦除闪存**：`ef` 作为独立危险项保留，默认不勾选

### 模式二：fastboot 烧录

- 仅支持 5 个分区：**uboot / boot / oem / userdata / rootfs**（默认全部勾选）
- 识别设备 / 检测设备后**自动查询设备分区**，只显示设备上实际存在的分区
  （例如设备无 oem 分区时该行自动取消勾选）；也可手动点"查询设备分区 (getvar all)"刷新
- 镜像文件自动从"固件来源"扫描结果按分区名匹配（未扫描时烧录会自动先扫描），
  也可右键分区行更换镜像
- 多设备时通过序列号下拉框选择；可选烧录完成后自动 `reboot`
- `fastboot.exe` 和 `upgrade_tool.exe` 须[自行安装](./USER_GUIDE.md#设备工具)。程序会尝试自动检测，也可在对应页点「浏览」指定路径。

## 通用功能

- **网络固件源**：直接输入 SMB 共享目录，或设置环境变量 `RK_BENCH_UNC` 作为默认路径。例如
  `\\build-host\rk3506\sdk\rockdev`
- **本地固件源**：也可以扫描任意本地目录，自动识别镜像文件并显示大小
- **自定义路径**：右键任意行可单独更换镜像文件、仅烧录该项
- **实时日志**：逐行显示工具输出（GBK/UTF-8 自适应解码防乱码），成功/失败彩色标记
- **进度条 + 失败中止**：可配置"失败立即中止"与复位选项
- **配置记忆**：来源路径、勾选项、工具路径保存到 `flash_gui_config.json`

## 使用方法

1. 双击 `flash_gui.bat`（或运行 `python flash_gui.py`；加 `--fastboot` 参数直接打开 fastboot 页）
2. USB 连接设备后点击顶部 **“⚡ 一键准备”**（或按 F6），自动扫描固件并识别设备，直接就绪
3. **upgrade_tool 模式**：选择固件来源 → 扫描固件 (F5) → 勾选项 → 开始烧录 (F9)
4. **fastboot 模式**：检测设备 → 查询设备分区 (getvar all) → 确认勾选 → 开始烧录

## 网络共享需要凭据时

将示例中的服务器名、共享名及用户名替换为实际值，在 cmd 中执行以下命令并按提示输入密码：

```bat
net use \\build-host\rk3506 * /user:用户名
```

或到「控制面板 → 凭据管理器 → Windows 凭据」添加该地址的凭据。

## 快捷键

| 按键 | 功能 |
|------|------|
| F6   | 一键准备（扫描固件+识别设备+查分区） |
| F5   | 扫描固件 |
| F9   | 开始烧录 (upgrade_tool 页) |
