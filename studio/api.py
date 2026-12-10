import contextlib
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import providers, store
from .config import DATA, FPS, MAX_FILE, ROOT
from .edit import candidates
from .media import digest_file, parse_srt, probe
from .planner import settings
from .worker import read_assets

ASSETS = ROOT / "studio"
TOKEN = os.getenv("STUDIO_ACCESS_TOKEN", "")


@contextlib.asynccontextmanager
async def lifespan(app):
    store.init()
    worker = None
    if os.getenv("STUDIO_EXTERNAL_WORKER") != "1":
        worker = subprocess.Popen([sys.executable, "-m", "studio.worker"], cwd=ROOT)
    yield
    if worker:
        worker.terminate()
        try:
            worker.wait(timeout=3)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()


app = FastAPI(title="帧序 Framecut", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def local_access(request: Request, call_next):
    path = request.url.path
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "请求来源无效"}, status_code=403)
    protected = path.startswith(("/api/", "/media/")) and path != "/api/login"
    if TOKEN and protected:
        cookie = request.cookies.get("framecut_session", "")
        expected = hmac.new(TOKEN.encode(), b"framecut-local-session", hashlib.sha256).hexdigest()
        if not hmac.compare_digest(cookie, expected):
            return JSONResponse({"detail": "请输入访问口令"}, status_code=401)
    return await call_next(request)


class Login(BaseModel):
    token: str = Field(max_length=500)


@app.post("/api/login")
def login(body: Login, request: Request):
    if not TOKEN or not hmac.compare_digest(body.token.encode(), TOKEN.encode()):
        raise HTTPException(403, "口令不正确")
    response = JSONResponse({"ok": True})
    value = hmac.new(TOKEN.encode(), b"framecut-local-session", hashlib.sha256).hexdigest()
    response.set_cookie("framecut_session", value, httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return response


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=422)


def need(value, label="项目"):
    if not value:
        raise HTTPException(404, label + "不存在")
    return value


def project(s, pid):
    return need(s.one("SELECT * FROM projects WHERE id=?", (pid,)))


def version(s, pid, vid):
    return need(s.one("SELECT * FROM versions WHERE pid=? AND id=?", (pid, vid)), "版本")


def by_pid(pid):
    with store.session() as s:
        return project(s, pid)


def new_project(s, name):
    pid = store.uid()
    s.sql("INSERT INTO projects(id,name,created) VALUES(?,?,?)", (pid, name, time.time()))
    return pid


@app.get("/api/config")
def config():
    return {"fps": FPS, "models": providers.capabilities(), "max_upload_mb": MAX_FILE // 1024**2}


@app.get("/api/projects")
def projects():
    with store.session() as s:
        return s.rows("SELECT * FROM projects ORDER BY created DESC")


class Create(BaseModel):
    name: str = Field(default="未命名短片", max_length=100)


@app.post("/api/projects")
def create(body: Create):
    with store.session(True) as s:
        return {"id": new_project(s, body.name.strip() or "未命名短片")}


def prepare_media(source, name, kind, note="", cues=None):
    info = probe(source, kind)
    aid = store.uid()
    digest = digest_file(source)
    ext = Path(name).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,6}", ext):
        ext = ".mp4" if kind == "video" else ".m4a"
    key = f"originals/{digest}{ext}"
    store.publish(key, source)
    return (aid, Path(name.replace("\\", "/")).name[:180], kind, key, digest, note[:600],
            "indexing", store.dump(info), store.dump(cues or []), time.time())


