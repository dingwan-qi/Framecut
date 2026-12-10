import contextlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from .config import DATA, DB_URL, MEDIA

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS projects (
       id TEXT PRIMARY KEY, name TEXT NOT NULL, head TEXT, revision INTEGER NOT NULL DEFAULT 0,
       created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS assets (
       id TEXT PRIMARY KEY, pid TEXT NOT NULL REFERENCES projects(id), name TEXT NOT NULL,
       kind TEXT NOT NULL, blob TEXT NOT NULL, digest TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
       status TEXT NOT NULL, info TEXT NOT NULL DEFAULT '{}', analysis TEXT NOT NULL DEFAULT '{}',
       cues TEXT NOT NULL DEFAULT '[]', created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS versions (
       id TEXT PRIMARY KEY, pid TEXT NOT NULL REFERENCES projects(id), parent TEXT,
       base_revision INTEGER NOT NULL, label TEXT NOT NULL, timeline TEXT NOT NULL,
       scope TEXT NOT NULL, accepted INTEGER NOT NULL DEFAULT 0, created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS jobs (
       id TEXT PRIMARY KEY, pid TEXT NOT NULL REFERENCES projects(id), kind TEXT NOT NULL,
       payload TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL, percent INTEGER NOT NULL,
       result TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '',
       heartbeat DOUBLE PRECISION NOT NULL, created DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS job_requests (
       pid TEXT NOT NULL REFERENCES projects(id), operation TEXT NOT NULL, request_key TEXT NOT NULL,
       signature TEXT NOT NULL, jid TEXT NOT NULL,
       PRIMARY KEY (pid, operation, request_key))""",
    "CREATE INDEX IF NOT EXISTS job_poll ON jobs(status, created)",
    "CREATE INDEX IF NOT EXISTS project_assets ON assets(pid, created)",
    "CREATE INDEX IF NOT EXISTS project_versions ON versions(pid, created)",
)
JSON_COLS = {"info", "analysis", "cues", "timeline", "scope", "payload", "result"}


def uid():
    return uuid.uuid4().hex


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Session:
    def __init__(self, conn):
        self.conn = conn

    def sql(self, query, args=()):
        if DB_URL:
            query = query.replace("?", "%s")
        return self.conn.execute(query, tuple(args))

    def rows(self, query, args=()):
        output = []
        for row in self.sql(query, args).fetchall():
            data = dict(row)
            for k in JSON_COLS.intersection(data):
                data[k] = json.loads(data[k])
            output.append(data)
        return output

    def one(self, query, args=()):
        return next(iter(self.rows(query, args)), None)


@contextlib.contextmanager
def session(write=False):
    if DB_URL:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(DB_URL, row_factory=dict_row)
    else:
        conn = sqlite3.connect(DATA / "studio.sqlite", timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if write:
            conn.execute("BEGIN IMMEDIATE")
    try:
        yield Session(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init():
    if not DB_URL:
        with contextlib.closing(sqlite3.connect(DATA / "studio.sqlite")) as c:
            c.execute("PRAGMA journal_mode=WAL")
    with session(True) as s:
        for statement in SCHEMA:
            s.sql(statement)


def enqueue(s, pid, kind, payload, jid=None):
    jid = jid or uid()
    now = time.time()
    s.sql("INSERT INTO jobs(id,pid,kind,payload,status,stage,percent,heartbeat,created) VALUES(?,?,?,?,?,?,?,?,?)",
          (jid, pid, kind, dump(payload), "queued", "等待处理", 0, now, now))
    return jid


def safe_path(key):
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", key) or any(x in ("", ".", "..") for x in key.split("/")):
        raise ValueError("无效的媒体路径")
    path = MEDIA / key
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def s3_client():
    import boto3
    return boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT") or None)


def materialize(key):
    path = safe_path(key)
    bucket = os.getenv("S3_BUCKET")
    if not path.exists() and bucket:
        temp = path.with_name(uid() + ".download")
        try:
            s3_client().download_file(bucket, key, str(temp))
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    if not path.exists():
        raise FileNotFoundError("媒体文件不存在")
    return path


def publish(key, source):
    path = safe_path(key)
    if os.getenv("S3_BUCKET"):
        s3_client().upload_file(str(source), os.environ["S3_BUCKET"], key)
    if Path(source) != path:
        tmp = path.with_name(uid() + ".part")
        try:
            shutil.copyfile(source, tmp)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return path

