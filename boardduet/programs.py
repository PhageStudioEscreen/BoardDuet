"""Board-side authority. Persistent decisions never contain live program credentials."""
import re
import secrets
import sys
import time

from boardduet.core import DEFAULT_PARTITIONS, ESCREEN_191, Fault, ordered, require
from boardduet import access, adb_files, deployment, pgs, screen, transfers
from boardduet.program_memory import ApprovalStore, local_issuer, valid_account

MAX_GRANTS = 16
BINDING = ("board", "port", "hwid", "adb", "fastboot", "rockusb", "platform_tools", "rockchip_tools")
OBSERVE = ("doctor", "devices.list", "serial.tail", "notify")
UPLOADS = ("artifact.begin", "artifact.chunk", "artifact.finish", "artifact.abort")
JOBS = ("job.find", "job.get", "events")
PROPOSALS = (*UPLOADS, "flash.plan", "flash.request", "flash.withdraw", *JOBS)
FIELDS = {
    "preview.set": ("mode", "app", "project"),
    "doctor": (), "devices.list": (), "serial.tail": ("after", "raw", "lines"),
    "notify": ("title", "text", "image"),
    "build.progress": ("app", "job", "state"),
    "artifact.begin": ("size", "sha256"), "artifact.chunk": ("upload", "data", "offset"),
    "artifact.finish": ("upload",), "artifact.abort": ("upload",),
    "flash.plan": ("mode", "parts", "images", "names", "purpose", "reboot"),
    "flash.request": ("plan", "request_id"), "flash.withdraw": ("plan", "request_id"),
    "job.find": ("request_id",), "job.get": ("job",), "events": ("job", "after"),
    **transfers.FIELDS,
    **screen.FIELDS,
    **deployment.FIELDS,
    **access.COMMANDS,
    "flash.run": ("plan", "request_id", "confirm"),
}


