# 参与 BoardDuet 开发

先按 [快速开始](./README.md#快速开始) 建立虚拟环境。建议使用 CPython 3.12。用模拟设备提交最小复现；安全问题请按 [安全说明](./SECURITY.md) 私下报告。

## 测试

在激活的虚拟环境中运行：

```sh
python -m unittest discover -v
```

测试使用临时目录、模拟工具、回环端口和临时 SSH 服务，不需要开发板。Linux / macOS 上可选浏览器回归：

```sh
python -m pip install playwright
python -m playwright install chromium
python browser_qa.py
```

不要把真实设备、密钥或固件设为自动化测试的默认输入。涉及烧录、远程授权或设备选择的修改，请覆盖拒绝路径、任务去重和断线恢复；未进行实板测试时请明确说明。

## 打包

1. 从干净的检出构建，使用 `python build_packages.py`。已有可信 wheel 缓存时可改用 `python build_packages.py --wheels dist/wheels`。生成 DEB 需要 `dpkg-deb`。
2. 检查 `dist/release/SHA256SUMS`。在该目录运行 `sha256sum -c SHA256SUMS`。校验和用于检测文件变化，不代替发布者身份认证。
3. 核对许可证和[第三方声明](./THIRD_PARTY_NOTICES.md)，检查压缩包、DEB 和 Git 历史，不发布 SDK 工具、USB 驱动、私人配置、日志、密钥或固件。只使用本次清单列出的产物。
4. 在目标平台验证启动、登录、退出及无工具时的提示。实板写入仅在获准的测试板上进行，并事先准备恢复手段。

提交改动时描述目的、测试环境和已知限制。请确保有权贡献代码；第三方代码需标明来源与授权，不要用项目 MIT 声明替换上游版权信息。