def add_media(s, pid, prepared):
    aid, *fields = prepared
    s.sql("""INSERT INTO assets(id,pid,name,kind,blob,digest,note,status,info,cues,created)
             VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
          (aid, pid, *fields))
    return aid


@app.post("/api/demo")
def demo():
    directory = ASSETS / "demo"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf8"))
    prepared = [prepare_media(directory / row["file"], row["name"], "video", row["note"], row["cues"]) for row in manifest]
    with store.session(True) as s:
        pid = new_project(s, "潮汐实验 · 动态海报")
        for item in prepared:
            add_media(s, pid, item)
        opts = settings({"scene": "demo", "seconds": 18, "aspect": "16:9", "music": "pulse",
                       "goal": "用开场、交互演示和最终结果介绍这次动态海报实验"})
        jid = store.enqueue(s, pid, "demo", {"parent": None, "revision": 0, "label": "示例初剪", "settings": opts})
    return {"id": pid, "job": jid}


@app.post("/api/projects/{pid}/assets")
def upload(pid: str, file: UploadFile=File(...), kind: str=Form("video"), note: str=Form("")):
    by_pid(pid)
    if kind not in ("video", "music"):
        raise ValueError("素材类型无效")
    with tempfile.NamedTemporaryFile(dir=DATA, delete=False) as f:
        tmp = Path(f.name)
        try:
            size = 0
            while True:
                block = file.file.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > MAX_FILE:
                    raise ValueError("文件超过单次上传上限")
                f.write(block)
            f.close()
            item = prepare_media(tmp, file.filename or "素材.mp4", kind, note)
            with store.session(True) as s:
                aid = add_media(s, pid, item)
                jid = store.enqueue(s, pid, "index", {"asset": aid})
        finally:
            file.file.close()
            tmp.unlink(missing_ok=True)
    return {"asset": aid, "job": jid}


class Annotation(BaseModel):
    note: str = Field(default="", max_length=600)
    srt: str | None = Field(default=None, max_length=350000)


@app.patch("/api/projects/{pid}/assets/{aid}")
def annotate(pid: str, aid: str, body: Annotation):
    with store.session(True) as s:
        a = need(s.one("SELECT * FROM assets WHERE pid=? AND id=?", (pid, aid)), "素材")
        if body.srt is not None:
            cues = parse_srt(body.srt)
            if body.srt.strip() and not cues:
                raise ValueError("没有识别到 SRT 时间码")
            if any(c["start"] >= a["info"]["frames"] or c["end"] > a["info"]["frames"] + 1 for c in cues):
                raise ValueError("字幕超出这份原片的时长")
            s.sql("UPDATE assets SET note=?,cues=? WHERE id=?", (body.note, store.dump(cues), aid))
        else:
            s.sql("UPDATE assets SET note=? WHERE id=?", (body.note, aid))
    return {"ok": True}


def asset_view(a):
    sample = a["analysis"].get("samples", [])
    thumb = sample[min(len(sample) - 1, len(sample) // 4)].get("thumb") if sample else None
    return {k: a[k] for k in ("id", "name", "kind", "note", "status", "info", "cues")} | {
        "thumb": "/media/" + thumb if thumb else None, "samples": len(sample),
        "methods": a["analysis"].get("methods", []), "warnings": a["analysis"].get("warnings", []),
        "bpm": a["analysis"].get("bpm")}


def job_view(job):
    job["result"].pop("proposal", None)
    return job


@app.get("/api/projects/{pid}")
def detail(pid: str):
    with store.session() as s:
        p = project(s, pid)
        assets = s.rows("SELECT * FROM assets WHERE pid=? ORDER BY created,id", (pid,))
        vs = s.rows("SELECT id,parent,label,scope,accepted,base_revision,created FROM versions WHERE pid=? ORDER BY created DESC", (pid,))
        jobs = s.rows("SELECT id,kind,status,stage,percent,result,error,created FROM jobs WHERE pid=? ORDER BY created DESC LIMIT 60", (pid,))
    return {"project": p, "assets": [asset_view(a) for a in assets], "versions": vs,
            "jobs": [job_view(job) for job in jobs]}


@app.get("/api/projects/{pid}/assets/{aid}/source")
def original(pid: str, aid: str):
    with store.session() as s:
        a = need(s.one("SELECT blob,name FROM assets WHERE pid=? AND id=?", (pid, aid)), "素材")
    return FileResponse(store.materialize(a["blob"]))


@app.get("/api/projects/{pid}/versions/{vid}")
def get_version(pid: str, vid: str):
    with store.session() as s:
        v = version(s, pid, vid)
    return v


class PlanRequest(BaseModel):
    scene: Literal["auto", "demo", "event", "interview", "vlog"] = "auto"
    goal: str = Field(default="", max_length=1200)
    seconds: float = Field(default=40, ge=1, le=60, allow_inf_nan=False)
    aspect: Literal["9:16", "16:9", "1:1"] = "9:16"
    music: str = Field(default="pulse", max_length=100)
    captions: bool = True


class SourcePoint(BaseModel):
    asset: str = Field(min_length=1, max_length=64)
    start: int = Field(ge=0, description="原片入点，单位为 25 fps 的帧")


class EditRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)
    instruction: str = Field(default="", max_length=1200)
    clip: str | None = Field(default=None, max_length=64)
    range: tuple[float, float] | None = Field(default=None, description="成片起止时间，单位为秒")
    operation: Literal["replace", "shorten", "delete", "mute", "music_off", "music_down"] | None = None
    candidate: SourcePoint | None = None
    keep_audio: bool | None = None
    seconds: float | None = Field(default=None, gt=0, le=60, allow_inf_nan=False)
    short_policy: Literal["ask", "keep_tail", "shorten"] = "ask"


class RenderRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)
    profile: Literal["preview", "export"] = "preview"


RequestKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def reserve_job(s, pid, operation, key, request):
    """Reserve a job ID in the same transaction that will enqueue the job."""
    jid = store.uid()
    if key is None:
        return jid, True
    signature = hashlib.sha256(store.dump(request).encode("utf-8")).hexdigest()
    inserted = s.sql("""INSERT INTO job_requests(pid,operation,request_key,signature,jid)
                        VALUES(?,?,?,?,?) ON CONFLICT(pid,operation,request_key) DO NOTHING""",
                     (pid, operation, key, signature, jid))
    if inserted.rowcount:
        return jid, True
    existing = s.one("SELECT signature,jid FROM job_requests WHERE pid=? AND operation=? AND request_key=?",
                     (pid, operation, key))
    if existing["signature"] != signature:
        raise HTTPException(409, "该请求标识已用于不同的参数")
    return existing["jid"], False


@app.post("/api/projects/{pid}/plan")
def initial(pid: str, body: PlanRequest, key: RequestKey = None):
    request = body.model_dump()
    opts = settings(request)
    with store.session(True) as s:
        p = project(s, pid)
        jid, new = reserve_job(s, pid, "plan", key, request)
        if not new:
            return {"job": jid}
        a = s.one("SELECT COUNT(*) AS total FROM assets WHERE pid=? AND kind='video' AND status='ready'", (pid,))
        pending = s.one("SELECT COUNT(*) AS total FROM assets WHERE pid=? AND status='indexing'", (pid,))
        if pending["total"]:
            raise HTTPException(409, "素材正在分析，请稍候")
        if not a["total"]:
            raise ValueError("请先上传一份视频")
        return {"job": store.enqueue(s, pid, "plan", {"parent": p["head"], "revision": p["revision"], "settings": opts,
                                                  "label": "自动初剪" if not p["head"] else "重新编排"}, jid)}


@app.post("/api/projects/{pid}/plan/{jid}/confirm")
def confirm_plan(pid: str, jid: str):
    with store.session(True) as s:
        p = project(s, pid)
        job = need(s.one("SELECT * FROM jobs WHERE pid=? AND id=? AND kind='plan'", (pid, jid)), "初剪任务")
        payload = job["payload"]
        if "approved_timeline" in payload:
            return {"job": jid}
        if job["status"] != "done" or not job["result"].get("needs_plan_confirmation"):
            raise HTTPException(409, "该任务没有待确认的初剪方案")
        if payload["revision"] != p["revision"]:
            raise HTTPException(409, "项目版本已更新，请重新生成初剪")
        approved = {**payload, "approved_timeline": job["result"]["proposal"]}
        updated = s.sql("""UPDATE jobs SET payload=?,status='queued',stage='等待渲染',result='{}',
                           percent=0,owner='',error='' WHERE id=? AND status='done' AND payload=?""",
                        (store.dump(approved), jid, store.dump(payload)))
        if not updated.rowcount:
            latest = s.one("SELECT payload FROM jobs WHERE id=?", (jid,))
            if "approved_timeline" not in latest["payload"]:
                raise HTTPException(409, "初剪任务状态已更新，请刷新")
        return {"job": jid}


@app.post("/api/projects/{pid}/edit")
def edit(pid: str, body: EditRequest):
    with store.session(True) as s:
        p = project(s, pid)
        v = version(s, pid, body.version)
        if v["id"] != p["head"] and (v["accepted"] or v["base_revision"] != p["revision"]):
            raise HTTPException(409, "请先恢复这个历史版本，再继续修改")
        return {"job": store.enqueue(s, pid, "edit", {"parent": v["id"], "revision": p["revision"],
                      "edit": body.model_dump(mode="json", exclude_none=True), "label": (body.instruction or "局部修改")[:75]})}


@app.get("/api/projects/{pid}/candidates")
def search(pid: str, q: str="", seconds: float=4):
    by_pid(pid)
    if not 0 < seconds <= 60:
        raise ValueError("时长无效")
    return candidates(read_assets(pid), q[:300], round(seconds * FPS))


class VersionAction(BaseModel):
    version: str
    revision: int


def set_head(pid, body, restore):
    with store.session(True) as s:
        p = project(s, pid)
        v = version(s, pid, body.version)
        if p["head"] == v["id"]:
            return {"head": v["id"], "revision": p["revision"]}
        if restore and not v["accepted"]:
            raise ValueError("请选择曾经采用的版本")
        if not restore and body.revision != v["base_revision"]:
            raise HTTPException(409, "这份草稿基于旧版，请在当前版本上重新修改")
        cur = s.sql("UPDATE projects SET head=?,revision=revision+1 WHERE id=? AND revision=?",
                  (v["id"], pid, body.revision))
        if not cur.rowcount:
            raise HTTPException(409, "项目已经更新，请刷新后重试")
        s.sql("UPDATE versions SET accepted=1 WHERE id=?", (v["id"],))
        return {"head": v["id"], "revision": body.revision + 1}


@app.post("/api/projects/{pid}/accept")
def accept(pid: str, body: VersionAction):
    return set_head(pid, body, False)


@app.post("/api/projects/{pid}/restore")
def restore(pid: str, body: VersionAction):
    return set_head(pid, body, True)


@app.post("/api/projects/{pid}/render")
def render_request(pid: str, body: RenderRequest, key: RequestKey = None):
    with store.session(True) as s:
        v = version(s, pid, body.version)
        profile = body.profile
        if profile == "export" and not v["accepted"]:
            raise HTTPException(409, "请先采用草稿，再导出高清成片")
        request = body.model_dump()
        jid, new = reserve_job(s, pid, "render", key, request)
        return {"job": store.enqueue(s, pid, "render", request, jid) if new else jid}


@app.get("/api/projects/{pid}/jobs/{jid}")
def job_status(pid: str, jid: str):
    with store.session() as s:
        return job_view(need(s.one("SELECT id,kind,status,stage,percent,result,error,created FROM jobs WHERE pid=? AND id=?",
                                   (pid, jid)), "任务"))


@app.post("/api/projects/{pid}/jobs/{jid}/retry")
def retry(pid: str, jid: str):
    with store.session(True) as s:
        j = need(s.one("SELECT * FROM jobs WHERE pid=? AND id=?", (pid, jid)), "任务")
        if j["status"] != "failed":
            raise HTTPException(409, "仅能重试失败的任务")
        s.sql("UPDATE jobs SET status='queued',stage='等待重试',error='',owner='',percent=0 WHERE id=?", (jid,))
        if j["kind"] == "index":
            s.sql("UPDATE assets SET status='indexing' WHERE id=?", (j["payload"]["asset"],))
    return {"job": jid}


@app.get("/media/{key:path}")
def media(key: str):
    if not re.fullmatch(r"(thumbs/[0-9a-f]{32}/\d+\.jpg|renders/[0-9a-f]{32}/[0-9a-f]{64}\.mp4)", key):
        raise HTTPException(404, "媒体文件不存在")
    try:
        return FileResponse(store.materialize(key), headers={"Cache-Control": "private, max-age=86400"})
    except FileNotFoundError:
        raise HTTPException(404, "媒体文件不存在")


@app.get("/api/projects/{pid}/jobs/{jid}/download")
def download(pid: str, jid: str):
    job = job_status(pid, jid)
    media = job["result"].get("media", {})
    if job["status"] != "done" or media.get("profile") != "export":
        raise HTTPException(409, "高清成片尚未就绪")
    p = by_pid(pid)
    filename = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", p["name"])[:65] + ".mp4"
    return FileResponse(store.materialize(media["key"]), media_type="video/mp4", filename=filename)


@app.get("/")
def home():
    return FileResponse(ASSETS / "static" / "index.html")


app.mount("/static", StaticFiles(directory=ASSETS / "static"), name="static")
app.mount("/demo-media", StaticFiles(directory=ASSETS / "demo"), name="demo-media")

