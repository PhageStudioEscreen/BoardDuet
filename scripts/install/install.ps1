# BoardDuet for Windows 11 x64. Works with Windows PowerShell 5.1 and PowerShell 7.
param([switch]$Preview, [switch]$NoStart)
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $repo = 'PhageStudioEscreen/BoardDuet'
    $file = 'BoardDuet-Windows-x86_64.exe'
    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    if ($env:OS -ne 'Windows_NT' -or $arch -ne 'AMD64') { throw 'Windows x64 required.' }
    $dir = Join-Path $env:LOCALAPPDATA 'BoardDuet'
    $exe = Join-Path $dir 'BoardDuet.exe'
    if (Get-Process -Name BoardDuet -ErrorAction SilentlyContinue) {
        throw 'Quit BoardDuet from Device Settings before upgrading.'
    }

    # /latest excludes previews; require the final checksum marker as well.
    $releases = Invoke-RestMethod -UseBasicParsing -Uri "https://api.github.com/repos/$repo/releases?per_page=100" -TimeoutSec 30
    $release = $releases | Where-Object {
        $names = @($_.assets | Where-Object { $_.state -eq 'uploaded' } | ForEach-Object { $_.name })
        ($_.prerelease -is [bool]) -and ($_.prerelease -eq $Preview.IsPresent) -and
            !$_.draft -and $_.published_at -and $_.tag_name -cmatch '^v[0-9]+\.[0-9]+\.[0-9]+$' -and
            $names -ccontains $file -and $names -ccontains 'SHA256SUMS'
    } | Sort-Object { [version]$_.tag_name.Substring(1) } -Descending | Select-Object -First 1
    if ($Preview) {
        if (!$release) { throw "No complete preview for $file" }
        Write-Warning 'Preview builds may be unstable.'
    } elseif (!$release) {
        throw "No stable release for $file. To explicitly install a potentially unstable preview, add -Preview."
    }
    $tag = $release.tag_name
    $base = "https://github.com/$repo/releases/download/$tag"
    Write-Host "Downloading BoardDuet $tag ($file)"
    $null = New-Item -ItemType Directory -Force -Path $dir
    $tmp = Join-Path $dir ([guid]::NewGuid().ToString() + '.tmp')
    try {
        $sums = Invoke-RestMethod -UseBasicParsing -Uri "$base/SHA256SUMS" -TimeoutSec 60
        $entries = @($sums -split '\r?\n' | Where-Object { $_ -cmatch ('^[0-9a-f]{64}  ' + [regex]::Escape($file) + '$') })
        if ($entries.Count -ne 1) { throw 'Missing or ambiguous checksum' }
        Invoke-WebRequest -UseBasicParsing -Uri "$base/$file" -OutFile $tmp -TimeoutSec 600
        if ((Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash -ne $entries[0].Substring(0,64)) {
            throw 'SHA-256 mismatch; not installed'
        }
        Write-Host 'SHA-256 OK'
        if ([IO.File]::Exists($exe)) {
            [IO.File]::Replace($tmp, $exe, [NullString]::Value)
        } else {
            [IO.File]::Move($tmp, $exe)
        }
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
    }
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    if ($desktop -and (Test-Path -LiteralPath $desktop)) {
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'BoardDuet.lnk'))
        $link.TargetPath = $exe
        $link.WorkingDirectory = $dir
        $link.Save()
    }
    Write-Host "Installed: $exe"
    if (!$NoStart) { Start-Process -FilePath $exe }
}
