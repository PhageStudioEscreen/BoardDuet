"""Read-only Windows host checks. No feature changes, elevation or backend switching."""
import ctypes
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from boardduet import editor
from boardduet.core import require

QUERY = r"""
$ErrorActionPreference = 'SilentlyContinue'
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$system = Get-CimInstance Win32_ComputerSystem
$features = Get-CimInstance Win32_OptionalFeature -Filter "Name='HypervisorPlatform' OR Name='VirtualMachinePlatform'"
@{
 manufacturer = $cpu.Manufacturer
 ram = $system.TotalPhysicalMemory
 firmware = $cpu.VirtualizationFirmwareEnabled
 hypervisor = $system.HypervisorPresent
 whp = ($features | Where-Object Name -eq 'HypervisorPlatform').InstallState
 vmp = ($features | Where-Object Name -eq 'VirtualMachinePlatform').InstallState
 reboot = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
} | ConvertTo-Json -Compress
"""


DOCKER_QUERY = r"""
$ErrorActionPreference = 'SilentlyContinue'
$docker = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
 Where-Object DisplayName -eq 'Docker Desktop' | Select-Object -First 1
@{
 desktopVersion = $docker.DisplayVersion
 running = [bool](Get-Process -Name 'Docker Desktop')
} | ConvertTo-Json -Compress
"""


def open_settings(section):
    require(sys.platform == "win32" and section in ("recovery", "features"), "BAD_INPUT", "请选择 Windows 设置")
    # Never enable a component, request a reboot or change the Docker backend.
    if section == "recovery":
        os.startfile("ms-settings:recovery")
    else:
        os.startfile(str(Path(os.environ["SystemRoot"])/"System32/OptionalFeatures.exe"))
    return {}


def capability():
    try:
        value, size = ctypes.c_uint32(), ctypes.c_uint32()
        hr = ctypes.WinDLL("WinHvPlatform.dll", winmode=0x800).WHvGetCapability(
            0, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(size))
        if not hr and size.value == ctypes.sizeof(value):
            return bool(value.value)
    except (OSError, AttributeError):
        pass
    return None


def desktop():
    for key, sub in (("ProgramFiles", "Docker/Docker"), ("LOCALAPPDATA", "Programs/DockerDesktop"),
                     ("LOCALAPPDATA", "Docker")):
        if os.getenv(key):
            exe = Path(os.environ[key])/sub/"Docker Desktop.exe"
            if exe.is_file():
                return exe
    return None


def start():
    path = desktop() if sys.platform == "win32" else None
    require(path, "DOCKER_MISSING", "未找到 Docker Desktop，请从开始菜单打开。")
    editor.launch([str(path)])
    return {}


def capture(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)


def engine(exe):
    try:
        context = capture([exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
        if not (os.getenv("DOCKER_HOST") or context.stdout.decode().strip()).startswith("npipe://"):
            return dict(engine="context")
        reply = capture([exe, "info", "--format", "{{json .}}"])
        if reply.returncode:
            return dict(engine="denied" if b"denied" in reply.stderr.lower() else "offline")
        info = json.loads(reply.stdout)
        return dict(engine="ok" if info["OSType"] == "linux" and info["Architecture"] in ("x86_64", "amd64")
                    else "wrong", memory=info["MemTotal"], version=info["ServerVersion"])
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return dict(engine="unknown")


def query(script):
    try:
        shell = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
        data = json.loads(capture([str(shell), "-NoProfile", "-NonInteractive", "-Command", script]).stdout)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def storage():
    """Read Desktop's VM disk, not the client install path or Linux /var/lib/docker."""
    result = dict(backend="", drive="", folder="", free=None)
    try:
        settings = Path(os.environ["APPDATA"])/"Docker/settings-store.json"
        raw = json.loads(settings.read_text("utf-8-sig"))
        conf = {k.lower(): v for k,v in raw.items()}
        backend = str(conf.get("enginetypewindows","")).lower()
        result["backend"] = backend
        local = Path(os.environ["LOCALAPPDATA"])/"Docker"
        if backend == "docker-vmm":
            default, names = local/"vm-data", ("DockerDesktop.raw",)
        elif backend in ("wsl","wsl2"):
            default, names = local/"wsl", ("disk/docker_data.vhdx","data/ext4.vhdx","docker_data.vhdx")
        elif backend in ("hyper-v","hyperv"):
            default, names = Path(os.environ["PROGRAMDATA"])/"DockerDesktop/vm-data", ("DockerDesktop.vhdx",)
        else:
            return result
        custom = next((conf[k] for k in ("diskimagelocation","datafolder","vmdatafolder","wslfolder")
                       if isinstance(conf.get(k),str) and conf[k]), None)
        folder = Path(os.path.expandvars(custom)) if custom else default
        if not folder.is_absolute() or folder.drive.startswith("\\\\"):
            return result
        disk = next((folder/n for n in names if (folder/n).is_file()),None)
        if disk:
            directory = disk.resolve(strict=True).parent
            result.update(folder=str(directory), drive=directory.drive, free=shutil.disk_usage(directory).free)
    except (KeyError, AttributeError, OSError, ValueError, TypeError):
        pass
    return result


def docker():
    result = query(DOCKER_QUERY)
    path = desktop()
    cli = path.parent/"resources/bin/docker.exe" if path else None
    if not cli or not cli.is_file():
        cli = shutil.which("docker.exe")
    result.update(home=str(Path.home()), desktop=bool(path or result.get("desktopVersion")), canStart=bool(path))
    result.update(engine(str(cli)) if cli else dict(engine="missing"))
    result["storage"] = storage()
    return result


def inspect():
    result = query(QUERY)
    manufacturer = (result.pop("manufacturer", None) or platform.processor()).lower()
    # AMD64 is the instruction set, not proof that this is an AMD processor.
    vendor = "Intel" if "intel" in manufacturer else "AMD" if "authenticamd" in manufacturer or manufacturer == "amd" else ""
    result.update(build=sys.getwindowsversion().build, cpu=platform.machine(), vendor=vendor, cores=os.cpu_count(),
                  home=str(Path.home()), free=shutil.disk_usage(Path.home()).free, capability=capability())
    if result.get("whp") != 1 or result.get("vmp") != 1:
        # A working alternative backend must not be disabled by VMM prerequisites.
        result["compatible"] = docker()["engine"] == "ok"
    return result
