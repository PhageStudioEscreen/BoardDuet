# 下载 v0.9.0 预览版

需要最新版本请用[一键部署](../README.md#一键安装或升级)。下面的命令仅用于复现固定版本。

[GitHub Pre-release](https://github.com/PhageStudioEscreen/BoardDuet/releases/tag/v0.9.0) 用于 191 三平台验收。仓库私有时，每台电脑需要用有仓库读取权限的 GitHub 账号登录。可以直接在浏览器下载，或安装 [GitHub CLI](https://cli.github.com/) 并执行 `gh auth login`。以下命令在空目录执行；不需要克隆仓库，也不用单独下载 Agent 包。请勿使用旧的 Actions 试构建清单校验新版本。

**Windows 11 x64 · PowerShell**

```powershell
$file = 'BoardDuet-Windows-x86_64.exe'
gh release download v0.9.0 -R PhageStudioEscreen/BoardDuet -p $file -p SHA256SUMS
if ($LASTEXITCODE -ne 0) { throw '下载失败' }
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()
if ((Get-Content -LiteralPath SHA256SUMS) -cnotcontains "$hash  $file") { throw '校验失败' }
Write-Output '校验通过，可以双击启动'
```

**Mac mini · Apple 芯片**

```sh
file=BoardDuet-macOS-arm64.zip
gh release download v0.9.0 -R PhageStudioEscreen/BoardDuet -p "$file" -p SHA256SUMS &&
  awk -v f="$file" '$2==f' SHA256SUMS | shasum -a 256 -c - &&
  ditto -x -k "$file" .
```

解压后将 BoardDuet.app 拖入「应用程序」。Intel Mac 请将上面的 arm64 改为 x86_64。

**Ubuntu x86_64 · DEB**

```sh
file=BoardDuet-Linux-x86_64.deb
gh release download v0.9.0 -R PhageStudioEscreen/BoardDuet -p "$file" -p SHA256SUMS &&
  awk -v f="$file" '$2==f' SHA256SUMS | sha256sum -c - &&
  sudo apt install "./$file"
```

安装后在应用菜单启动。先确认能启动和退出，连接 191 后按[验收清单](../TODO.md)记录结果。
