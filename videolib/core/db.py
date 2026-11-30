"""SQLite 存取层：建表、连接、常用查询。

数据库单文件，WAL 模式，扫描线程与 Web 线程共用同一连接池策略：
每个线程各自 connect，写操作走短事务。
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
THUMB_DIR = os.path.join(CACHE_DIR, "thumbs")
POSTER_DIR = os.path.join(CACHE_DIR, "posters")
DB_PATH = os.path.join(DATA_DIR, "library.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS folder (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  path        TEXT UNIQUE NOT NULL,
  label       TEXT,
  enabled     INTEGER DEFAULT 1,
  last_scan   TEXT,
  n_files     INTEGER DEFAULT 0,
  n_bytes     INTEGER DEFAULT 0,
  added_at    TEXT
);

CREATE TABLE IF NOT EXISTS video (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id   INTEGER NOT NULL,
  rel_path    TEXT,
  path        TEXT UNIQUE NOT NULL,
  name        TEXT,
  ext         TEXT,
  size        INTEGER DEFAULT 0,
  mtime       INTEGER DEFAULT 0,
  ctime       INTEGER DEFAULT 0,
  duration    REAL DEFAULT 0,
  width       INTEGER DEFAULT 0,
  height      INTEGER DEFAULT 0,
  fps         REAL DEFAULT 0,
  vcodec      TEXT,
  acodec      TEXT,
  vbitrate    INTEGER DEFAULT 0,
  abitrate    INTEGER DEFAULT 0,
  container   TEXT,
  has_sub     INTEGER DEFAULT 0,
  broken      INTEGER DEFAULT 0,
  code        TEXT,
  series_key  TEXT,
  part_no     INTEGER DEFAULT 1,
  version_tag TEXT,
  dir_tag     TEXT,
  parsed_title TEXT,
  thumb       TEXT,
  probe_src   TEXT,
  created_at  TEXT,
  updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_video_folder ON video(folder_id);
CREATE INDEX IF NOT EXISTS ix_video_code   ON video(code);
CREATE INDEX IF NOT EXISTS ix_video_series ON video(series_key);
CREATE INDEX IF NOT EXISTS ix_video_mtime  ON video(mtime);
CREATE INDEX IF NOT EXISTS ix_video_size   ON video(size);

CREATE TABLE IF NOT EXISTS meta (
  video_id    INTEGER PRIMARY KEY,
  title       TEXT,
  summary     TEXT,
  release_date TEXT,
  studio      TEXT,
  rating      REAL,
  cover       TEXT,
  cover_src   TEXT,
  source      TEXT,
  confidence  REAL DEFAULT 0,
  fetched_at  TEXT
);

CREATE TABLE IF NOT EXISTS actor (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  name   TEXT UNIQUE NOT NULL,
  kana   TEXT,
  alias  TEXT,
  avatar TEXT,
  height INTEGER DEFAULT 0,
  bust   INTEGER DEFAULT 0,
  waist  INTEGER DEFAULT 0,
  hip    INTEGER DEFAULT 0,
  cup    TEXT,
  bio    TEXT,
  rating INTEGER DEFAULT 0,
  fav    INTEGER DEFAULT 0,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS video_actor (
  video_id  INTEGER NOT NULL,
  actor_id  INTEGER NOT NULL,
  source    TEXT,
  confidence REAL DEFAULT 0,
  PRIMARY KEY (video_id, actor_id)
);
CREATE INDEX IF NOT EXISTS ix_va_actor ON video_actor(actor_id);

CREATE TABLE IF NOT EXISTS tag (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  kind TEXT DEFAULT 'auto'
);

CREATE TABLE IF NOT EXISTS video_tag (
  video_id INTEGER NOT NULL,
  tag_id   INTEGER NOT NULL,
  PRIMARY KEY (video_id, tag_id)
);

CREATE TABLE IF NOT EXISTS override (
  video_id INTEGER NOT NULL,
  field    TEXT NOT NULL,
  value    TEXT,
  updated_at TEXT,
  PRIMARY KEY (video_id, field)
);

CREATE TABLE IF NOT EXISTS scan_run (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id  INTEGER,
  mode       TEXT,
  status     TEXT DEFAULT 'running',
  total      INTEGER DEFAULT 0,
  processed  INTEGER DEFAULT 0,
  added      INTEGER DEFAULT 0,
  updated    INTEGER DEFAULT 0,
  skipped    INTEGER DEFAULT 0,
  failed     INTEGER DEFAULT 0,
  removed    INTEGER DEFAULT 0,
  message    TEXT,
  started_at TEXT,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS dup_group (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  reason   TEXT,
  key      TEXT,
  keep_id  INTEGER,
  wasted   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS dup_member (
  group_id INTEGER,
  video_id INTEGER,
  PRIMARY KEY (group_id, video_id)
);

CREATE TABLE IF NOT EXISTS subtitle (
  video_id    INTEGER NOT NULL,
  model       TEXT NOT NULL,
  src_lang    TEXT,
  n_cues      INTEGER DEFAULT 0,
  cues_json   TEXT,
  srt_path    TEXT,
  sidecar     TEXT,
  bilingual   INTEGER DEFAULT 1,
  created_at  TEXT,
  PRIMARY KEY (video_id, model)
);
CREATE INDEX IF NOT EXISTS ix_sub_video ON subtitle(video_id);

CREATE TABLE IF NOT EXISTS tr_cache (
  lang        TEXT,
  src         TEXT,
  dst         TEXT,
  PRIMARY KEY (lang, src)
);

-- 番号缓存：一个番号一条，跨文件共享。manual=1 表示人工编辑过，
-- 后续自动抓取只填空缺、不覆盖。
CREATE TABLE IF NOT EXISTS code_cache (
  code         TEXT PRIMARY KEY,
  title        TEXT,
  summary      TEXT,
  actresses    TEXT,
  studio       TEXT,
  tags         TEXT,
  release_date TEXT,
  cover        TEXT,
  source       TEXT,
  status       TEXT DEFAULT 'ok',
  manual       INTEGER DEFAULT 0,
  hits         INTEGER DEFAULT 0,
  rating       INTEGER DEFAULT 0,
  fav          INTEGER DEFAULT 0,
  fetched_at   TEXT,
  updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_cc_updated ON code_cache(updated_at);
CREATE INDEX IF NOT EXISTS ix_cc_source  ON code_cache(source);

CREATE TABLE IF NOT EXISTS enrich_run (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  status     TEXT DEFAULT 'running',
  scope      TEXT,
  total      INTEGER DEFAULT 0,
  processed  INTEGER DEFAULT 0,
  hit        INTEGER DEFAULT 0,
  failed     INTEGER DEFAULT 0,
  started_at TEXT,
  finished_at TEXT
);
"""

