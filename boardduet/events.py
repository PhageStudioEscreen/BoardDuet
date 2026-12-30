"""Bounded event history and durable, idempotent job submissions."""
import json
import sqlite3
import threading
import time
from collections import deque

from boardduet.core import require

# The byte budget covers both UTF-8 display text and the Base64 raw copy.
SERIAL_CACHE_BYTES = 8 * 1024 * 1024
SERIAL_CACHE_EVENTS = 4096
STREAM_BATCH = 32
TIMELINE_BATCH = 500
EVENT_HISTORY = 20000


class Journal:
    def __init__(self, root):
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.db = sqlite3.connect(root / "jobs.sqlite", check_same_thread=False, isolation_level=None)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, text TEXT, job TEXT, raw TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, request TEXT UNIQUE, data TEXT);
            CREATE TABLE IF NOT EXISTS approvals(
                request TEXT PRIMARY KEY, owner TEXT, state TEXT, expires REAL, data TEXT);
            CREATE TABLE IF NOT EXISTS file_jobs(
                id TEXT PRIMARY KEY, request TEXT UNIQUE, state TEXT, data TEXT);
            CREATE INDEX IF NOT EXISTS deployment_by_device ON file_jobs(
                json_extract(data, '$.board'), json_extract(data, '$.target'))
                WHERE json_extract(data, '$.kind')='deployment';
            CREATE INDEX IF NOT EXISTS approvals_by_owner ON approvals(owner);
            CREATE TRIGGER IF NOT EXISTS approval_to_job AFTER INSERT ON jobs
                BEGIN DELETE FROM approvals WHERE request=NEW.request; END;
            CREATE INDEX IF NOT EXISTS events_by_kind ON events(kind,seq);
            CREATE INDEX IF NOT EXISTS events_nonserial ON events(seq) WHERE kind!='serial';
            CREATE TABLE IF NOT EXISTS retention(kind TEXT PRIMARY KEY, through INTEGER);
            INSERT OR IGNORE INTO retention VALUES('serial', 0);
        """)
        # A job atomically supersedes its receipt. Plans are memory-only;
        # leftover snapshot files cannot be approved after a restart.
        self.db.execute("""UPDATE approvals SET state=CASE WHEN expires<=?
                           THEN 'expired' ELSE 'invalidated' END WHERE state='pending'""", (time.time(),))
        # A lost write reply is never evidence that the device did not write.
        self.db.execute("""UPDATE file_jobs SET state=CASE WHEN state='writing' THEN 'unknown'
                           ELSE 'invalidated' END WHERE state IN
                           ('pending','approved','uploading','reading','downloading','writing')""")
        self.serial_floor = self.db.execute("SELECT through FROM retention WHERE kind='serial'").fetchone()[0]
        # Keep only lengths in RAM. Rebuild them once on restart, including legacy logs.
        self.window = deque(self.db.execute("""
            SELECT seq,length(cast(text AS blob))+length(raw)
            FROM events WHERE kind='serial' ORDER BY seq"""))
        self.serial_bytes = sum(size for _, size in self.window)
        self._trim_serial()
        self.last_nonserial = self.cursor()
        self.until_trim = 500
        with self.lock:
            for (data,) in self.db.execute("SELECT data FROM jobs").fetchall():
                job = json.loads(data)
                if job["state"] in ("queued", "running", "cancelling"):
                    job.update(state="unknown", error="服务中断，请人工核验后再发起新任务")
                    self.save(job)
                    self.add("error", job["error"], job["job_id"])

    def cursor(self):
        with self.lock:
            return self.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]

    def _trim_serial(self):
        if self.serial_bytes <= SERIAL_CACHE_BYTES and len(self.window) <= SERIAL_CACHE_EVENTS:
            return
        # Evict in batches, not one transaction per incoming serial chunk.
        while self.window and (self.serial_bytes > SERIAL_CACHE_BYTES * 7 // 8
                               or len(self.window) > SERIAL_CACHE_EVENTS * 7 // 8):
            self.serial_floor, size = self.window.popleft()
            self.serial_bytes -= size
        self.db.execute("UPDATE retention SET through=? WHERE kind='serial'", (self.serial_floor,))
        self.db.execute("DELETE FROM events WHERE kind='serial' AND seq<=?", (self.serial_floor,))

    def add(self, kind, text, job="", raw=""):
        with self.lock:
            text = text[:8192]
            row = self.db.execute("INSERT INTO events(ts,kind,text,job,raw) VALUES(?,?,?,?,?)",
                                  (time.time(), kind, text, job, raw))
            if kind == "serial":
                size = len(text.encode()) + len(raw)
                self.serial_bytes += size
                self.window.append((row.lastrowid, size))
                self._trim_serial()
            else:
                self.last_nonserial = row.lastrowid
                self.until_trim -= 1
                if not self.until_trim:
                    # Serial has its own byte/count budget. Its sequence numbers
                    # must not age out plans, failures, or other task history.
                    self.db.execute("""DELETE FROM events WHERE kind!='serial' AND seq<=(
                        SELECT seq FROM events WHERE kind!='serial' ORDER BY seq DESC LIMIT 1 OFFSET ?
                    )""", (EVENT_HISTORY,))
                    self.until_trim = 500
            self.changed.notify_all()
            return row.lastrowid

    def live(self, after, timeout=1, closing=None):
        """Keep terminal data and important events on independent retention budgets."""
        with self.changed:
            require(not closing or not closing.is_set(), "STOPPING", "日志流已关闭")
            if after is not None and after == self.cursor():
                self.changed.wait(timeout)
                require(not closing or not closing.is_set(), "STOPPING", "日志流已关闭")
            batch = self.read(after, "serial", limit=STREAM_BATCH, latest=True, include_raw=False)
            if after is None or after < self.last_nonserial:
                # Read the timeline only when it changes, never per serial chunk.
                timeline = self.read(after, limit=TIMELINE_BATCH, latest=True, timeline=True)
                batch["events"].extend(timeline["events"])
                batch["events"].sort(key=lambda e: e["seq"])
            return batch

    def read(self, after=None, kind="", job="", limit=300, latest=False, include_raw=True, timeline=False):
        with self.lock:
            first = self.db.execute("SELECT min(seq) FROM events").fetchone()[0] or 0
            end = self.cursor()
            tail = after is None
            start = 0 if tail else int(after)
            require(0 <= start <= end, "BAD_CURSOR", "游标无效，可能已切换实例")
            # Live terminal needs decoded text only; raw bytes remain available to CLI.
            columns = "*" if include_raw else "seq,ts,kind,text,job,''"
            if timeline and latest:
                columns = "seq,ts,kind,substr(text,1,769),job,''"
            sql = f"SELECT {columns} FROM events WHERE seq>?"
            params = [start]
            if timeline:
                # Older databases also contain individual command/lease records.
                # Filter BEFORE LIMIT so even a flood cannot hide an earlier error.
                sql += """ AND kind!='serial' AND kind!='input'
                    AND NOT (kind='adb' AND (text LIKE '%adb.shell' OR text LIKE '%adb.log' OR text LIKE '%adb.wait'))
                    AND NOT (kind='system' AND (text LIKE '%获得串口输入权' OR text LIKE '%释放串口输入权'))"""
            for column, value in (("kind", kind), ("job", job)):
                if value:
                    sql += f" AND {column}=?"
                    params.append(value)
            order = "DESC" if tail or latest else "ASC"
            rows = self.db.execute(sql + f" ORDER BY seq {order} LIMIT ?", [*params, limit + int(latest)]).fetchall()
            missed = len(rows) > limit
            if missed:
                rows.pop()
            if tail or latest:
                rows.reverse()
            events = [dict(seq=s, ts=t, kind=k, text=v, job=j, raw=r) for s, t, k, v, j, r in rows]
            serial_gap = not timeline and not job and kind in ("", "serial") and start < self.serial_floor
            return dict(events=events, cursor=rows[-1][0] if len(rows) == limit and not tail and not latest else end,
                        gap=not tail and (missed or serial_gap or start < first - 1))

    def request_approval(self, plan, request, owner):
        # Persist only the receipt, never a runnable plan, file path or SSH details.
        receipt = {k: plan[k] for k in ("board", "mode", "parts", "plan_id", "expires")}
        receipt.update(kind="approval", request_id=request, owner=owner, started=time.time())
        with self.lock:
            self.db.execute("INSERT INTO approvals VALUES(?,?,'pending',?,?)",
                            (request, owner, plan["expires"], json.dumps(receipt, ensure_ascii=False)))
        return dict(receipt, state="pending")

    def close_approval(self, request, state):
        with self.lock:
            self.db.execute("UPDATE approvals SET state=? WHERE request=? AND state='pending'", (state, request))

    def approvals(self, owner=None):
        with self.lock:
            sql = "SELECT state,data FROM approvals"
            if owner is not None:
                sql += " WHERE owner=?"
            rows = self.db.execute(sql + " ORDER BY rowid DESC LIMIT 100", () if owner is None else (owner,))
            return [dict(json.loads(data), state=state) for state, data in rows]

    def lookup(self, request, owner=None):
        with self.lock:
            job = self.find(request, True)
            if job:
                return job
            row = self.db.execute("SELECT owner,state,data FROM approvals WHERE request=?", (request,)).fetchone()
            if row and (owner is None or row[0] == owner):
                return dict(json.loads(row[2]), state=row[1])

    def save(self, job):
        with self.lock:
            self.db.execute("""INSERT INTO jobs VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET data=excluded.data""",
                (job["job_id"], job["request_id"], json.dumps(job, ensure_ascii=False)))

    def save_operation(self, job):
        """File and app receipts share the existing private table, never a resumable work queue."""
        with self.lock:
            self.db.execute("""INSERT INTO file_jobs VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET state=excluded.state,data=excluded.data""",
                (job["job_id"], job["request_id"], job["state"], json.dumps(job, ensure_ascii=False)))

    def operation(self, value, by_request=False):
        with self.lock:
            column = "request" if by_request else "id"
            row = self.db.execute(f"SELECT state,data FROM file_jobs WHERE {column}=?", (value,)).fetchone()
            if row:
                return dict(json.loads(row[1]), state=row[0])

    def app_receipts(self, board, target):
        """Recent display-only history. The column, not stale JSON, owns crash recovery."""
        if not target:
            return []
        with self.lock:
            rows = self.db.execute("""
                SELECT state,data FROM file_jobs
                WHERE json_extract(data, '$.kind')='deployment'
                  AND json_extract(data, '$.board')=? AND json_extract(data, '$.target')=?
                ORDER BY rowid DESC LIMIT 100""", (board, target)).fetchall()
        receipts = []
        for state, data in rows:
            job = json.loads(data)
            plan = job["plan"]
            receipts.append(dict(state=state, started=job["started"], request_id=job["request_id"],
                                 app=plan["app"], version=plan["version"],
                                 action="backup" if plan.get("backup_only") else plan["pick"].partition(":")[0],
                                 verified=job.get("verified", "") if state == "succeeded" else ""))
        return receipts

    def find(self, value, by_request=False):
        with self.lock:
            column = "request" if by_request else "id"
            row = self.db.execute(f"SELECT data FROM jobs WHERE {column}=?", (value,)).fetchone()
            return json.loads(row[0]) if row else None

    def recent(self):
        with self.lock:
            return [json.loads(r[0]) for r in self.db.execute("SELECT data FROM jobs ORDER BY rowid DESC LIMIT 100")]
