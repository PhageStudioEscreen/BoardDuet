# PGS escreen 191 · 预览验收

范围：RK3506、191 eMMC，正常系统使用 ADB，升级使用 Rockchip upgrade_tool。229 尚未适配；Fastboot 仅保留兼容入口。此预览用于三平台实板验收，不代表已通过实板验证。

下载对应平台独立版并核对 SHA256SUMS。首次在本机设置密码并核对板卡绑定；Windows 驱动和 Linux USB 规则见设备设置。Agent 另有 rkctl-remote.zip（含操作手册与 Skill）。Windows/macOS 暂无商业签名或公证。

先读设备、核对串口、确认可恢复，再对指定测试板执行已批准的 boot 更新。不要在生产设备上测试。验收项目见仓库 TODO.md。