_local = threading.local()


def ensure_dirs() -> None:
    for d in (DATA_DIR, CACHE_DIR, THUMB_DIR, POSTER_DIR):
        os.makedirs(d, exist_ok=True)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(path: str | None = None) -> sqlite3.Connection:
    ensure_dirs()
    con = sqlite3.connect(path or DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def get() -> sqlite3.Connection:
    """线程内复用连接。"""
    con = getattr(_local, "con", None)
    if con is None:
        con = connect()
        init(con)
        _local.con = con
    return con


def init(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    # 旧库补列：scan_run.removed（扫描时从库中清掉的失效记录数）
    cols = {r[1] for r in con.execute("PRAGMA table_info(scan_run)")}
    if "removed" not in cols:
        con.execute("ALTER TABLE scan_run ADD COLUMN removed INTEGER DEFAULT 0")
    # 旧库补列：actor 身材字段与照片
    acols = {r[1] for r in con.execute("PRAGMA table_info(actor)")}
    _actor_mig = (
        ("height", "INTEGER DEFAULT 0"), ("bust", "INTEGER DEFAULT 0"),
        ("waist", "INTEGER DEFAULT 0"), ("hip", "INTEGER DEFAULT 0"),
        ("cup", "TEXT"), ("bio", "TEXT"), ("rating", "INTEGER DEFAULT 0"),
        ("fav", "INTEGER DEFAULT 0"), ("updated_at", "TEXT"),
    )
    for name, decl in _actor_mig:
        if name not in acols:
            con.execute(f"ALTER TABLE actor ADD COLUMN {name} {decl}")
    # 旧库补列：番号缓存 评分/喜欢
    ccols = {r[1] for r in con.execute("PRAGMA table_info(code_cache)")}
    for name, decl in (("rating", "INTEGER DEFAULT 0"), ("fav", "INTEGER DEFAULT 0")):
        if name not in ccols:
            con.execute(f"ALTER TABLE code_cache ADD COLUMN {name} {decl}")
    con.commit()


def reset_db(path: str | None = None) -> None:
    p = path or DB_PATH
    for suffix in ("", "-wal", "-shm"):
        f = p + suffix
        if os.path.exists(f):
            os.remove(f)
    con = connect(p)
    init(con)
    con.close()