class ProgramGrants:
    """All checks, consumption and revocation serialize with binding changes on Backend.gate."""

    def __init__(self, backend):
        self.board = backend
        self.grants = {}
        self.saved = ApprovalStore(backend, self.binding())
        self.commands = {}
        self.rejected = {}
        self.worker = None

    def review_command(self, action, params, owner, grant=None):
        require(not any(r.grant is grant for r in self.commands.values()),
                "DEVICE_BUSY", "该账户还有一项操作等待确认")
        review = access.CommandReview(self.board, action, params, owner, grant)
        self.commands[review.row["id"]] = review
        return review

    def command_summary(self):
        return [r.row.copy() for r in list(self.commands.values()) if r.live() and not r.event.is_set()]

    def binding(self):
        return tuple(self.board.cfg[k] for k in BINDING)

    def restorable(self, issuer):
        with self.board.gate:
            self.prune()
            live = {g.get("approval") for g in self.grants.values()}
            return [r.copy() for key, r in self.saved.rows.items() if r["issuer"] == issuer and key not in live]

    def offline(self):
        live = {g.get("approval") for g in list(self.grants.values()) if g["info"]["status"] == "active"}
        return [dict({k: v for k, v in r.items() if k not in ("issuer", "checkout", "signer")}, status="saved", remembered=True)
                for key, r in self.saved.rows.items() if key not in live]

    def approval(self, key, parent, **changes):
        """Resolve a live grant under the gate, never an approval ID supplied by the UI."""
        with self.board.gate:
            self.prune()
            grant = self.grants.get(key)
            require(grant and grant["parent"] is parent and grant["info"]["status"] == "active"
                    and "approval" in grant and not self.board.stopping, "GRANT_EXPIRED", "账户授权已失效")
            saved = grant["approval"]
            if changes:
                self.saved.update(self.binding(), saved, **changes)
            return self.saved.rows[saved].copy()

    def forget_source(self, source):
        with self.board.gate:
            self.saved.remove(self.binding(), {key for key, r in self.saved.rows.items()
                                               if r["source"] == source and r["issuer"] != local_issuer(source)})
            self.prune()

    def open(self, p, source, parent=None, *, direct=False, restore=None):
        # Only the trusted Linux broker receives the ticket. Neither the local
        # administrator's grant list nor the program's handle contains it.
        p = {"minutes": 0, **p}
        require(set(p) == {"board", "user", "uid", "scope", "minutes"}
                and valid_account(p["user"], p["uid"]) and p["scope"] in access.SCOPES,
                "BAD_GRANT", "请核对程序账户和授权范围")
        minutes = access.grant_minutes(p["minutes"])
        with self.board.gate:
            self.prune()
            require(not self.board.stopping and self.live(parent), "STATION_OFFLINE", "接板端连接已断开")
            require(p["board"] == self.board.cfg["board"], "WRONG_BOARD", "请核对接板端绑定")
            require(len(self.grants) < MAX_GRANTS, "TOO_MANY", "请先撤销不用的程序授权")
            # Never match a peer by its display name or by an ID supplied in
            # a program request. Only our verified transport can set issuer.
            issuer = local_issuer(source) if parent is None else parent.get("issuer")
            saved = self.saved.match(issuer, p) if issuer else None
            require(restore is None or saved and saved["id"] == restore, "GRANT_EXPIRED", "原批准已失效或账户已改变")
            require(not saved or not any(g.get("approval") == saved["id"] for g in self.grants.values()),
                    "ALREADY_GRANTED", "已有相同授权，请使用现有入口")
            now = time.time()
            expires = saved["expires"] if saved else (now + minutes*60 if minutes else None)
            require(expires is None or expires > now, "GRANT_EXPIRED", "授权已到期")
            until = time.monotonic() + (expires-now) if expires is not None else None
            info = dict(p, source=source, id=secrets.token_hex(16), status="pending", expires=expires,
                        remembered=bool(issuer), restored=bool(saved))
            if direct:
                info.update(direct=True, status="connecting")
            elif saved:
                info["status"] = "active"
            ticket = secrets.token_hex(32)
            grant = dict(info=info, requested_scope=info["scope"], ticket=ticket, parent=parent,
                         issuer=issuer, binding=self.binding(), until=until, uploads=set())
            if saved:
                grant.update(approval=saved["id"], cursor=self.board.journal.cursor())
            self.grants[info["id"]] = grant
            status = "沿用已核对的批准" if saved else "等待接板人确认"
            self.board.journal.add("system", f"程序申请 · {info['id']} · {info['scope']} · {status}")
            return dict(info=info.copy(), ticket=ticket)

    @staticmethod
    def live(parent):
        return parent is None or parent["until"] > time.monotonic()

    def prune(self):
        expired = self.saved.expired()
        for grant in list(self.grants.values()):
            if (not self.live(grant["parent"]) or grant["binding"] != self.binding()
                    or "approval" in grant and grant["approval"] not in self.saved.rows):
                self.drop(grant)
            elif (grant["until"] is not None and grant["until"] <= time.monotonic()
                  or grant["info"]["expires"] is not None and grant["info"]["expires"] <= time.time()):
                if "approval" in grant:
                    expired.add(grant["approval"])
                self.drop(grant, "expired")
            else:
                for kind in ("file", "screen", "deployment"):
                    if grant.get(kind):
                        grant[kind].prune()
        if expired:
            try:
                self.saved.remove(self.binding(), expired)
            except OSError:
                # Read-only/full state storage must not take down the service
                # or make expired approvals usable. Startup checks time again.
                self.saved.rows = {k: v for k, v in self.saved.rows.items() if k not in expired}
                self.board.journal.add("error", "过期的程序授权已停用，未能更新本机授权文件。")
        for review in self.commands.values():
            if not review.live():
                review.event.set()

    def drop(self, grant, reason="invalidated"):
        key = grant["info"]["id"]
        del self.grants[key]
        for review in self.commands.values():
            if review.grant is grant:
                review.event.set()
        if grant.get("file"):
            grant["file"].stop(reason)
        if grant.get("screen"):
            grant["screen"].stop(reason)
        if grant.get("deployment"):
            grant["deployment"].stop(reason)
        prefix = "程序/" + key + "/"
        for plan in list(self.board.pending.values()):
            if plan.get("operator", "").startswith(prefix):
                self.board.drop_plan(plan, reason)
        try:
            self.board.storage.forget_remote(prefix)
        except OSError as exc:
            self.board.journal.add("error", f"程序临时文件清理失败 · {key} · {exc}")
        self.board.journal.add("system", f"程序授权已结束 · {key}")

    def clear(self):
        with self.board.gate:
            for grant in list(self.grants.values()):
                self.drop(grant)
            for review in self.commands.values():
                review.allowed = False
                review.event.set()
            worker = self.worker
        if worker:
            worker.join()

    def summary(self):
        # Like pending_reviews, this display-only snapshot must not block the
        # management UI on a long device operation. Decisions recheck under gate.
        return [dict(g["info"], approval_id=g.get("approval"),
                     **{k: g[k].row.copy() for k in ("file", "screen", "deployment") if g.get(k)})
                for g in list(self.grants.values()) if g["info"]["status"] != "connecting"]

    def handoff(self, request, result, parent=None, *, target="local"):
        """Keep the public client handle for the local reviewer, never the broker ticket."""
        with self.board.gate:
            self.prune()
            grant = self.grants.get(result["id"])
            require(grant and grant["parent"] is parent, "GRANT_EXPIRED", "申请已失效或来自其他连接")
            info = grant["info"]
            require(result.get("target") == target
                    and grant["requested_scope"] == request.get("scope", access.DEFAULT)
                    and all(info[k] == request[k] for k in ("board", "user", "minutes") if k in request)
                    and re.fullmatch(r"[0-9]{1,10}:" + info["id"], result["handle"]),
                    "BAD_PEER", "返回的程序申请不匹配，请在接板端核对")
            info.update(handle=result["handle"], target=target)
            if info["status"] == "connecting":
                info["status"] = "active" if "approval" in grant else "pending"
            return info.copy()

    def confirm_screen(self, p, result):
        """On the USB desktop require our own approval and frame, not just a peer's PNG."""
        with self.board.gate:
            self.prune()
            shot = self.grants.get(p["grant"], {}).get("screen")
            require(shot and shot.key == p["request_id"] and shot.row["id"] == result.get("id")
                    and shot.row["recipient"] == "keyboard" and shot.preview["project"] == p["project"],
                    "STALE_REQUEST", "工作台与本机截图申请不匹配")
            reply = dict(p, id=shot.row["id"], state=result["state"])
            if p["step"] == "capture" and result["state"] == "delivered":
                require(shot.row["state"] == "delivered", "NOT_APPROVED", "本机未交付该画面")
                reply["screenshot"] = pgs.verified_image(result.get("screenshot"), shot.key, "keyboard", shot.frame_sha)
            return reply

    def proposal_scope(self, owner):
        if owner.startswith("程序/"):
            grant = self.grants.get(owner.split("/")[1])
            require(grant and grant["info"]["status"] == "active" and access.supports(grant["info"]["scope"], "propose"),
                    "GRANT_EXPIRED", "提交方案的程序授权已失效")
            return grant["info"]["scope"]
        return None

    def manage(self, action, p):
        with self.board.gate:
            self.prune()
            if action == "program.list":
                return self.summary() + self.offline()
            if action in ("program.approve_command", "program.reject_command"):
                require(set(p) == {"board", "id"} and p["board"] == self.board.cfg["board"]
                        and p["id"] in self.commands, "STALE_REQUEST", "未找到本机设备操作")
                return self.commands[p["id"]].decide(action == "program.approve_command")
            if action == "program.mode":
                grant = self.grants.get(p["id"])
                require(set(p) == {"board", "id", "from", "mode"} and grant
                        and grant["info"]["board"] == p["board"] and grant["info"]["status"] == "active"
                        and grant["info"]["scope"] == p["from"] and p["from"] in access.PROFILES
                        and p["mode"] in access.PROFILES, "STALE_REQUEST", "授权已变化，请刷新")
                require(grant["info"].get("workspace_task", {}).get("state") not in ("building", "submitting")
                        and not any(r.grant is grant for r in self.commands.values())
                        and not any(grant.get(k) and grant[k].row["state"] in states for k, states in
                                    (("file", transfers.PENDING), ("screen", screen.ACTIVE), ("deployment", deployment.ACTIVE))),
                        "DEVICE_BUSY", "请先处理该授权下的进行中操作，或撤销授权")
                if "approval" in grant:
                    self.saved.save(self.binding(), grant["issuer"], dict(grant["info"], scope=p["mode"]), grant["approval"])
                grant["info"]["scope"] = p["mode"]
                self.board.journal.add("system", f"接板人切换授权 · {p['id']} · {p['mode']}")
                return grant["info"].copy()
            if action in ("program.approve_deploy", "program.reject_deploy"):
                require(set(p) == {"id", "board", "job", "request_id", "token", "accept"},
                        "BAD_INPUT", "请核对应用方案编号及风险")
                grant = self.grants.get(p["id"])
                require(grant and grant.get("deployment") and grant["info"]["board"] == p["board"],
                        "STALE_REQUEST", "未找到本机应用方案")
                return grant["deployment"].decide(p, action == "program.approve_deploy")
            if action in ("program.approve_screen", "program.reject_screen"):
                require(set(p) == {"id", "board", "shot"}, "BAD_INPUT", "请核对截图申请编号")
                grant = self.grants.get(p["id"])
                require(grant and grant.get("screen") and grant["info"]["board"] == p["board"],
                        "STALE_REQUEST", "未找到本机截图申请")
                return grant["screen"].decide(p["shot"], action == "program.approve_screen")
            if action in ("program.approve_file", "program.reject_file"):
                require(set(p) == {"id", "board", "job", "request_id"}, "BAD_INPUT", "请核对申请及请求号")
                grant = self.grants.get(p["id"])
                require(grant and grant.get("file") and grant["info"]["board"] == p["board"],
                        "STALE_REQUEST", "未找到本机文件申请")
                return grant["file"].decide(action == "program.approve_file", p)
            require(action in ("program.approve", "program.approve_ask", "program.revoke", "program.reject") and set(p) == {"id", "board"},
                    "DENIED", "只能在接板端批准或撤销指定申请")
            if action == "program.revoke" and p["id"] in self.saved.rows:
                row = self.saved.rows[p["id"]]
                require(p["board"] == row["board"], "WRONG_BOARD", "请核对接板端绑定")
                self.saved.remove(self.binding(), {p["id"]})
                self.prune()
                return dict(id=p["id"], board=p["board"], status="revoked")
            grant = self.grants.get(p["id"])
            require(grant, "GRANT_EXPIRED", "申请已失效，请重新申请")
            info = grant["info"]
            require(p["board"] == info["board"], "WRONG_BOARD", "请核对接板端绑定")
            if action == "program.revoke":
                if "approval" in grant:
                    self.saved.remove(self.binding(), {grant["approval"]})
                self.drop(grant)
                return dict(info, status="revoked")
            require(info["status"] == "pending", "ALREADY_GRANTED", "已经处理过该申请")
            if action == "program.reject":
                if len(self.rejected) >= MAX_GRANTS:
                    self.rejected.pop(next(iter(self.rejected)))
                self.rejected[info["id"]] = (grant["ticket"], grant["parent"])
                self.drop(grant)
                return dict(id=info["id"], status="rejected")
            scope = info["scope"]
            if action == "program.approve_ask":
                require(info["scope"] == "full", "DENIED", "只有完全接管申请可以改为每次询问")
                scope = "ask"
            if grant["issuer"]:
                grant["approval"] = self.saved.save(self.binding(), grant["issuer"], dict(info, scope=scope))
            info["scope"] = scope
            grant["cursor"] = self.board.journal.cursor()
            info["status"] = "active"
            self.board.journal.add("system", f"接板人批准程序 · {info['id']} · {info['scope']}")
            return info.copy()

    def rpc(self, action, p, parent=None):
        with self.board.gate:
            self.prune()
            decision = self.rejected.get(p["id"]) if action == "program.check" else None
            if decision and parent is decision[1] and isinstance(p.get("ticket"), str) and secrets.compare_digest(
                    decision[0].encode(), p["ticket"].encode()):
                raise Fault("GRANT_REJECTED", "接板人已拒绝授权申请")
            grant = self.grants.get(p["id"])
            require(grant and grant["parent"] is parent and not self.board.stopping
                    and isinstance(p.get("ticket"), str)
                    and secrets.compare_digest(grant["ticket"].encode(), p["ticket"].encode()),
                    "GRANT_EXPIRED", "程序授权无效、已撤销或连接已断开")
            if action == "program.check":
                status = {"status": grant["info"]["status"], "scope": grant["info"]["scope"]}
                if grant.get("deployment"):
                    status["deployment"] = deployment.public(grant["deployment"].row)
                return status
            if action == "program.release":
                self.drop(grant)
                return {}
            require(action == "program.invoke", "DENIED", "不支持的程序操作")
            require(grant["info"]["status"] == "active", "PENDING_APPROVAL", "等待接板人批准程序申请")
            request = p["request"]
            require(isinstance(request, dict) and set(request) == {"v", "action", "params", "session"}
                    and request["v"] == 1 and isinstance(request["action"], str)
                    and isinstance(request["params"], dict) and isinstance(request["session"], str)
                    and re.fullmatch(r"[\w-]{1,64}", request["session"]), "BAD_INPUT", "程序请求格式错误")
            params = request["params"]
            require(params.get("board") == grant["info"]["board"], "WRONG_BOARD", "程序授权与 --board 不符")
            owner = f"程序/{p['id']}/{request['session']}"
            if request["action"] == "transfer.request" and re.fullmatch("workspace-[0-9a-f]{32}", request["session"]):
                job = request["session"].removeprefix("workspace-")
                task = grant["info"].get("workspace_task", {})
                require(task.get("request_id") == job and task.get("state") == "building"
                        and params.get("request_id") == "stage-"+job and params.get("direction") == "push"
                        and params.get("path") == f"{adb_files.DIRECTORY}/{params.get('sha256')}.pgsapp",
                        "STALE_REQUEST", "本次编译已结束或文件不匹配")
            preview = p.get("preview")
            if isinstance(preview, dict) and grant["info"]["scope"] in access.PROFILES:
                # A stale browser's “submit for approval” must never become “run now”.
                preview = preview.copy()
                require(preview.pop("policy", None) == grant["info"]["scope"],
                        "STALE_REQUEST", "授权模式已更改，请刷新后重新操作")
            result = self.execute(grant, owner, request["action"], params, preview)
            if not isinstance(result, (screen.Capture, access.CommandReview)):
                # A scan, hash or device query may outlast the authorization.
                self.prune()
                require(p["id"] in self.grants, "GRANT_EXPIRED", "操作期间程序授权已结束")
                if request["action"] == "transfer.read":
                    require(grant["file"].row["state"] == "downloading", "INTERRUPTED", "取回期间授权已结束")
                return result
        # Do not hold the device gate while awaiting a reader or human decision.
        return result.receive()

    def execute(self, grant, owner, action, p, preview=None):
        # Deliberately no call to ordinary dispatch: its peer and Agent scopes
        # can include arbitrary shell, writes, or automatic flash permissions.
        b, info = self.board, grant["info"]
        scope = info["scope"]
        require(action in FIELDS, "DENIED", "程序未获准执行此操作")
        require(set(p) <= {"board", *FIELDS[action]}, "BAD_INPUT", "此操作不接受额外参数")
        if action == "doctor":
            capabilities = list(OBSERVE)
            if info.get("direct"):
                capabilities.append("build.progress")
            if scope in ("screen", "deploy"):
                capabilities.remove("serial.tail")
            if access.supports(scope, "deploy"):
                capabilities.extend(deployment.FIELDS)
            if access.supports(scope, "screen"):
                capabilities.extend(screen.FIELDS)
            if access.supports(scope, "propose"):
                capabilities.extend(PROPOSALS)
            if access.supports(scope, "files"):
                capabilities.extend((*transfers.FIELDS, *JOBS))
            if scope in access.PROFILES:
                capabilities.extend(access.COMMANDS)
                capabilities.append("preview.set")
                capabilities.append("flash.run")
                capabilities = list(dict.fromkeys(capabilities))
            if scope == "version" and not info.get("used"):
                capabilities.append("adb.version")
            public = {k: info[k] for k in ("id", "scope", "expires", "used") if k in info}
            if "preview" in info:
                public["preview"] = info["preview"].copy()
            if access.supports(scope, "files"):
                public.update(directory=adb_files.DIRECTORY, max_bytes=adb_files.MAX_BYTES)
            info.setdefault("verified", time.time())
            return dict(board=info["board"], system=sys.platform, program=public, capabilities=capabilities, can_notify=True,
                        profile={k: ESCREEN_191[k] for k in ("model", "soc", "storage")},
                        workspace={k: b.cfg[k] for k in ("board", "adb", "port", "baud", "fastboot", "rockusb")},
                        serial={"open": b.term.state()["open"]}, active=bool(b.active), control=scope == "full",
                        agent_parts=sorted(DEFAULT_PARTITIONS) if scope == "full" else [])
        if scope in access.PROFILES and action in access.COMMANDS:
            if scope == "ask":
                return self.review_command(action, p, owner, grant)
            b.journal.add("system", f"完全接管 · {info['id']} · {action}")
            return access.device_command(b, action, p, owner)
        if access.supports(scope, "screen") and action in screen.FIELDS:
            return screen.invoke(b, grant, owner, action, p, preview)
        if access.supports(scope, "deploy") and action in deployment.FIELDS:
            return deployment.invoke(b, grant, owner, action, p, preview)
        if action == "preview.set":
            require(scope in access.PROFILES, "DENIED", "需要每次询问或完全接管授权")
            mode, app, project = p.get("mode"), p.get("app"), p.get("project")
            require(mode in ("simulator", "live", "ready") and isinstance(app, str)
                    and (re.fullmatch("[a-zA-Z0-9_]{1,64}", app) if mode == "simulator" else not app)
                    and isinstance(project, str) and re.fullmatch("[a-f0-9]{24}", project),
                    "BAD_INPUT", "无效的预览请求")
            now = time.time()
            if mode == "ready":
                require(now - grant.get("last_alert", 0) >= 10, "DEVICE_BUSY", "刚刚已发送验收提示")
                grant["last_alert"] = now
                b.notices.publish(owner.rsplit("/", 1)[1], {"title": "请验收", "text": "Copilot 邀请你检查实机效果。"},
                                  program=info["id"])
            info["preview"] = dict(id=secrets.token_hex(16), project=project, mode=mode, app=app, ts=now, state="queued")
            return info["preview"].copy()
        if action == "build.progress":
            # A compiler can report only its own build, never a device receipt.
            require(info.get("direct") and owner.endswith("/pgs"), "DENIED", "仅用于直连工程编译")
            app, key, phase = p.get("app"), p.get("job"), p.get("state")
            require(isinstance(app, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,99}", app)
                    and isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key)
                    and phase in ("running", "failed", "packaged"), "BAD_INPUT", "无效的编译进度")
            last = info.get("build")
            if phase == "running":
                require(info.get("workspace_task", {}).get("state") not in ("building", "submitting"),
                        "DEVICE_BUSY", "请等待工作区任务完成")
                require(not last or last["state"] != "running" or last["started"] < time.time()-1800,
                        "DEVICE_BUSY", "请等待本次编译完成")
                info["build"] = dict(app=app, job=key, state=phase, started=time.time())
            else:
                require(last and last["job"] == key and last["app"] == app and last["state"] == "running",
                        "STALE_REQUEST", "编译任务已变化")
                info["build"] = dict(last, state=phase)
            return dict(state=phase)
        if action == "notify":
            result = b.notices.publish(owner.rsplit("/", 1)[1], p, program=info["id"])
            info["notified"] = result["ts"]
            return result
        if action == "devices.list":
            with b.exclusive(info["board"], allow_lease=True):
                scan = b.discover()
                result = {"scanned_at": scan["scanned_at"]}
                for mode in ("adb", "fastboot", "rockusb", "serial"):
                    key = "port" if mode == "serial" else "id"
                    target = b.cfg["port" if mode == "serial" else mode]
                    result[mode] = [{k: row[k] for k in (key, "state", "mode") if k in row}
                                    for row in scan[mode] if target and row[key] == target
                                    and (mode != "serial" or row["hwid"] == b.cfg["hwid"])]
                    if mode + "_code" in scan:
                        result[mode + "_code"] = scan[mode + "_code"]
                return result
        if action == "serial.tail" and scope not in ("screen", "deploy"):
            return b.serial("tail", p, owner, True, since=grant["cursor"])
        if scope == "version" and action == "adb.version":
            require(not info.get("used"), "ALREADY_USED", "本次版本查询已使用，请重新申请")
            # Even a lost response or timeout must not allow replay.
            if "approval" in grant:
                self.saved.remove(self.binding(), {grant["approval"]})
                del grant["approval"]
                info["remembered"] = False
            info["used"] = True
            b.journal.add("adb", f"{owner} · 单次查询内核版本")
            return b.adb("shell", dict(board=info["board"], args=["uname", "-r"], timeout=10), owner)
        if (scope in access.PROFILES or scope in ("propose", "files")) and action in JOBS:
            by_request = action == "job.find"
            value = p.get("request_id" if by_request else "job")
            require(isinstance(value, str) and value, "NO_JOB", "请指定本次程序的任务")
            job = None
            if access.supports(scope, "files"):
                job = b.journal.operation(value, by_request)
            if not job and access.supports(scope, "propose"):
                job = b.journal.lookup(value, owner) if by_request else b.journal.find(value)
            require(job and job.get("operator", job["owner"]) == owner, "NO_JOB", "未找到本次程序提交的任务")
            if action == "events":
                return b.journal.read(p.get("after", 0), job=job["job_id"], include_raw=False)
            return job
        if access.supports(scope, "files") and action in transfers.FIELDS:
            if action == "transfer.request":
                return transfers.request_file(b, grant, owner, p)
            require(grant.get("file"), "NOT_APPROVED", "请先提交单次文件申请")
            return grant["file"].call(action, p, owner)
        if scope in access.PROFILES and action == "flash.run":
            return b.submit(p, True, owner)
        require(access.supports(scope, "propose") and action in PROPOSALS, "DENIED", "程序未获准执行此操作")
        if action in UPLOADS:
            result = b.storage.transfer(action, p, owner)
            if action == "artifact.finish":
                grant["uploads"].add((owner, result["artifact_id"]))
            return result
        if action == "flash.plan":
            parts = ordered(p["mode"], p["parts"])
            require(isinstance(p.get("images"), dict) and set(p["images"]) == set(parts)
                    and all((owner, sha) in grant["uploads"] for sha in p["images"].values()),
                    "DENIED", "只能使用本授权、本会话已上传并校验的镜像")
            with b.exclusive(info["board"]):
                plan = b.plan(p, remote=True)
                plan.update(operator=owner, expires=access.limit_expiry(info, plan["expires"]))
                if info["id"] not in self.grants:
                    b.drop_plan(plan, "expired")
                    raise Fault("GRANT_EXPIRED", "暂存期间授权已失效")
                return plan
        if action == "flash.request":
            return b.submit(p, True, owner, request_only=True)
        if action == "flash.withdraw":
            return b.close_request(action, p, owner, local=False)
        raise Fault("DENIED", "不支持的程序操作")
