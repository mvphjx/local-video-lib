"""目录扫描器：遍历 → 增量判定 → 探测/抽帧 → 入库。

单写线程（主线程）+ 多工作线程（探测、抽帧），避免 SQLite 并发写。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db, parser, probe

VIDEO_EXT = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m4v", ".rmvb",
    ".flv", ".webm", ".mpg", ".mpeg", ".m2ts", ".3gp", ".asf", ".vob",
}

SKIP_DIRS = {
    "$recycle.bin", "system volume information", ".workbuddy", ".git",
    "node_modules", "__pycache__", ".trash", "$windows.~ws", "recycler",
}

STATE = {
    "running": False,
    "run_id": 0,
    "phase": "idle",
    "total": 0,
    "done": 0,
    "added": 0,
    "updated": 0,
    "skipped": 0,
    "failed": 0,
    "removed": 0,
    "current": "",
    "started_at": 0.0,
    "elapsed": 0.0,
    "error": "",
}
_lock = threading.Lock()


def _thumb_path(path: str) -> str:
    h = hashlib.md5(path.lower().encode("utf-8", "replace")).hexdigest()
    return os.path.join("thumbs", h[:2], h + ".jpg")


def _path_key(path: str) -> str:
    """路径比较键：Windows 下忽略大小写差异，避免改名后重复入库。"""
    return os.path.normcase(os.path.abspath(path))


def add_folder(con: sqlite3.Connection, path: str, label: str | None = None) -> int:
    path = os.path.abspath(path).rstrip("\\/")
    label = label or os.path.basename(path) or path
    con.execute(
        "INSERT INTO folder(path,label,enabled,added_at) VALUES(?,?,1,?) "
        "ON CONFLICT(path) DO UPDATE SET enabled=1, label=excluded.label",
        (path, label, db.now()),
    )
    con.commit()
    return con.execute("SELECT id FROM folder WHERE path=?", (path,)).fetchone()["id"]


def walk(root: str):
    """产出 (相对路径, 绝对路径, 大小, mtime)。"""
    root = os.path.abspath(root)
    stack = [(root, "")]
    while stack:
        cur, rel = stack.pop()
        try:
            it = os.scandir(probe.longpath(cur))
        except (OSError, PermissionError):
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() in SKIP_DIRS or e.name.startswith("."):
                            continue
                        stack.append((e.path, f"{rel}/{e.name}" if rel else e.name))
                    elif e.is_file(follow_symlinks=False):
                        if os.path.splitext(e.name)[1].lower() in VIDEO_EXT:
                            st = e.stat()
                            yield (f"{rel}/{e.name}" if rel else e.name, e.path,
                                   st.st_size, int(st.st_mtime))
                except OSError:
                    continue


def _set_state(**kw):
    with _lock:
        STATE.update(kw)


def snapshot() -> dict:
    with _lock:
        s = dict(STATE)
    if s["running"] and s["started_at"]:
        s["elapsed"] = round(time.time() - s["started_at"], 1)
    return s


def _work(item, make_thumbs: bool, thumb_root: str):
    rel, path, size, mtime = item
    info = probe.probe(path)
    thumb_rel = ""
    if make_thumbs and info["duration"]:
        tp = _thumb_path(path)
        abs_tp = os.path.join(thumb_root, tp)
        if not (os.path.exists(abs_tp) and os.path.getsize(abs_tp) > 512):
            if probe.make_thumb(path, abs_tp, info["duration"]):
                thumb_rel = tp.replace("\\", "/")
        else:
            thumb_rel = tp.replace("\\", "/")
    return rel, path, size, mtime, info, thumb_rel


def scan(folder_ids: list[int] | None = None, make_thumbs: bool = True,
         workers: int = 6, mode: str = "incremental",
         sync_delete: bool = True) -> dict:
    """执行扫描。阻塞直到完成，进度写 STATE / scan_run。

    sync_delete=True 时，扫描完每个目录后把磁盘上已不存在的文件记录从库里清掉。
    """
    con = db.get()
    _set_state(running=True, phase="enumerate", total=0, done=0, added=0,
               updated=0, skipped=0, failed=0, removed=0, current="", error="",
               started_at=time.time(), elapsed=0)

    sql = "SELECT * FROM folder WHERE enabled=1"
    params: tuple = ()
    if folder_ids:
        sql += " AND id IN (%s)" % ",".join("?" * len(folder_ids))
        params = tuple(folder_ids)
    folders = con.execute(sql, params).fetchall()

    now = db.now()
    run_ids = {}
    for f in folders:
        cur = con.execute(
            "INSERT INTO scan_run(folder_id,mode,status,started_at) VALUES(?,?,?,?)",
            (f["id"], mode, "running", now))
        run_ids[f["id"]] = cur.lastrowid
    con.commit()
    _set_state(run_id=next(iter(run_ids.values()), 0))

    try:
        removed_total = 0
        for f in folders:
            removed_total += _scan_one(con, f, run_ids[f["id"]], make_thumbs,
                                       workers, mode, sync_delete) or 0
            _set_state(removed=removed_total)
        _set_state(running=False, phase="done")
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _set_state(running=False, phase="error", error=str(e))
        for rid in run_ids.values():
            con.execute("UPDATE scan_run SET status='error', message=?, finished_at=? WHERE id=?",
                        (str(e)[:300], db.now(), rid))
        con.commit()
        raise
    return snapshot()


def _scan_one(con, folder, run_id, make_thumbs, workers, mode, sync_delete=True):
    root = folder["path"]
    if not os.path.isdir(root):
        con.execute("UPDATE scan_run SET status='error', message='目录不存在', finished_at=? WHERE id=?",
                    (db.now(), run_id))
        con.commit()
        return 0

    _set_state(phase="enumerate", current=root)
    root_tag = parser.dir_tag(os.path.basename(root) + "/_")
    if root_tag == "其他":
        root_tag = ""
    existing = {}
    own_rows = []  # 本目录名下的库记录，用于扫描后同步删除
    for r in con.execute("SELECT id,folder_id,path,size,mtime FROM video"):
        key = _path_key(r["path"])
        existing[key] = (r["id"], r["size"], r["mtime"])
        if r["folder_id"] == folder["id"]:
            own_rows.append((r["id"], r["path"], key))

    todo = []
    found = set()
    total = 0
    for rel, path, size, mtime in walk(root):
        total += 1
        key = _path_key(path)
        found.add(key)
        old = existing.get(key)
        if old and mode != "full" and old[1] == size and old[2] == mtime:
            continue
        todo.append((rel, path, size, mtime))
    skipped = total - len(todo)

    _set_state(phase="probe", total=total, skipped=skipped)
    con.execute("UPDATE scan_run SET total=?, skipped=? WHERE id=?", (total, skipped, run_id))
    con.commit()

    added = updated = failed = 0
    done = 0
    thumb_root = db.CACHE_DIR
    t0 = time.time()

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_work, it, make_thumbs, thumb_root): it for it in todo}
        for fut in as_completed(futs):
            rel, path, size, mtime, info, thumb_rel = fut.result()
            done += 1
            if info["probe_src"] == "none":
                failed += 1
            p = parser.parse(os.path.basename(path), rel)
            if not p["dir_tag"]:
                p["dir_tag"] = root_tag
            vals = (
                folder["id"], rel.replace("\\", "/"), path, os.path.basename(path),
                os.path.splitext(path)[1].lstrip(".").lower(),
                size, mtime, int(os.path.getctime(path)) if os.path.exists(path) else 0,
                info["duration"], info["width"], info["height"], info["fps"],
                info["vcodec"], info["acodec"], info["vbitrate"], info["abitrate"],
                info["container"], info["has_sub"],
                0 if info["probe_src"] != "none" else 1,
                p["code"], p["series_key"], p["part_no"], p["version_tag"],
                p["dir_tag"], p["parsed_title"], thumb_rel, info["probe_src"],
                db.now(), db.now(),
            )
            old = existing.get(_path_key(path))
            if old:
                con.execute("""UPDATE video SET folder_id=?,rel_path=?,path=?,name=?,ext=?,
                    size=?,mtime=?,ctime=?,duration=?,width=?,height=?,fps=?,vcodec=?,acodec=?,
                    vbitrate=?,abitrate=?,container=?,has_sub=?,broken=?,code=?,series_key=?,
                    part_no=?,version_tag=?,dir_tag=?,parsed_title=?,thumb=?,probe_src=?,
                    updated_at=? WHERE id=?""", vals[:-2] + (db.now(), old[0]))
                updated += 1
                vid = old[0]
            else:
                cur = con.execute("""INSERT INTO video(folder_id,rel_path,path,name,ext,
                    size,mtime,ctime,duration,width,height,fps,vcodec,acodec,vbitrate,abitrate,
                    container,has_sub,broken,code,series_key,part_no,version_tag,dir_tag,
                    parsed_title,thumb,probe_src,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", vals)
                vid = cur.lastrowid
                added += 1
            if p["tags"]:
                for t in p["tags"]:
                    con.execute("INSERT OR IGNORE INTO tag(name,kind) VALUES(?, 'auto')", (t,))
                    tid = con.execute("SELECT id FROM tag WHERE name=?", (t,)).fetchone()["id"]
                    con.execute("INSERT OR IGNORE INTO video_tag(video_id,tag_id) VALUES(?,?)",
                                (vid, tid))

            if done % 20 == 0:
                con.commit()
                _set_state(done=done, added=added, updated=updated, failed=failed,
                           removed=0, current=os.path.basename(path),
                           elapsed=round(time.time() - t0, 1))
                con.execute("UPDATE scan_run SET processed=?,added=?,updated=?,failed=? WHERE id=?",
                            (done, added, updated, failed, run_id))
                con.commit()
                sys.stdout.write(f"\r  扫描中 {done}/{len(todo)}  新增{added} 更新{updated}")
                sys.stdout.flush()

    con.commit()

    # 同步删除：清掉磁盘上已经不存在的记录（只处理当前扫描的目录）
    removed = 0
    if sync_delete:
        for vid, path, key in own_rows:
            if key in found:
                continue
            # 二次确认：遍历可能因权限/短时故障漏掉子目录，文件还在就不能删
            try:
                if os.path.exists(probe.longpath(path)):
                    continue
            except OSError:
                continue
            for table in ("meta", "video_actor", "video_tag", "override", "subtitle"):
                con.execute(f"DELETE FROM {table} WHERE video_id=?", (vid,))
            con.execute("DELETE FROM dup_member WHERE video_id=?", (vid,))
            con.execute("DELETE FROM video WHERE id=?", (vid,))
            removed += 1
        if removed:
            con.execute("DELETE FROM dup_group WHERE id NOT IN (SELECT group_id FROM dup_member)")
        con.commit()

    con.execute("UPDATE scan_run SET processed=?,added=?,updated=?,failed=?,removed=?,"
                "status='done',finished_at=? WHERE id=?",
                (done, added, updated, failed, removed, db.now(), run_id))
    cnt = con.execute("SELECT COUNT(*),COALESCE(SUM(size),0) FROM video WHERE folder_id=?",
                      (folder["id"],)).fetchone()
    con.execute("UPDATE folder SET last_scan=?, n_files=?, n_bytes=? WHERE id=?",
                (db.now(), cnt[0], cnt[1], folder["id"]))
    con.commit()
    _set_state(done=done, added=added, updated=updated, failed=failed,
               removed=removed, elapsed=round(time.time() - t0, 1))
    print(f"\r  完成 {folder['label']}: 共 {total}，处理 {done}，新增 {added}，更新 {updated}，"
          f"跳过 {skipped}，移除失效 {removed}")
    return removed


def stats_quick() -> dict:
    con = db.get()
    r = con.execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) b, COALESCE(SUM(duration),0) d FROM video").fetchone()
    return {"files": r["n"], "bytes": r["b"], "seconds": r["d"]}
