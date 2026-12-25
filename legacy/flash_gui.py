#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RK 平台固件烧录图形化工具 (Windows)
====================================
双烧录模式（根据连接设备所处模式自动识别）：
  1. upgrade_tool 模式 (Rockusb / Loader / Maskrom)
     基于 Rockchip upgrade_tool（与 update.sh 烧录脚本等价），
     每个分区/镜像可单独勾选，按固定顺序执行。
  2. fastboot 模式 (设备已进入 fastboot / bootloader)
     基于 fastboot.exe，支持 uboot / boot / oem / userdata / rootfs 分区；
     可通过 getvar all 查询设备实际分区后勾选烧录。
  - 支持本地目录 与 SMB 网络共享（如 \\\\build-host\\rk3506\\sdk\\rockdev）作为固件源
  - 实时显示工具输出日志、进度、设备检测

纯 Python 标准库实现（tkinter），无需第三方依赖。
运行:  python -m legacy.flash_gui   或双击 flash_gui.bat
"""

import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from boardduet.core import (
    FB_KEY,
    FB_PART_SPECS,
    KEY2SPEC,
    PART_KEYS,
    ROOT,
    SPECS,
    Fault,
    commands,
    instance_lock,
    parse_getvar,
    scan,
    tool_paths,
)

APP_TITLE = "RK 固件烧录工具 (upgrade_tool + fastboot GUI v1.1)"
SCRIPT_DIR = str(ROOT)
CONFIG_PATH = os.path.join(SCRIPT_DIR, "flash_gui_config.json")
DEFAULT_UNC = os.environ.get("RK_BENCH_UNC", "")
EXAMPLE_UNC = r"\\build-host\rk3506\sdk\rockdev"
DEFAULT_TOOLS = tool_paths()
DEFAULT_TOOL = str(DEFAULT_TOOLS["rockusb"])
DEFAULT_FASTBOOT_LOCAL = str(DEFAULT_TOOLS["fastboot"])

LOG_TAGS = {
    "ok":    "#1a7f37",   # 成功
    "fail":  "#c62828",   # 失败
    "warn":  "#e65100",   # 警告
    "step":  "#0b5394",   # 步骤开始
    "info":  "#555555",   # 普通信息
}


def fmt_size(n):
    if n is None:
        return "-"
    if n >= 1024 * 1024:
        return "%.1f MB" % (n / 1048576.0)
    if n >= 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%d B" % n


def ts():
    return time.strftime("[%H:%M:%S] ")


class FlashApp:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1080x860")
        self.root.minsize(960, 700)

        # ------- 状态 -------
        self.q = queue.Queue()
        self.stop_flag = threading.Event()
        self.busy = False
        self.proc = None
        self.checked = {s[0]: False for s in SPECS}
        self.fileinfo = {}          # key -> {'path','size','status'}
        self.paths = {}             # key -> 用户自定义路径覆盖
        self.var_mode = tk.StringVar(value="net")     # local / net
        self.var_local = tk.StringVar(value="")
        self.var_net = tk.StringVar(value=DEFAULT_UNC)
        self.var_rd = tk.BooleanVar(value=True)       # 烧录完成后复位 (rd)
        self.var_abort = tk.BooleanVar(value=True)    # 失败立即中止
        self.steps = []
        # ------- fastboot 模式状态 -------
        self.fb_serials = []            # 检测到的设备序列号
        self.fb_parts = {}              # 分区名 -> 大小(字节)
        self.fb_parts_serial = ""       # 已成功查询过分区的设备序列号
        # ------- 交互链接（前置步骤完成后自动继续的动作） -------
        self._fb_start_intent = False   # 未检测到设备时用户点击了“开始烧录”
        self._fb_start_single = None    # 该次点击对应的单项分区名
        self._ut_start_intent = False   # 未扫描固件来源时用户点击了“开始烧录”
        self._ut_start_single = None
        self._fb_scan_intent = False    # fastboot 烧录等待固件扫描完成
        self.prepare_scan = False       # “一键准备”流程进行中
        self.fb_checked = {}            # 分区名 -> 是否勾选
        self.fb_paths = {}              # 分区名 -> 自定义镜像路径
        self.fb_order = []              # 分区表格显示/烧录顺序
        self.var_fb_serial = tk.StringVar(value="")
        self.var_fb_reboot = tk.BooleanVar(value=True)  # fastboot 烧录完成后 reboot
        self.fb_steps = []
        # 默认展示并勾选 5 个可烧录分区（uboot/boot/oem/userdata/rootfs）
        self.fb_order = [p[0] for p in FB_PART_SPECS]
        self.fb_checked = {p[0]: True for p in FB_PART_SPECS}

        self._build_ui()
        self._load_config()
        self._render_all()
        self._render_fb_all()
        self.root.after(80, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<F5>", lambda e: self.scan_source())
        self.root.bind("<F9>", lambda e: self.start_flash())
        self.root.bind("<F6>", lambda e: self.prepare_all())

        if os.path.isfile(self.tool_path):
            self._log("升级工具: %s" % self.tool_path, "info")
        else:
            self._log("警告: 未找到升级工具 %s，请手动指定" % self.tool_path, "warn")
        self._ensure_realtime_log()

    def _ensure_realtime_log(self):
        """确保 config.ini 启用 stdout_buffer_off，使升级工具实时逐行输出日志。
        (工具在 stdout 为管道时默认块缓冲，日志会攒到进程结束才一次性输出)"""
        cfg = os.path.join(SCRIPT_DIR, "config.ini")
        try:
            text = open(cfg, "r", encoding="utf-8", errors="replace").read()
        except OSError:
            return
        for line in text.splitlines():
            s = line.strip()
            if s.lower().startswith("stdout_buffer_off") and not s.startswith("#"):
                return  # 已启用
        lines = []
        changed = False
        for line in text.splitlines():
            if line.strip().lstrip("#").strip().lower().startswith("stdout_buffer_off") and not changed:
                lines.append("stdout_buffer_off=true")
                changed = True
            else:
                lines.append(line)
        if not changed:
            lines.append("stdout_buffer_off=true")
        try:
            with open(cfg, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self._log("已在 config.ini 启用 stdout_buffer_off=true（升级工具实时日志）", "info")
        except OSError:
            pass

    # ================================================================== UI
    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=24, font=("Microsoft YaHei UI", 9))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

        # ---------- 顶部：固件来源 + 烧录模式识别（两页共用，同一行） ----------
        frm_top = ttk.Frame(self.root, padding=(8, 6, 8, 2))
        frm_top.pack(fill="x")

        ttk.Label(frm_top, text="固件来源:").pack(side="left")
        ttk.Radiobutton(frm_top, text="本地", value="local",
                        variable=self.var_mode, command=self._on_mode_change).pack(side="left", padx=(4, 0))
        ttk.Radiobutton(frm_top, text="网络", value="net",
                        variable=self.var_mode, command=self._on_mode_change).pack(side="left", padx=(2, 0))

        self.entry_src = ttk.Entry(frm_top)
        self.entry_src.pack(side="left", fill="x", expand=True, padx=4)
        self.entry_src.insert(0, DEFAULT_UNC)

        ttk.Button(frm_top, text="浏览…", width=7, command=self._browse_dir).pack(side="left", padx=2)
        if DEFAULT_UNC:
            ttk.Button(frm_top, text="默认共享", width=9, command=self._use_default_net).pack(side="left", padx=2)
        self.btn_scan = ttk.Button(frm_top, text="扫描固件 (F5)", width=13, command=self.scan_source)
        self.btn_scan.pack(side="left", padx=2)

        ttk.Separator(frm_top, orient="vertical").pack(side="left", fill="y", padx=6)

        ttk.Label(frm_top, text="烧录模式:").pack(side="left")
        self.btn_identify = ttk.Button(frm_top, text="⚡ 一键准备", command=self.prepare_all)
        self.btn_identify.pack(side="left", padx=4)
        self.lbl_detect = ttk.Label(frm_top, text="未检测", foreground="#666666")
        self.lbl_detect.pack(side="left", padx=2)

        # ---------- 双模式标签页 ----------
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=8, pady=(4, 2))
        tab_ut = ttk.Frame(self.nb)
        tab_fb = ttk.Frame(self.nb)
        self.nb.add(tab_ut, text="  upgrade_tool 烧录 (Rockusb / Loader / Maskrom)  ")
        self.nb.add(tab_fb, text="  fastboot 烧录 (uboot/boot/oem/userdata/rootfs)  ")

        # ---------- ① 升级工具（upgrade_tool 页，与 fastboot 页的 fastboot.exe 位置对应） ----------
        frm_ut_dev = ttk.LabelFrame(tab_ut, text=" ① 升级工具 ", padding=6)
        frm_ut_dev.pack(fill="x", padx=8, pady=(8, 2))

        ttk.Label(frm_ut_dev, text="upgrade_tool.exe:").grid(row=0, column=0, sticky="e")
        self.entry_tool = ttk.Entry(frm_ut_dev)
        self.entry_tool.grid(row=0, column=1, columnspan=4, sticky="ew", padx=4)
        self.entry_tool.insert(0, DEFAULT_TOOL)
        ttk.Button(frm_ut_dev, text="浏览…", width=8, command=self._browse_tool).grid(row=0, column=5, padx=2)
        self.btn_ld = ttk.Button(frm_ut_dev, text="检测设备 (ld)", width=14, command=self.check_device)
        self.btn_ld.grid(row=0, column=6, padx=2)
        frm_ut_dev.columnconfigure(1, weight=1)

        # ---------- ② 烧录项列表 ----------
        frm_mid = ttk.LabelFrame(tab_ut, text=" ② 烧录项（单击/双击行切换勾选；右键可改文件、单项烧录） ", padding=4)
        frm_mid.pack(fill="both", expand=True, padx=8, pady=4)

        cols = ("check", "name", "cmd", "file", "size", "status")
        self.tree = ttk.Treeview(frm_mid, columns=cols, show="headings", height=13)
        widths = {"check": 52, "name": 185, "cmd": 175, "file": 350, "size": 85, "status": 90}
        anchors = {"check": "center", "size": "e", "status": "center"}
        headings = {"check": "选择", "name": "烧录项", "cmd": "工具命令", "file": "镜像文件", "size": "大小", "status": "状态"}
        for c in cols:
            self.tree.heading(c, text=headings[c])
            self.tree.column(c, width=widths[c], anchor=anchors.get(c, "w"), stretch=(c == "file"))
        self.tree.tag_configure("on", foreground="#1a7f37")
        self.tree.tag_configure("off", foreground="#9a9a9a")

        ybar = ttk.Scrollbar(frm_mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        ybar.pack(side="right", fill="y")

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-Button-1>", self._on_tree_dblclick)
        self.tree.bind("<Button-3>", self._on_tree_rclick)

        self.tree_menu = tk.Menu(self.root, tearoff=0)

        # ---------- fastboot 标签页 ----------
        frm_fb_dev = ttk.LabelFrame(tab_fb, text=" ① fastboot 设备 ", padding=6)
        frm_fb_dev.pack(fill="x", padx=6, pady=(6, 3))

        ttk.Label(frm_fb_dev, text="fastboot.exe:").grid(row=0, column=0, sticky="e")
        self.entry_fb = ttk.Entry(frm_fb_dev)
        self.entry_fb.grid(row=0, column=1, columnspan=4, sticky="ew", padx=4)
        self.entry_fb.insert(0, DEFAULT_FASTBOOT_LOCAL)
        ttk.Button(frm_fb_dev, text="浏览…", width=8, command=self._browse_fastboot).grid(row=0, column=5, padx=2)
        self.btn_fb_detect = ttk.Button(frm_fb_dev, text="检测设备", width=10, command=self.fb_detect)
        self.btn_fb_detect.grid(row=0, column=6, padx=2)

        ttk.Label(frm_fb_dev, text="设备序列号:").grid(row=1, column=0, sticky="e", pady=(6, 0))
        self.fb_serial_combo = ttk.Combobox(frm_fb_dev, textvariable=self.var_fb_serial,
                                            state="readonly", values=[], width=24)
        self.fb_serial_combo.grid(row=1, column=1, sticky="w", padx=4, pady=(6, 0))
        self.fb_serial_combo.bind("<<ComboboxSelected>>", lambda e: self._render_fb_all())
        self.lbl_fb_dev = ttk.Label(frm_fb_dev, text="未检测设备", foreground="#666666")
        self.lbl_fb_dev.grid(row=1, column=2, columnspan=3, sticky="w", padx=8, pady=(6, 0))
        frm_fb_dev.columnconfigure(1, weight=1)

        frm_fb_part = ttk.LabelFrame(tab_fb, text=" ② 设备分区（getvar all 查询后勾选；默认勾选 uboot/boot/oem/userdata/rootfs） ", padding=4)
        frm_fb_part.pack(fill="both", expand=True, padx=6, pady=3)

        fb_tb = ttk.Frame(frm_fb_part)
        fb_tb.pack(side="bottom", fill="x", padx=4, pady=(0, 2))
        ttk.Button(fb_tb, text="全选", width=6, command=self._fb_select_all).pack(side="left", padx=2)
        ttk.Button(fb_tb, text="清空", width=6, command=self._fb_clear_all).pack(side="left", padx=2)
        ttk.Button(fb_tb, text="反选", width=6, command=self._fb_invert_all).pack(side="left", padx=2)

        fcols = ("check", "part", "size", "file", "status")
        self.fb_tree = ttk.Treeview(frm_fb_part, columns=fcols, show="headings", height=10)
        fwidths = {"check": 52, "part": 130, "size": 90, "file": 380, "status": 100}
        fheads = {"check": "选择", "part": "分区", "size": "大小", "file": "镜像文件", "status": "状态"}
        for c in fcols:
            self.fb_tree.heading(c, text=fheads[c])
            self.fb_tree.column(c, width=fwidths[c],
                                anchor=("center" if c in ("check", "status") else ("e" if c == "size" else "w")),
                                stretch=(c == "file"))
        self.fb_tree.tag_configure("on", foreground="#1a7f37")
        self.fb_tree.tag_configure("off", foreground="#9a9a9a")
        ybar3 = ttk.Scrollbar(frm_fb_part, orient="vertical", command=self.fb_tree.yview)
        self.fb_tree.configure(yscrollcommand=ybar3.set)
        self.fb_tree.pack(side="top", fill="both", expand=True)
        ybar3.pack(side="right", fill="y", expand=False)
        self.fb_tree.bind("<Button-1>", self._on_fb_tree_click)
        self.fb_tree.bind("<Double-Button-1>", self._on_fb_tree_dblclick)
        self.fb_tree.bind("<Button-3>", self._on_fb_tree_rclick)
        self.fb_tree_menu = tk.Menu(self.root, tearoff=0)

        self.btn_fb_getvar = ttk.Button(frm_fb_part, text="查询设备分区 (getvar all)", command=self.fb_getvar)
        self.btn_fb_getvar.pack(side="bottom", fill="x", padx=4, pady=4)

        frm_fb_run = ttk.LabelFrame(tab_fb, text=" ③ 执行 ", padding=6)
        frm_fb_run.pack(fill="x", padx=6, pady=(3, 6))

        self.btn_fb_start = ttk.Button(frm_fb_run, text="▶ 开始烧录", command=self.fb_start_flash)
        self.btn_fb_start.grid(row=0, column=0, padx=2)
        self.btn_fb_stop = ttk.Button(frm_fb_run, text="■ 停止", command=self.stop, state="disabled")
        self.btn_fb_stop.grid(row=0, column=1, padx=2)
        ttk.Checkbutton(frm_fb_run, text="完成后 reboot", variable=self.var_fb_reboot).grid(row=0, column=2, padx=8)
        self.fb_progress = ttk.Progressbar(frm_fb_run, mode="determinate", length=200)
        self.fb_progress.grid(row=0, column=3, padx=10, sticky="ew")
        self.lbl_fb_status = ttk.Label(frm_fb_run, text="就绪", width=24, anchor="w")
        self.lbl_fb_status.grid(row=0, column=4, padx=4)
        frm_fb_run.columnconfigure(3, weight=1)

        # ---------- ③ 选项 ----------
        frm_opts = ttk.LabelFrame(tab_ut, text=" ③ 选项 ", padding=6)
        frm_opts.pack(fill="x", padx=8, pady=4)

        ttk.Button(frm_opts, text="全选", width=6, command=self._select_all).grid(row=0, column=0, padx=2)
        ttk.Button(frm_opts, text="清空", width=6, command=self._clear_all).grid(row=0, column=1, padx=2)
        ttk.Button(frm_opts, text="反选", width=6, command=self._invert_all).grid(row=0, column=2, padx=2)
        ttk.Checkbutton(frm_opts, text="烧录完成后复位设备 (rd)", variable=self.var_rd).grid(row=0, column=3, padx=(14, 2))
        ttk.Checkbutton(frm_opts, text="失败立即中止", variable=self.var_abort).grid(row=0, column=4, padx=6)
        ttk.Button(frm_opts, text="?", width=3, command=self._show_help).grid(row=0, column=5, padx=2)

        # ---------- ④ 执行 ----------
        frm_run = ttk.LabelFrame(tab_ut, text=" ④ 执行 ", padding=6)
        frm_run.pack(fill="x", padx=8, pady=4)

        self.btn_start = ttk.Button(frm_run, text="▶ 开始烧录 (F9)", command=self.start_flash)
        self.btn_start.grid(row=0, column=0, padx=2)
        self.btn_stop = ttk.Button(frm_run, text="■ 停止", command=self.stop, state="disabled")
        self.btn_stop.grid(row=0, column=1, padx=2)

        self.progress = ttk.Progressbar(frm_run, mode="determinate", length=200)
        self.progress.grid(row=0, column=2, padx=10, sticky="ew")

        self.lbl_status = ttk.Label(frm_run, text="就绪", width=28, anchor="w")
        self.lbl_status.grid(row=0, column=3, padx=4)
        frm_run.columnconfigure(2, weight=1)

        # ---------- 日志 ----------
        frm_log = ttk.LabelFrame(self.root, text=" 日志 ", padding=4)
        frm_log.pack(fill="both", expand=True, padx=8, pady=(4, 8))

        self.log = tk.Text(frm_log, height=10, state="disabled", wrap="none",
                           font=("Consolas", 9), bg="#1e1e1e", fg="#d4d4d4")
        ybar2 = ttk.Scrollbar(frm_log, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=ybar2.set)
        self.log.pack(side="left", fill="both", expand=True)
        ybar2.pack(side="right", fill="y")
        for name, color in LOG_TAGS.items():
            self.log.tag_configure(name, foreground=color)

        # ---------- 状态栏 ----------
        self.statusbar = ttk.Label(self.root, text="就绪", anchor="w", padding=(8, 2))
        self.statusbar.pack(fill="x", side="bottom")

    # ============================================================ 工具属性
    @property
    def tool_path(self):
        return self.entry_tool.get().strip()

    @property
    def tool_cwd(self):
        p = self.tool_path
        d = os.path.dirname(p) if p else SCRIPT_DIR
        return d if os.path.isdir(d) else SCRIPT_DIR

    # ============================================================ 日志
    def _log(self, text, tag=None):
        """主线程直接写日志"""
        self._append_log(text, tag)

    def _append_log(self, text, tag=None):
        at_bottom = self._is_at_bottom()
        self.log.configure(state="normal")
        self.log.insert("end", ts() + text + "\n", tag or ())
        # 限制行数
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 6000:
            self.log.delete("1.0", "%d.0" % (lines - 5000))
        self.log.configure(state="disabled")
        if at_bottom:
            self.log.see("end")

    def _is_at_bottom(self):
        try:
            first, last = self.log.yview()
            return last >= 0.995
        except tk.TclError:
            return True

    @staticmethod
    def _tag_line(line):
        low = line.lower()
        if any(w in low for w in ("fail", "error", "invalid", "cannot", "abort")):
            return "fail"
        if any(w in low for w in ("no found", "please", "warn", "missing", "not exist")):
            return "warn"
        if any(w in low for w in ("ok", "success", "complete")):
            return "ok"
        return None

    # ============================================================ 来源切换
    def _on_mode_change(self):
        mode = self.var_mode.get()
        cur = self.entry_src.get().strip()
        # 先把输入框当前内容存回对应模式的变量，再显示目标模式的路径
        if cur:
            if mode == "net":
                self.var_local.set(cur)
            else:
                self.var_net.set(cur)
        self.entry_src.delete(0, "end")
        if mode == "local":
            self.entry_src.insert(0, self.var_local.get() or SCRIPT_DIR)
        else:
            self.entry_src.insert(0, self.var_net.get() or DEFAULT_UNC)

    def _browse_dir(self):
        if self.var_mode.get() == "local":
            d = filedialog.askdirectory(initialdir=self.var_local.get() or SCRIPT_DIR, title="选择固件目录")
            if d:
                self.var_local.set(d.replace("/", "\\"))
                self.entry_src.delete(0, "end")
                self.entry_src.insert(0, self.var_local.get())
        else:
            # 网络模式：允许直接输入 UNC，浏览对话框在部分系统不支持 UNC
            messagebox.showinfo(
                "网络共享路径",
                "请直接在上方输入 UNC 路径，例如:\n\n%s\n\n"
                "若需要凭据，请替换示例服务器和用户名，按提示输入密码：\n"
                "  net use \\\\build-host\\rk3506 * /user:用户名" % EXAMPLE_UNC)

    def _use_default_net(self):
        self.var_mode.set("net")
        self.var_net.set(DEFAULT_UNC)
        self.entry_src.delete(0, "end")
        self.entry_src.insert(0, DEFAULT_UNC)

    def _browse_tool(self):
        f = filedialog.askopenfilename(
            title="选择 upgrade_tool 可执行文件",
            initialdir=SCRIPT_DIR,
            filetypes=[("upgrade_tool", "upgrade_tool*.exe"), ("所有文件", "*.*")])
        if f:
            self.entry_tool.delete(0, "end")
            self.entry_tool.insert(0, f)
            self.save_config()

    # ============================================================ 扫描固件
    def scan_source(self, prepare_scan=False):
        if self.busy:
            return
        mode = self.var_mode.get()
        src = self.entry_src.get().strip()
        if not src:
            messagebox.showwarning("提示", "请先输入固件目录路径")
            return
        if mode == "local":
            self.var_local.set(src)
        else:
            self.var_net.set(src)
        self.prepare_scan = prepare_scan
        self._set_busy(True, "正在扫描: %s" % src)
        threading.Thread(target=self._scan_worker, args=(src,), daemon=True).start()

    def _scan_worker(self, src):
        try:
            found = scan(src, self.paths)
        except OSError as e:
            self.q.put(("scan_error", str(e), src))
            return
        results = {}
        for key, _name, _args, fname in SPECS:
            path = str(found[key]) if key in found else None
            status = "未找到"
            default_path = os.path.join(src, fname)
            if path:
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = None
                if os.path.normcase(path) != os.path.normcase(default_path):
                    status = "自定义"
                else:
                    status = "已找到"
            results[key] = {"path": path, "size": size, "status": status}
        self.q.put(("scan_done", results, src))

    def _on_scan_done(self, results, src):
        self.fileinfo = results
        found = 0
        for key, *_ in SPECS:
            info = self.fileinfo.get(key, {})
            if info.get("path"):
                found += 1
                # 找到文件则默认勾选。
                # update/erase 需用户主动选择；loader 一般已预置，默认不勾选，避免误刷
                if key not in ("update", "erase", "loader"):
                    self.checked[key] = True
            else:
                # 未找到文件（且无自定义路径）则取消勾选
                self.checked[key] = False
        self._render_all()
        self._set_busy(False)
        self.statusbar.config(text="扫描完成: %s — 找到 %d/%d 个文件" % (src, found, len(SPECS)))
        self._log("扫描 %s : 找到 %d/%d 个文件" % (src, found, len(SPECS)), "info")
        self.save_config()
        if self._ut_start_intent:
            # 用户点击“开始烧录”时触发的自动扫描 → 扫描完成后自动继续
            self._ut_start_intent = False
            k = self._ut_start_single
            self._ut_start_single = None
            self.start_flash(single_key=k)
        elif self._fb_scan_intent:
            # fastboot 烧录等待的固件扫描完成 → 自动继续
            self._fb_scan_intent = False
            self.fb_start_flash()
        elif self.prepare_scan:
            # “一键准备”：扫描完成后继续自动检测设备 → fastboot 自动查分区
            self._set_busy(True, "扫描完成，正在检测设备…")
            self._detect_devices_async()

    def _on_scan_error(self, err, src):
        self._ut_start_intent = False
        self._ut_start_single = None
        self._fb_scan_intent = False
        self.statusbar.config(text="扫描失败")
        if self.prepare_scan:
            # “一键准备”中扫描失败：继续检测设备（用户可能只想查设备）
            self._log("固件扫描失败，继续检测设备…", "warn")
            self._set_busy(True, "扫描失败，正在检测设备…")
            self._detect_devices_async()
            return
        self.prepare_scan = False
        self._set_busy(False)
        messagebox.showerror(
            "无法访问固件目录",
            "扫描失败: %s\n\n路径: %s\n\n请检查:\n"
            "1. 网络和共享服务器是否连通\n"
            "2. 共享是否可访问；若需要凭据，请替换示例服务器和用户名，按提示输入密码：\n"
            "   net use \\\\build-host\\rk3506 * /user:用户名\n"
            "3. 本地路径是否正确、磁盘是否插入" % (err, src))

    # ============================================================ 列表渲染
    def _render_all(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for key, name, args, fname in SPECS:
            self.tree.insert("", "end", iid=key, values=())
            self._render_row(key)

    def _render_row(self, key):
        _key, name, args, fname = KEY2SPEC[key]
        info = self.fileinfo.get(key, {})
        path = info.get("path") or ""
        size = info.get("size")
        status = info.get("status") or "待扫描"
        if not path:
            path = fname + " (默认)"
        checked = self.checked.get(key, False)
        mark = "✓" if checked else "—"
        cmd_preview = " ".join(args).replace("{path}", "…")
        self.tree.set(key, "check", mark)
        self.tree.set(key, "name", name)
        self.tree.set(key, "cmd", cmd_preview)
        self.tree.set(key, "file", path)
        self.tree.set(key, "size", fmt_size(size))
        self.tree.set(key, "status", status)
        self.tree.item(key, tags=("on",) if checked else ("off",))

    def toggle_key(self, key, value=None):
        cur = self.checked.get(key, False)
        new = (not cur) if value is None else value
        self.checked[key] = new
        # update.img (uf) 与分区烧录互斥
        if new and key == "update":
            for k in PART_KEYS:
                self.checked[k] = False
        elif new and key in PART_KEYS and self.checked.get("update"):
            self.checked["update"] = False
        for k, *_ in SPECS:
            self._render_row(k)

    def _on_tree_click(self, event):
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        col = self.tree.identify_column(event.x)
        row = self.tree.identify_row(event.y)
        if row and col == "#1":
            self.toggle_key(row)

    def _on_tree_dblclick(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.toggle_key(row)

    def _on_tree_rclick(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        m = self.tree_menu
        m.delete(0, "end")
        m.add_command(label="更换镜像文件…", command=lambda: self._change_file(row))
        m.add_command(label="仅烧录此项", command=lambda: self.start_flash(single_key=row))
        m.add_command(label="恢复扫描默认路径", command=lambda: self._reset_path(row))
        info = self.fileinfo.get(row, {})
        if info.get("path"):
            m.add_command(label="打开所在目录", command=lambda: self._open_dir(info["path"]))
        m.tk_popup(event.x_root, event.y_root)

    def _change_file(self, key):
        fname = KEY2SPEC[key][3]
        f = filedialog.askopenfilename(
            title="选择 %s 的镜像文件" % KEY2SPEC[key][1],
            initialfile=fname,
            filetypes=[("镜像文件", "*.img *.bin *.txt"), ("所有文件", "*.*")])
        if f:
            self.paths[key] = f
            size = None
            try:
                size = os.path.getsize(f)
            except OSError:
                pass
            self.fileinfo[key] = {"path": f, "size": size, "status": "自定义"}
            self._render_row(key)
            self.save_config()

    def _reset_path(self, key):
        self.paths.pop(key, None)
        self.fileinfo.pop(key, None)
        self._render_row(key)
        self.save_config()

    def _open_dir(self, path):
        try:
            if os.path.isfile(path):
                subprocess.Popen(['explorer', '/select,', os.normpath(path)])
            else:
                os.startfile(path)
        except OSError:
            pass

    def _select_all(self):
        # 全选时排除 update/erase（需主动选择）与 loader（默认不刷）
        for key, *_ in SPECS:
            if self.fileinfo.get(key, {}).get("path") and key not in ("update", "erase", "loader"):
                self.checked[key] = True
        self._render_all()

    def _clear_all(self):
        for key in self.checked:
            self.checked[key] = False
        self._render_all()

    def _invert_all(self):
        # 反选时同样排除 update/erase/loader
        for key, *_ in SPECS:
            if self.fileinfo.get(key, {}).get("path") and key not in ("update", "erase", "loader"):
                self.checked[key] = not self.checked.get(key, False)
        self._render_all()

    # ------------------------------------------ fastboot 全选/清空/反选
    def _fb_select_all(self):
        for key in FB_KEY:
            if self.fb_tree.exists(key) and self._fb_image_for(key):
                self.fb_checked[key] = True
        self._render_fb_all()

    def _fb_clear_all(self):
        for key in FB_KEY:
            self.fb_checked[key] = False
        self._render_fb_all()

    def _fb_invert_all(self):
        for key in FB_KEY:
            if self.fb_tree.exists(key) and self._fb_image_for(key):
                self.fb_checked[key] = not self.fb_checked.get(key, False)
        self._render_fb_all()

    # ============================================================ fastboot 模式
    @property
    def fastboot_path(self):
        return self.entry_fb.get().strip()

    def _browse_fastboot(self):
        f = filedialog.askopenfilename(
            title="选择 fastboot.exe",
            initialdir=os.path.dirname(self.fastboot_path) or SCRIPT_DIR,
            filetypes=[("fastboot", "fastboot*.exe"), ("所有文件", "*.*")])
        if f:
            self.entry_fb.delete(0, "end")
            self.entry_fb.insert(0, f)
            self.save_config()

    def _run_capture(self, cmd, encoding="utf-8"):
        """运行命令并捕获全部输出，返回 (退出码, 输出文本)"""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding=encoding, errors="replace", creationflags=flags)
        return p.returncode, p.stdout or ""

    def _fb_list_devices(self, fb_path=None):
        """运行 fastboot devices，返回 (序列号列表, 原始输出)"""
        fb_path = fb_path or self.fastboot_path
        code, out = self._run_capture([fb_path, "devices"], "utf-8")
        serials = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1] == "fastboot" and "error" not in line.lower():
                serials.append(parts[0])
        return serials, out

    def fb_detect(self):
        if self.busy:
            return
        fb = self.fastboot_path
        if not fb or not os.path.isfile(fb):
            messagebox.showerror("错误", "未找到 fastboot.exe:\n%s\n请点击“浏览…”指定" % fb)
            return
        self._set_busy(True, "正在检测 fastboot 设备…")
        threading.Thread(target=self._fb_detect_worker, args=(fb,), daemon=True).start()

    def _fb_detect_worker(self, fb_path):
        try:
            serials, out = self._fb_list_devices(fb_path)
            for line in out.splitlines():
                if line.strip():
                    self.q.put(("log", line.rstrip(), self._tag_line(line)))
            self.q.put(("fb_devices", serials))
        except Exception as e:  # noqa: BLE001
            self.q.put(("fb_devices_error", str(e)))

    def _on_fb_devices(self, serials):
        self.fb_serials = serials
        self.fb_serial_combo["values"] = serials
        if serials:
            self.var_fb_serial.set(serials[0])
            self.lbl_fb_dev.config(text="已连接 %d 台: %s" % (len(serials), ", ".join(serials)),
                                   foreground="#1a7f37")
            self._log("fastboot 设备: %s" % ", ".join(serials), "ok")
        else:
            self.var_fb_serial.set("")
            self.lbl_fb_dev.config(text="未检测到 fastboot 设备", foreground="#c62828")
            self._log("未检测到 fastboot 设备（请确认设备已进入 fastboot 模式并安装驱动）", "warn")
            if self._fb_start_intent:
                # 用户点击“开始烧录”时触发的自动检测，但没有找到设备
                self._fb_start_intent = False
                self._fb_start_single = None
                self._set_busy(False)
                messagebox.showwarning("提示", "未检测到 fastboot 设备，无法开始烧录")
                return

        # 自动链接：仅一台设备且其分区尚未查询过 → 自动查询设备分区
        if len(serials) == 1:
            serial = serials[0]
            if not self.fb_parts_serial or self.fb_parts_serial != serial:
                self._log("自动查询设备分区 (getvar all) …", "info")
                fb = self.fastboot_path
                self._set_busy(True, "正在自动查询设备分区…")
                threading.Thread(target=self._fb_getvar_worker,
                                 args=(serial, True, fb), daemon=True).start()
                return
            self._log("该设备分区已查询过；如需刷新，请点击“查询设备分区”", "info")
            if self.prepare_scan:
                self._finish_prepare("fastboot 设备就绪（分区已查询，勾选项已就绪）")
                return
        elif len(serials) > 1:
            self._log("检测到多台设备，请在“设备序列号”中选择目标设备后点击“查询设备分区”", "info")
            if self.prepare_scan:
                self._finish_prepare("检测到多台 fastboot 设备，请先选择序列号")
                return
            if self._fb_start_intent:
                self._fb_start_intent = False
                self._fb_start_single = None
                self._set_busy(False)
                messagebox.showinfo(
                    "多台设备",
                    "检测到多台 fastboot 设备。\n请先在“设备序列号”下拉框中选择目标设备，\n然后再次点击“开始烧录”。")
                return

        self._set_busy(False)
        self._resume_pending_start()

    def _resume_pending_start(self):
        """设备检测/分区查询等前置步骤完成后，继续用户此前点击的“开始烧录”"""
        if self._fb_start_intent:
            self._fb_start_intent = False
            single = self._fb_start_single
            self._fb_start_single = None
            self.fb_start_flash(single)

    def _selected_serial(self):
        s = self.var_fb_serial.get().strip()
        if s:
            return s
        if len(self.fb_serials) == 1:
            return self.fb_serials[0]
        return ""

    # -------------------------------------------------- 分区查询
    def fb_getvar(self):
        if self.busy:
            return
        fb = self.fastboot_path
        if not fb or not os.path.isfile(fb):
            messagebox.showerror("错误", "未找到 fastboot.exe:\n%s" % fb)
            return
        if not self.fb_serials:
            messagebox.showwarning("提示", "未检测到 fastboot 设备，请先点击“检测设备”")
            return
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("提示", "检测到多台设备，请先选择序列号")
            return
        self._set_busy(True, "正在查询设备分区 (getvar all)…")
        threading.Thread(target=self._fb_getvar_worker, args=(serial, False, fb), daemon=True).start()

    def _fb_getvar_worker(self, serial, auto=False, fb_path=None):
        fb_path = fb_path or self.fastboot_path
        try:
            self.q.put(("log", "查询分区: fastboot -s %s getvar all" % serial, "info"))
            cmd = [fb_path, "-s", serial, "getvar", "all"]
            code, out = self._run_capture(cmd, "utf-8")
            for line in out.splitlines():
                if line.strip():
                    self.q.put(("log", line.rstrip(), self._tag_line(line)))
            parts = self._parse_getvar(out)
            self.q.put(("fb_partitions", parts, serial, auto))
        except Exception as e:  # noqa: BLE001
            self.q.put(("fb_getvar_error", str(e)))

    _parse_getvar = staticmethod(parse_getvar)

    def _on_fb_partitions(self, parts, serial="", auto=False):
        if not parts:
            self._set_busy(False)
            self._log("getvar all 未解析到任何分区信息", "warn")
            if self.prepare_scan:
                self._finish_prepare("分区查询失败，请手动点击“查询设备分区”重试")
                return
            if auto:
                self._resume_pending_start()
            else:
                messagebox.showwarning(
                    "查询失败",
                    "未能从设备解析出分区信息 (getvar all)。\n请确认设备处于 fastboot 模式后重试。")
            return
        if serial:
            self.fb_parts_serial = serial  # 记录已成功查询过分区
        self.fb_parts = parts
        order = [p[0] for p in FB_PART_SPECS if p[0] in parts]
        rest = sorted((k for k in parts if k not in FB_KEY), key=lambda k: -(parts.get(k) or 0))
        self.fb_order = order + rest
        # 默认勾选设备上存在的支持分区（uboot/boot/oem/userdata/rootfs）
        for p in FB_PART_SPECS:
            if p[0] in parts:
                self.fb_checked[p[0]] = True
        # 设备上不存在的支持分区不默认勾选
        for p in FB_PART_SPECS:
            if p[0] not in parts:
                self.fb_checked[p[0]] = False
        # 清除不支持分区的勾选
        for k in [k for k in self.fb_checked if k not in FB_KEY]:
            self.fb_checked.pop(k, None)
        n_default = sum(1 for p in FB_PART_SPECS if self.fb_checked.get(p[0]))
        self._render_fb_all()
        self._set_busy(False)
        self.lbl_fb_status.config(text="查询完成")
        self.statusbar.config(text="查询到 %d 个分区，默认勾选 %d 个可烧录分区" % (len(parts), n_default))
        self._log("设备共 %d 个分区；已默认勾选 %d 个可烧录分区 (%s)"
                  % (len(parts), n_default, ", ".join(p[0] for p in FB_PART_SPECS if self.fb_checked.get(p[0]))), "ok")
        missing = [p[0] for p in FB_PART_SPECS if p[0] in parts and not self._fb_image_for(p[0])]
        if missing:
            self._log("提示: 以下分区在固件源中未找到镜像: %s（可先在“固件来源”扫描，或右键行更换镜像）"
                      % ", ".join(missing), "warn")
        if self.prepare_scan:
            self._finish_prepare("fastboot 设备就绪（分区已查询，勾选 %d 个分区）" % n_default)
            return
        self._resume_pending_start()

    # -------------------------------------------------- 分区表渲染/交互
    def _fb_image_for(self, part):
        """返回分区对应的镜像文件路径(或 None)：自定义覆盖优先，其次固件源扫描结果"""
        ov = self.fb_paths.get(part)
        if ov and os.path.isfile(ov):
            return ov
        info = self.fileinfo.get(part) or {}
        p = info.get("path")
        if p and os.path.isfile(p):
            return p
        return None

    def _render_fb_all(self):
        for iid in self.fb_tree.get_children():
            self.fb_tree.delete(iid)
        order = self.fb_order or [p[0] for p in FB_PART_SPECS]
        for part in order:
            if part not in self.fb_tree.get_children():
                self.fb_tree.insert("", "end", iid=part, values=())
            self._render_fb_row(part)

    def _render_fb_row(self, part):
        if part not in self.fb_tree.get_children():
            return
        supported = part in FB_KEY
        img = self._fb_image_for(part)
        if not supported:
            status = "不支持烧录"
        elif img:
            status = "镜像已就绪"
        elif self.fb_parts:
            status = "缺少镜像"
        else:
            status = "待查询/扫描"
        checked = self.fb_checked.get(part, False) and supported
        mark = "✓" if checked else "—"
        self.fb_tree.set(part, "check", mark)
        self.fb_tree.set(part, "part", part)
        self.fb_tree.set(part, "size", fmt_size(self.fb_parts.get(part)) if self.fb_parts else "-")
        self.fb_tree.set(part, "file", img or ("%s.img (默认)" % part if supported else "-"))
        self.fb_tree.set(part, "status", status)
        self.fb_tree.item(part, tags=("on",) if checked else ("off",))

    def _toggle_fb(self, part, value=None):
        if part not in FB_KEY:
            self._log("分区 “%s” 不在 fastboot 可烧录范围 (uboot/boot/oem/userdata/rootfs)，已忽略" % part, "warn")
            return
        cur = self.fb_checked.get(part, False)
        self.fb_checked[part] = (not cur) if value is None else value
        self._render_fb_row(part)

    def _on_fb_tree_click(self, event):
        if self.fb_tree.identify("region", event.x, event.y) != "cell":
            return
        col = self.fb_tree.identify_column(event.x)
        row = self.fb_tree.identify_row(event.y)
        if row and col == "#1":
            self._toggle_fb(row)

    def _on_fb_tree_dblclick(self, event):
        row = self.fb_tree.identify_row(event.y)
        if row:
            self._toggle_fb(row)

    def _on_fb_tree_rclick(self, event):
        row = self.fb_tree.identify_row(event.y)
        if not row:
            return
        self.fb_tree.selection_set(row)
        m = self.fb_tree_menu
        m.delete(0, "end")
        m.add_command(label="更换镜像文件…", command=lambda: self._fb_change_file(row))
        m.add_command(label="仅烧录此分区", command=lambda: self.fb_start_flash(single_part=row))
        img = self._fb_image_for(row)
        if img:
            m.add_command(label="打开所在目录", command=lambda: self._open_dir(img))
        m.tk_popup(event.x_root, event.y_root)

    def _fb_change_file(self, part):
        f = filedialog.askopenfilename(
            title="选择 %s 分区的镜像文件" % part,
            initialfile="%s.img" % part,
            filetypes=[("镜像文件", "*.img"), ("所有文件", "*.*")])
        if f:
            self.fb_paths[part] = f
            self._render_fb_row(part)
            self.save_config()

    # -------------------------------------------------- 烧录执行
    def _build_fb_steps(self, serial, single_part=None):
        fb = self.fastboot_path
        if not fb or not os.path.isfile(fb):
            messagebox.showerror("错误", "未找到 fastboot.exe:\n%s\n请点击“浏览…”指定" % fb)
            return None
        if single_part:
            parts = [single_part]
        else:
            order = self.fb_order or [p[0] for p in FB_PART_SPECS]
            parts = [p for p in order if self.fb_checked.get(p)]
        if not parts:
            messagebox.showwarning("提示", "请先勾选需要烧录的分区\n（fastboot 支持: uboot / boot / oem / userdata / rootfs）")
            return None
        missing = []
        steps = []
        for part in parts:
            img = self._fb_image_for(part)
            if not img:
                missing.append(part)
                continue
            cmd = commands("fastboot", fb, serial, {part: img}, False)[0][1]
            steps.append((cmd, "flash %s ← %s" % (part, os.path.basename(img))))
        if missing:
            messagebox.showerror(
                "缺少镜像",
                "以下分区找不到镜像文件:\n  - " + "\n  - ".join(missing) +
                "\n\n请先在“固件来源”扫描固件目录，或右键分区行更换镜像文件。")
            return None
        if self.var_fb_reboot.get():
            steps.append(([fb, "-s", serial, "reboot"], "重启设备 (fastboot reboot)"))
        return steps

    def fb_start_flash(self, single_part=None):
        if self.busy:
            return
        if not self.fb_serials:
            # 自动链接：尚未检测设备 → 先自动检测；找到设备后自动继续烧录流程
            self._fb_start_intent = True
            self._fb_start_single = single_part
            self._log("尚未检测到设备，自动检测设备…", "info")
            fb = self.fastboot_path
            self._set_busy(True, "正在检测设备…")
            threading.Thread(target=self._fb_detect_worker, args=(fb,), daemon=True).start()
            return
        if not self.fileinfo and not self.fb_paths:
            # 自动链接：尚未扫描固件来源 → 先自动扫描，扫描完成后自动继续
            src = self.entry_src.get().strip()
            if not src:
                messagebox.showwarning("提示", "请先在顶部“固件来源”填写路径")
                return
            self._fb_scan_intent = True
            self._log("尚未扫描固件来源，先自动扫描…", "info")
            self.scan_source()
            return
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("提示", "检测到多台 fastboot 设备，请先在序列号下拉框中选择")
            return
        steps = self._build_fb_steps(serial, single_part)
        if not steps:
            return
        desc = "\n".join("  %d. %s" % (i + 1, s[1]) for i, s in enumerate(steps))
        if not messagebox.askokcancel("确认烧录 (fastboot)", "将对设备 %s 执行 %d 个操作:\n\n%s\n\n确认开始？" % (serial, len(steps), desc)):
            return
        self.fb_steps = steps
        self.stop_flag.clear()
        self.fb_progress.configure(maximum=len(steps), value=0)
        abort = self.var_abort.get()
        self._set_busy(True, "fastboot 烧录中…")
        threading.Thread(target=self._fb_flash_worker, args=(abort,), daemon=True).start()

    def _fb_flash_worker(self, abort):
        try:
            total = len(self.fb_steps)
            ok = fail = 0
            stopped = False
            for i, (cmd, desc) in enumerate(self.fb_steps):
                if self.stop_flag.is_set():
                    stopped = True
                    break
                self.q.put(("fprogress", i + 1, total))
                self.q.put(("fstatus", "烧录中 %d/%d" % (i + 1, total)))
                self.q.put(("log", "▶ [fastboot %d/%d] %s" % (i + 1, total, desc), "step"))
                self.q.put(("log", "    命令: %s" % " ".join(cmd), "info"))
                code, out = self._run_stream(cmd, "utf-8")
                up = out.upper()
                if code == 0 and "FAILED" not in up:
                    ok += 1
                    self.q.put(("log", "✔ fastboot 第 %d 步完成" % (i + 1), "ok"))
                else:
                    fail += 1
                    self.q.put(("log", "✖ fastboot 第 %d 步失败 (退出码 %s)" % (i + 1, code), "fail"))
                    if abort:
                        stopped = True
                        self.q.put(("log", "已勾选“失败立即中止”，停止后续步骤", "warn"))
                        break
            self.q.put(("fb_flash_done", {"ok": ok, "fail": fail,
                                          "stopped": stopped or self.stop_flag.is_set(),
                                          "total": total}))
        except Exception as e:  # noqa: BLE001
            self.q.put(("fb_flash_done", {"ok": 0, "fail": 1, "stopped": True,
                                          "total": len(self.fb_steps), "error": str(e)}))

    def _on_fb_flash_done(self, info):
        self._set_busy(False)
        self.fb_progress.configure(value=self.fb_progress["maximum"])
        if info.get("error"):
            self._log("fastboot 烧录异常: %s" % info["error"], "fail")
            messagebox.showerror("烧录异常", info["error"])
            self.lbl_fb_status.config(text="异常中止")
            return
        ok, fail, stopped, total = info["ok"], info["fail"], info["stopped"], info["total"]
        if stopped:
            self._log("fastboot 烧录已中止：成功 %d / 失败 %d / 共 %d" % (ok, fail, total), "warn")
            self.lbl_fb_status.config(text="已中止")
            messagebox.showwarning("烧录中止", "烧录被中止或未全部完成。\n成功 %d 步，失败 %d 步。" % (ok, fail))
        elif fail == 0:
            self._log("fastboot 全部烧录完成！共 %d 步全部成功。" % total, "ok")
            self.lbl_fb_status.config(text="烧录完成")
            messagebox.showinfo("烧录完成", "全部 %d 个步骤执行成功！" % total)
        else:
            self._log("fastboot 烧录结束：成功 %d / 失败 %d" % (ok, fail), "warn")
            self.lbl_fb_status.config(text="部分失败")
            messagebox.showwarning("烧录结束", "成功 %d 步，失败 %d 步，请查看日志。" % (ok, fail))

    # ============================================================ 设备模式自动识别
    def prepare_all(self):
        """一键准备：扫描固件来源 → 识别设备 → fastboot 自动查询设备分区"""
        if self.busy:
            return
        if not self.fileinfo:
            src = self.entry_src.get().strip()
            if src:
                self._log("一键准备: 第 1/2 步 — 扫描固件来源…", "step")
                self.scan_source(prepare_scan=True)
                return
            self._log("一键准备: 未填写固件来源，跳过扫描，直接检测设备…", "info")
        else:
            self._log("一键准备: 固件已扫描过，直接检测设备…", "info")
        self.prepare_scan = True
        self._set_busy(True, "正在识别设备…")
        self._detect_devices_async()

    def _detect_devices_async(self):
        """后台检测 fastboot / rockusb 设备（供“一键准备”与手动检测使用）"""
        # 在主线程快照 tkinter 值，避免 worker 线程访问 tkinter
        fb_path = self.fastboot_path
        tool = self.tool_path
        threading.Thread(target=self._identify_worker, args=(fb_path, tool), daemon=True).start()

    def _identify_worker(self, fb_path, tool):
        try:
            fb_serials = []
            if fb_path and os.path.isfile(fb_path):
                fb_serials, _out = self._fb_list_devices(fb_path)
            ut_found = False
            if tool and os.path.isfile(tool):
                _code, ut_out = self._run_capture([tool, "ld"], "gbk")
                low = ut_out.lower()
                m = re.search(r"connected\s*\((\d+)\)", ut_out)
                if m:
                    # 形如 "List of rockusb connected(0)"：按数量判断
                    ut_found = int(m.group(1)) > 0
                else:
                    ut_found = ("no found" not in low) and ("please plug" not in low)
            self.q.put(("identify_done", {"fb": fb_serials, "ut": ut_found}))
        except Exception as e:  # noqa: BLE001
            self.q.put(("identify_done", {"error": str(e)}))

    def identify_device_mode(self):
        """仅识别设备（不扫描固件）"""
        if self.busy:
            return
        self._set_busy(True, "正在识别设备…")
        self._detect_devices_async()

    def _on_identify(self, res):
        if res.get("error"):
            self._set_busy(False)
            self.prepare_scan = False
            self._log("识别设备失败: %s" % res["error"], "fail")
            return
        fb_serials = res.get("fb", [])
        ut_found = res.get("ut", False)
        txt = "fastboot: %s台 | rockusb/loader/maskrom: %s" % (
            len(fb_serials), "有设备" if ut_found else "无")
        self.lbl_detect.config(text=txt,
                               foreground="#1a7f37" if (fb_serials or ut_found) else "#666666")
        if fb_serials:
            self._log("识别结果: 检测到 fastboot 设备 → 切换到 fastboot 标签页", "ok")
            self.nb.select(1)
            self._on_fb_devices(fb_serials)
        elif ut_found:
            self._log("识别结果: 检测到 Rockchip 设备 (Rockusb/Loader/Maskrom) → 切换到 upgrade_tool 标签页", "ok")
            self.nb.select(0)
            if self.prepare_scan:
                # “一键准备”链路：扫描已完成，直接收尾
                self._finish_prepare("Rockchip 设备就绪（固件已扫描，勾选项已就绪）")
            else:
                self._set_busy(False)
                if not self.fileinfo:
                    # 自动链接：尚未扫描固件来源 → 自动扫描
                    self.scan_source()
        else:
            self._log("未检测到 fastboot 或 Rockchip 设备，请连接设备后重试", "warn")
            if self.prepare_scan:
                self._finish_prepare("未检测到设备，请检查 USB 连接与驱动后重试")
            else:
                self._set_busy(False)
                messagebox.showinfo("未检测到设备",
                                    "未检测到 fastboot 或 Rockchip (Rockusb/Loader/Maskrom) 设备。\n\n"
                                    "请确认:\n1. 设备已通过 USB 连接\n2. 驱动已安装\n"
                                    "3. 设备处于对应模式（fastboot 或 loader/maskrom）")

    def _finish_prepare(self, msg):
        """一键准备收尾"""
        self.prepare_scan = False
        self._set_busy(False)
        self.statusbar.config(text="准备完成: %s" % msg)
        self._log("⚡ 一键准备完成: %s" % msg, "ok")

    # ============================================================ 烧录流程
    def _resolve_path(self, key):
        p = self.fileinfo.get(key, {}).get("path") or self.paths.get(key)
        if p and os.path.isfile(p):
            return p
        return None

    def build_steps(self, single_key=None):
        tool = self.tool_path
        if not tool or not os.path.isfile(tool):
            messagebox.showerror("错误", "未找到升级工具:\n%s\n请点击“浏览…”指定 upgrade_tool.exe" % tool)
            return None
        if single_key:
            keys = [single_key]
        elif self.checked.get("update"):
            keys = ["update"]
        else:
            keys = [s[0] for s in SPECS if self.checked.get(s[0])]
        if not keys:
            messagebox.showwarning("提示", "请先勾选需要烧录的项目")
            return None

        missing = []
        steps = []
        for key in keys:
            path = self._resolve_path(key)
            if not path:
                missing.append(KEY2SPEC[key][1])
                continue
            _k, name, args, _f = KEY2SPEC[key]
            cmd = commands("rockusb", tool, "", {key: path}, False)[0][1]
            steps.append((key, cmd, "%s → %s" % (name, os.path.basename(path))))
        if missing:
            messagebox.showerror("缺少文件", "以下勾选项目找不到镜像文件:\n  - " + "\n  - ".join(missing))
            return None
        if self.var_rd.get() and "update" not in keys:
            steps.append(("rd", [tool, "rd"], "复位设备 (rd)"))
        return steps

    def start_flash(self, single_key=None):
        if self.busy:
            return
        if not self.fileinfo:
            # 自动链接：尚未扫描固件来源 → 先自动扫描，扫描完成后自动继续
            src = self.entry_src.get().strip()
            if not src:
                messagebox.showwarning("提示", "请先在顶部“固件来源”填写路径")
                return
            self._ut_start_intent = True
            self._ut_start_single = single_key
            self._log("尚未扫描固件来源，先自动扫描…", "info")
            self.scan_source()
            return
        steps = self.build_steps(single_key)
        if not steps:
            return
        desc = "\n".join("  %d. %s" % (i + 1, s[2]) for i, s in enumerate(steps))
        if not messagebox.askokcancel("确认烧录", "将按以下顺序执行 %d 个操作:\n\n%s\n\n确认开始？" % (len(steps), desc)):
            return
        self.steps = steps
        self.stop_flag.clear()
        self.progress.configure(maximum=len(steps), value=0)
        # 在主线程快照 tkinter 值，避免 worker 线程访问 tkinter
        tool = self.tool_path
        abort = self.var_abort.get()
        self._set_busy(True, "烧录中…")
        threading.Thread(target=self._flash_worker, args=(tool, abort), daemon=True).start()

    def _flash_worker(self, tool, abort):
        try:
            total = len(self.steps)
            ok = fail = 0
            stopped = False
            # 烧录前自动检测一次设备（仅提示，不中止）
            self.q.put(("log", "自动检测设备 (upgrade_tool ld) …", "info"))
            self._run_cmd([tool, "ld"])
            for i, (_key, cmd, desc) in enumerate(self.steps):
                if self.stop_flag.is_set():
                    stopped = True
                    break
                self.q.put(("progress", i + 1, total))
                self.q.put(("status", "烧录中 %d/%d" % (i + 1, total)))
                self.q.put(("log", "▶ [%d/%d] %s" % (i + 1, total, desc), "step"))
                self.q.put(("log", "    命令: %s" % " ".join(cmd), "info"))
                code = self._run_cmd(cmd)
                if code == 0:
                    ok += 1
                    self.q.put(("log", "✔ 第 %d 步完成" % (i + 1), "ok"))
                else:
                    fail += 1
                    self.q.put(("log", "✖ 第 %d 步失败 (退出码 %s)" % (i + 1, code), "fail"))
                    if abort:
                        stopped = True
                        self.q.put(("log", "已勾选“失败立即中止”，停止后续步骤", "warn"))
                        break
            self.q.put(("flash_done", {"ok": ok, "fail": fail,
                                       "stopped": stopped or self.stop_flag.is_set(),
                                       "total": total}))
        except Exception as e:  # noqa: BLE001
            self.q.put(("flash_done", {"ok": 0, "fail": 1, "stopped": True,
                                       "total": len(self.steps), "error": str(e)}))

    def check_device(self):
        if self.busy:
            return
        tool = self.tool_path
        if not tool or not os.path.isfile(tool):
            messagebox.showerror("错误", "未找到升级工具:\n%s" % tool)
            return
        self._set_busy(True, "检测设备中…")
        threading.Thread(target=self._devchk_worker, args=(tool,), daemon=True).start()

    def _devchk_worker(self, tool):
        try:
            self.q.put(("log", "检测设备 (upgrade_tool ld) …", "info"))
            code = self._run_cmd([tool, "ld"])
            self.q.put(("devchk_done", code))
        except Exception as e:  # noqa: BLE001
            self.q.put(("devchk_done", -1, str(e)))

    def _run_cmd(self, cmd):
        """运行 upgrade_tool 命令并把输出逐行送入队列；返回退出码"""
        return self._run_stream(cmd, "gbk")[0]

    def _run_stream(self, cmd, encoding="gbk"):
        """流式运行命令，输出逐行进日志队列；返回 (退出码, 完整输出文本)"""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            cmd, cwd=SCRIPT_DIR,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding=encoding, errors="replace", bufsize=1,
            creationflags=flags)
        chunks = []
        for line in self.proc.stdout:
            if self.stop_flag.is_set():
                try:
                    self.proc.terminate()
                except OSError:
                    pass
                break
            text = line.rstrip("\r\n")
            if text:
                chunks.append(text)
                self.q.put(("log", text, self._tag_line(text)))
        code = self.proc.wait()
        self.proc = None
        return code, "\n".join(chunks)

    def stop(self):
        self.stop_flag.set()
        if self.proc is not None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self._log("收到停止请求，正在中断…", "warn")

    # ============================================================ 队列轮询
    def _poll(self):
        try:
            while True:
                evt = self.q.get_nowait()
                kind = evt[0]
                if kind == "log":
                    self._append_log(evt[1], evt[2])
                elif kind == "progress":
                    self.progress.configure(value=evt[1])
                elif kind == "status":
                    self.lbl_status.config(text=evt[1])
                elif kind == "scan_done":
                    self._on_scan_done(evt[1], evt[2])
                elif kind == "scan_error":
                    self._on_scan_error(evt[1], evt[2])
                elif kind == "flash_done":
                    self._on_flash_done(evt[1])
                elif kind == "devchk_done":
                    self._set_busy(False)
                    self.lbl_status.config(text="就绪")
                    code = evt[1]
                    self._log("设备检测完成 (退出码 %s)" % code, "ok" if code == 0 else "warn")
                elif kind == "fprogress":
                    self.fb_progress.configure(value=evt[1])
                elif kind == "fstatus":
                    self.lbl_fb_status.config(text=evt[1])
                elif kind == "fb_devices":
                    self._on_fb_devices(evt[1])
                elif kind == "fb_devices_error":
                    self._set_busy(False)
                    self._log("fastboot 设备检测异常: %s" % evt[1], "fail")
                elif kind == "fb_partitions":
                    self._on_fb_partitions(evt[1], evt[2], evt[3])
                elif kind == "fb_getvar_error":
                    self._set_busy(False)
                    self._log("getvar 查询异常: %s" % evt[1], "fail")
                elif kind == "fb_flash_done":
                    self._on_fb_flash_done(evt[1])
                elif kind == "identify_done":
                    self._on_identify(evt[1])
        except queue.Empty:
            pass
        self.root.after(80, self._poll)

    def _on_flash_done(self, info):
        self._set_busy(False)
        self.progress.configure(value=self.progress["maximum"])
        if info.get("error"):
            self._log("发生异常: %s" % info["error"], "fail")
            messagebox.showerror("烧录异常", info["error"])
            self.lbl_status.config(text="异常中止")
            return
        ok, fail, stopped, total = info["ok"], info["fail"], info["stopped"], info["total"]
        if stopped:
            self._log("烧录已中止：成功 %d 步 / 失败 %d 步 / 共 %d 步" % (ok, fail, total), "warn")
            self.lbl_status.config(text="已中止")
            messagebox.showwarning("烧录中止", "烧录被中止或未全部完成。\n成功 %d 步，失败 %d 步。" % (ok, fail))
        elif fail == 0:
            self._log("全部烧录完成！共 %d 步全部成功。" % total, "ok")
            self.lbl_status.config(text="烧录完成")
            messagebox.showinfo("烧录完成", "全部 %d 个步骤执行成功！" % total)
        else:
            self._log("烧录结束：成功 %d / 失败 %d" % (ok, fail), "warn")
            self.lbl_status.config(text="部分失败")
            messagebox.showwarning("烧录结束", "成功 %d 步，失败 %d 步，请查看日志。" % (ok, fail))
        self.save_config()

    def _set_busy(self, busy, status_text=""):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.btn_start, self.btn_scan, self.btn_ld, self.btn_identify,
                  self.btn_fb_detect, self.btn_fb_getvar, self.btn_fb_start):
            b.config(state=state)
        for b in (self.btn_stop, self.btn_fb_stop):
            b.config(state="normal" if busy else "disabled")
        if status_text:
            self.lbl_status.config(text=status_text)
            self.statusbar.config(text=status_text)
        if not busy:
            self.lbl_status.config(text="就绪")

    # ============================================================ 帮助/配置
    def _show_help(self):
        messagebox.showinfo(
            "使用说明",
            "本工具支持两种烧录模式：\n"
            "──────────────────────────\n"
            "⚡ 一键准备 (F6)：一次点击自动完成\n"
            "   扫描固件来源 → 识别设备 → fastboot 自动查询分区 → 勾选就绪\n"
            "   完成后直接在当前标签页点“开始烧录”即可。\n"
            "──────────────────────────\n"
            "【upgrade_tool 模式】设备处于 Rockusb / Loader / Maskrom\n"
            "1. 在顶部“固件来源”选择本地/网络路径，点击“扫描固件”。\n"
            "2. 勾选需要烧录的项目（单击或双击行切换），顺序与 update.sh 脚本一致：\n"
            "   loader → parameter → uboot → trust → boot → recovery →\n"
            "   misc → oem → userdata → rootfs → (rd 复位)\n"
            "3. “整包升级 (update.img)”使用 uf 命令，与分区项互斥；“擦除闪存 (ef)”需谨慎。\n"
            "──────────────────────────\n"
            "【fastboot 模式】设备已进入 fastboot (bootloader)\n"
            "1. 点击“检测设备”列出 fastboot 设备（多设备时选择序列号）。\n"
            "2. 点击“查询设备分区 (getvar all)”读取设备实际分区表。\n"
            "3. fastboot 仅支持烧录 uboot / boot / oem / userdata / rootfs，\n"
            "   这 5 个分区默认勾选；镜像文件自动从“固件来源”扫描结果匹配，\n"
            "   也可右键分区行更换镜像。\n"
            "4. 点击“开始烧录”，可选完成后自动 reboot。\n"
            "──────────────────────────\n"
            "通用：\n"
            "- 网络共享若需凭据，替换示例地址和用户名后执行：\n"
            "  net use \\\\build-host\\rk3506 * /user:用户名\n"
            "- 快捷键: F5 扫描固件, F9 开始烧录 (upgrade_tool 页)")

    def _load_config(self):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self.var_mode.set(cfg.get("source_mode", "net"))
            self.var_local.set(cfg.get("local_dir", ""))
            self.var_net.set(cfg.get("unc_path", DEFAULT_UNC))
            self.var_rd.set(bool(cfg.get("rd", True)))
            self.var_abort.set(bool(cfg.get("abort_on_fail", True)))
            self.var_fb_reboot.set(bool(cfg.get("fb_reboot", True)))
            tool = cfg.get("tool_path", "")
            if tool and os.path.isfile(tool):
                self.entry_tool.delete(0, "end")
                self.entry_tool.insert(0, tool)
            fb = cfg.get("fb_path", "")
            if fb and os.path.isfile(fb):
                self.entry_fb.delete(0, "end")
                self.entry_fb.insert(0, fb)
            self.paths.update(cfg.get("paths", {}) or {})
            self.fb_paths.update(cfg.get("fb_paths", {}) or {})
            for k, v in (cfg.get("checked", {}) or {}).items():
                if k in self.checked:
                    self.checked[k] = bool(v)
            mode = self.var_mode.get()
            self.entry_src.delete(0, "end")
            self.entry_src.insert(0, (self.var_local.get() if mode == "local" else self.var_net.get()) or DEFAULT_UNC)
        except (OSError, ValueError):
            pass  # Keep the detected tool paths on first launch.

    def save_config(self):
        cfg = {
            "source_mode": self.var_mode.get(),
            "local_dir": self.var_local.get(),
            "unc_path": self.var_net.get(),
            "tool_path": self.tool_path,
            "fb_path": self.fastboot_path,
            "fb_reboot": bool(self.var_fb_reboot.get()),
            "rd": bool(self.var_rd.get()),
            "abort_on_fail": bool(self.var_abort.get()),
            "checked": self.checked,
            "paths": self.paths,
            "fb_paths": self.fb_paths,
        }
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _on_close(self):
        if self.busy:
            if not messagebox.askokcancel("确认退出", "烧录正在进行中，确定要停止并退出吗？"):
                return
            self.stop_flag.set()
            if self.proc is not None:
                try:
                    self.proc.terminate()
                except OSError:
                    pass
            self.root.after(300, self.root.destroy)
            return
        self.save_config()
        self.root.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高分屏适配
    except Exception:  # noqa: BLE001
        pass
    root = tk.Tk()
    app = FlashApp(root)
    try:
        import sys
        if any(a.lower() in ("--fastboot", "--fb", "fastboot") for a in sys.argv[1:]):
            app.nb.select(1)  # 直接打开 fastboot 标签页
    except Exception:  # noqa: BLE001
        pass
    root.mainloop()


if __name__ == "__main__":
    try:
        with instance_lock():
            main()
    except Fault as exc:
        messagebox.showerror("RK 设备已占用", str(exc))
