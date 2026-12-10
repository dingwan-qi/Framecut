"""Persistent, leased media jobs. Run with python -m studio.worker."""
import signal
import threading
import time
from . import store
from .edit import change
from .indexer import analyze
from .planner import duration, plan, span, validate
from .render import render


def read_assets(pid):
    with store.session() as s:
        rows = s.rows("SELECT * FROM assets WHERE pid=? ORDER BY created,id", (pid,))
    return {a["id"]: a for a in rows}


def index_one(a, report):
    result, cues = analyze(a, report)
    with store.session(True) as s:
        # A user-provided transcript takes precedence over asynchronous ASR.
        current = s.one("SELECT cues FROM assets WHERE id=?", (a["id"],))
        actual = current["cues"] or cues
        s.sql("UPDATE assets SET analysis=?,cues=?,status='ready' WHERE id=?",
              (store.dump(result), store.dump(actual), a["id"]))


def execute(job, report):
    pid, jid, kind, b = job["pid"], job["id"], job["kind"], job["payload"]
    assets = read_assets(pid)
    if kind == "index":
        a = assets[b["asset"]]
        index_one(a, report)
        return {"asset": a["id"]}
    if kind == "demo":
        for i, a in enumerate(assets.values()):
            if a["status"] != "ready":
                report(5 + i * 7, "载入示例素材")
                index_one(a, lambda percent, stage: report(5 + int((i + percent / 100) * 9), stage))
        assets = read_assets(pid)
    if kind == "render":
        with store.session() as s:
            v = s.one("SELECT * FROM versions WHERE pid=? AND id=?", (pid, b["version"]))
        tl = v["timeline"]
        validate(tl, assets)
        lo, hi = b.get("scope", [0, duration(tl)])
        return {"version": v["id"], "media": render(pid, tl, assets, b["profile"], lo, hi, report)}
    with store.session() as s:
        v = s.one("SELECT * FROM versions WHERE id=? AND pid=?", (jid, pid))
    if v is None:
        report(10, "编排时间线" if kind != "edit" else "解析局部修改")
        if kind in ("plan", "demo"):
            tl = b.get("approved_timeline")
            if tl is None:
                tl = plan(assets, b["settings"])
                unmatched = tl.pop("unmatched", [])
                tl["subtitles"] = {k: v["cues"] for k, v in assets.items() if v["kind"] == "video"}
                if kind == "plan" and unmatched:
                    validate(tl, assets)
                    for section in unmatched:
                        footage = span(tl["clips"], section["start"], section["end"])
                        section["sources"] = list(dict.fromkeys(assets[c["video"]]["name"] for c in footage))
                    return {"needs_plan_confirmation": True, "unmatched": unmatched, "proposal": tl}
            scope = [0, duration(tl)]
        elif kind == "edit":
            with store.session() as s:
                base = s.one("SELECT * FROM versions WHERE pid=? AND id=?", (pid, b["parent"]))
            result = change(base["timeline"], assets, b["edit"])
            if "timeline" not in result:
                return {**result, "request": b["edit"]}
            tl, scope = result["timeline"], result["scope"]
        else:
            raise ValueError("任务类型无效")
        validate(tl, assets)
        # Snapshot relevant speech text so later transcript edits cannot change older versions.
        if kind == "edit":
            saved = tl.setdefault("subtitles", {})
            for a in assets.values():
                if a["id"] not in saved:
                    saved[a["id"]] = a["cues"]
        with store.session(True) as s:
            s.sql("""INSERT INTO versions(id,pid,parent,base_revision,label,timeline,scope,created)
                     VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                  (jid, pid, b.get("parent"), b["revision"], b["label"], store.dump(tl), store.dump(scope), time.time()))
            v = s.one("SELECT * FROM versions WHERE id=? AND pid=?", (jid, pid))
    media = render(pid, v["timeline"], assets, "preview", *v["scope"], report)
    return {"version": v["id"], "media": media}


def claim(owner):
    now = time.time()
    with store.session(True) as s:
        row = s.one("""SELECT * FROM jobs WHERE status='queued' OR (status='running' AND heartbeat<?)
                     ORDER BY created LIMIT 1""", (now - 90,))
        if not row:
            return None
        cur = s.sql("""UPDATE jobs SET owner=?,status='running',heartbeat=?,stage='开始处理'
                     WHERE id=? AND (status='queued' OR (status='running' AND heartbeat<?))""",
                  (owner, now, row["id"], now - 90))
        return row if cur.rowcount == 1 else None


def run_job(job, owner):
    jid = job["id"]
    stop = threading.Event()
    def heartbeat():
        while not stop.wait(12):
            with store.session(True) as s:
                s.sql("UPDATE jobs SET heartbeat=? WHERE id=? AND owner=? AND status='running'", (time.time(), jid, owner))
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    def report(p, stage):
        with store.session(True) as s:
            cur = s.sql("UPDATE jobs SET percent=?,stage=?,heartbeat=? WHERE id=? AND owner=? AND status='running'",
                      (int(p), stage, time.time(), jid, owner))
            if not cur.rowcount:
                raise RuntimeError("任务已移交")
    try:
        result = execute(job, report)
        with store.session(True) as s:
            stage = "等待确认素材" if result.get("needs_plan_confirmation") else "完成"
            s.sql("UPDATE jobs SET status='done',percent=100,stage=?,result=?,error='' WHERE id=? AND owner=?",
                  (stage, store.dump(result), jid, owner))
    except Exception as exc:
        message = str(exc)[:800] or type(exc).__name__
        with store.session(True) as s:
            cur = s.sql("UPDATE jobs SET status='failed',stage='处理失败',error=? WHERE id=? AND owner=?",
                      (message, jid, owner))
            if cur.rowcount and job["kind"] == "index":
                s.sql("UPDATE assets SET status='failed' WHERE id=?", (job["payload"]["asset"],))
    finally:
        stop.set()


def main():
    store.init()
    owner = store.uid()
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    while not done.is_set():
        job = claim(owner)
        if job:
            run_job(job, owner)
        else:
            done.wait(.35)


if __name__ == "__main__":
    main()

