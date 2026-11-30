"""本地 Web 服务：stdlib ThreadingHTTPServer，零依赖。

API 全部 JSON，静态资源位于 web/。
"""
from __future__ import annotations

import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import db, scanner

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")

_stats_cache: dict = {"ts": 0.0, "data": None}
_cache_lock = threading.Lock()

RES_SQL = """CASE
  WHEN width=0 OR height=0 THEN '未知'
  WHEN (CASE WHEN width<height THEN width ELSE height END)>=2000 THEN '4K'
  WHEN (CASE WHEN width<height THEN width ELSE height END)>=1000 THEN '1080P'
  WHEN (CASE WHEN width<height THEN width ELSE height END)>=700 THEN '720P'
  WHEN (CASE WHEN width<height THEN width ELSE height END)>=480 THEN '480P'
  ELSE '低清' END"""

RES_ORDER = {"4K": 0, "1080P": 1, "720P": 2, "480P": 3, "低清": 4, "未知": 5}


def sub_running_id() -> int:
    """当前正在生成字幕的视频 id；没有任务时为 0。"""
    try:
        from core import subtitle
        st = subtitle.snapshot()
        return int(st.get("video_id") or 0) if st.get("running") else 0
    except Exception:  # noqa: BLE001  模型/依赖缺失时不影响列表
        return 0


def row_video(r) -> dict:
    keys = r.keys()
    res = btn = 0
    if r["width"] and r["height"]:
        res = min(r["width"], r["height"])
    if res >= 2000:
        label = "4K"
    elif res >= 1000:
        label = "1080P"
    elif res >= 700:
        label = "720P"
    elif res >= 480:
        label = "480P"
    elif res:
        label = "低清"
    else:
        label = "未知"
    return {
        "id": r["id"],
        "code": r["code"] or "",
        "title": r["parsed_title"] or r["name"],
        "name": r["name"],
        "path": r["path"],
        "rel": r["rel_path"],
        "size": r["size"],
        "duration": r["duration"],
        "width": r["width"],
        "height": r["height"],
        "res": label,
        "vcodec": r["vcodec"] or "",
        "acodec": r["acodec"] or "",
        "fps": r["fps"],
        "bitrate": r["vbitrate"],
        "sub": r["has_sub"],
        "dir": r["dir_tag"] or "",
        "version": r["version_tag"] or "",
        "part": r["part_no"],
        "thumb": bool(r["thumb"]),
        "mtime": r["mtime"],
        "broken": r["broken"],
        "series": r["series_key"] or "",
        "actors": [],
        "tags": [],
        "has_meta": bool(r["meta_title"]) if "meta_title" in keys else False,
        "sub_ai": bool(r["sub_ai"]) if "sub_ai" in keys else False,
        "cached": bool(r["cached"]) if "cached" in keys else False,
    }


class Api:
    def __init__(self):
        # 连接按线程取：BaseHTTPRequestHandler 每个请求一个线程，
        # 共用同一个 sqlite3.Connection 会撞出 "bad parameter or other API misuse"
        self._con = None

    @property
    def con(self):
        return db.get()

    # ---------------------------------------------------------------- 列表
    def videos(self, q: dict) -> dict:
        con = self.con
        where, args = ["1=1"], []

        kw = (q.get("q") or [""])[0].strip()
        if kw:
            like = f"%{kw}%"
            where.append("""(v.name LIKE ? OR v.code LIKE ? OR v.parsed_title LIKE ?
                OR v.path LIKE ? OR EXISTS(SELECT 1 FROM video_actor va JOIN actor a
                ON a.id=va.actor_id WHERE va.video_id=v.id AND a.name LIKE ?))""")
            args += [like, like, like, like, like]

        folder = q.get("folder", [""])[0]
        if folder and folder.isdigit():
            where.append("v.folder_id=?")
            args.append(int(folder))

        d = q.get("dir", [""])[0]
        if d:
            where.append("v.dir_tag=?")
            args.append(d)

        actor = q.get("actor", [""])[0]
        if actor:
            where.append("""EXISTS(SELECT 1 FROM video_actor va JOIN actor a ON a.id=va.actor_id
                WHERE va.video_id=v.id AND a.name=?)""")
            args.append(actor)

        tag = q.get("tag", [""])[0]
        if tag:
            where.append("""EXISTS(SELECT 1 FROM video_tag vt JOIN tag t ON t.id=vt.tag_id
                WHERE vt.video_id=v.id AND t.name=?)""")
            args.append(tag)

        res = q.get("res", [""])[0]
        if res:
            where.append(f"({RES_SQL})=?")
            args.append(res)

        sub_ai = q.get("sub_ai", [""])[0]
        if sub_ai == "1":
            where.append("EXISTS(SELECT 1 FROM subtitle s WHERE s.video_id=v.id)")
        elif sub_ai == "0":
            where.append("NOT EXISTS(SELECT 1 FROM subtitle s WHERE s.video_id=v.id)")

        sub_state = q.get("sub_state", [""])[0]
        if sub_state == "running":
            rid = sub_running_id()
            if rid:
                where.append("v.id=?")
                args.append(rid)
            else:
                where.append("1=0")
        elif sub_state == "done":
            where.append("EXISTS(SELECT 1 FROM subtitle s WHERE s.video_id=v.id)")
        elif sub_state == "none":
            where.append("NOT EXISTS(SELECT 1 FROM subtitle s WHERE s.video_id=v.id)")

        if q.get("sub", [""])[0] == "1":
            where.append("v.has_sub=1")
        if q.get("sub", [""])[0] == "0":
            where.append("v.has_sub=0")
        if q.get("code", [""])[0] == "1":
            where.append("v.code IS NOT NULL AND v.code<>''")
        if q.get("code", [""])[0] == "0":
            where.append("(v.code IS NULL OR v.code='')")
        if q.get("thumb", [""])[0] == "1":
            where.append("v.thumb IS NOT NULL AND v.thumb<>''")
        if q.get("thumb", [""])[0] == "0":
            where.append("(v.thumb IS NULL OR v.thumb='')")
        if q.get("broken", [""])[0] == "1":
            where.append("v.broken=1")
        if q.get("series", [""])[0]:
            where.append("v.series_key IN (SELECT series_key FROM video WHERE series_key<>'' "
                         "GROUP BY series_key HAVING COUNT(*)>1)")
        cached = q.get("cached", [""])[0]
        if cached == "1":
            where.append("EXISTS(SELECT 1 FROM code_cache cc "
                         "WHERE cc.code=v.code AND cc.status='ok')")
        elif cached == "0":
            where.append("v.code IS NOT NULL AND v.code<>'' AND "
                         "NOT EXISTS(SELECT 1 FROM code_cache cc "
                         "WHERE cc.code=v.code AND cc.status='ok')")
        if q.get("year", [""])[0].isdigit():
            where.append("CAST(strftime('%Y', v.mtime, 'unixepoch','localtime') AS INTEGER)=?")
            args.append(int(q["year"][0]))
        for key, col, op in (("min_size", "v.size", ">="), ("max_size", "v.size", "<="),
                             ("min_dur", "v.duration", ">="), ("max_dur", "v.duration", "<=")):
            val = q.get(key, [""])[0]
            if val:
                try:
                    where.append(f"{col}{op}?")
                    args.append(float(val))
                except ValueError:
                    pass

        sort = q.get("sort", ["mtime"])[0]
        order = "DESC" if q.get("order", ["desc"])[0] != "asc" else "ASC"
        sort_map = {
            "mtime": "v.mtime", "size": "v.size", "duration": "v.duration",
            "code": "v.code", "name": "v.name", "resolution": "v.width*v.height",
            "id": "v.id",
        }
        sortcol = sort_map.get(sort, "v.mtime")

        try:
            page = max(1, int(q.get("page", ["1"])[0]))
            size = min(300, max(1, int(q.get("size", ["48"])[0])))
        except ValueError:
            page, size = 1, 48

        where_sql = " AND ".join(where)
        total = con.execute(f"SELECT COUNT(*) FROM video v WHERE {where_sql}", args).fetchone()[0]
        rows = con.execute(
            f"""SELECT v.*, m.title AS meta_title,
                       EXISTS(SELECT 1 FROM subtitle s WHERE s.video_id=v.id) AS sub_ai,
                       EXISTS(SELECT 1 FROM code_cache cc WHERE cc.code=v.code AND cc.status='ok') AS cached
                FROM video v LEFT JOIN meta m ON m.video_id=v.id
                WHERE {where_sql} ORDER BY {sortcol} {order}, v.id DESC
                LIMIT ? OFFSET ?""", args + [size, (page - 1) * size]).fetchall()

        items = [row_video(r) for r in rows]
        run_id = sub_running_id()
        for it in items:
            it["sub_state"] = ("running" if it["id"] == run_id
                               else "done" if it["sub_ai"] else "")
        if items:
            ids = [i["id"] for i in items]
            ph = ",".join("?" * len(ids))
            for r in con.execute(
                    f"""SELECT va.video_id, a.name FROM video_actor va JOIN actor a ON a.id=va.actor_id
                        WHERE va.video_id IN ({ph}) ORDER BY a.name""", ids):
                for it in items:
                    if it["id"] == r[0]:
                        it["actors"].append(r[1])
                        break
            for r in con.execute(
                    f"""SELECT vt.video_id, t.name FROM video_tag vt JOIN tag t ON t.id=vt.tag_id
                        WHERE vt.video_id IN ({ph})""", ids):
                for it in items:
                    if it["id"] == r[0]:
                        it["tags"].append(r[1])
                        break
        return {"total": total, "page": page, "size": size, "items": items}

    # ---------------------------------------------------------------- 详情
    def video(self, vid: int) -> dict:
        con = self.con
        r = con.execute("""SELECT v.*, m.title meta_title, m.summary meta_summary,
                           m.release_date, m.studio, m.rating, m.cover, m.source meta_source
                           FROM video v LEFT JOIN meta m ON m.video_id=v.id WHERE v.id=?""",
                        (vid,)).fetchone()
        if not r:
            return {"error": "not found"}
        d = row_video(r)
        d.update({
            "meta_title": r["meta_title"] or "",
            "summary": r["meta_summary"] or "",
            "release_date": r["release_date"] or "",
            "studio": r["studio"] or "",
            "rating": r["rating"] or 0,
            "cover": r["cover"] or "",
            "meta_source": r["meta_source"] or "",
            "abitrate": r["abitrate"],
            "container": r["container"],
            "ctime": r["ctime"],
        })
        d["tags"] = [x[0] for x in con.execute(
            "SELECT t.name FROM video_tag vt JOIN tag t ON t.id=vt.tag_id WHERE vt.video_id=?", (vid,))]
        d["actors"] = [x[0] for x in con.execute(
            "SELECT a.name FROM video_actor va JOIN actor a ON a.id=va.actor_id WHERE va.video_id=?",
            (vid,))]
        d["actor_ids"] = [x[0] for x in con.execute(
            "SELECT a.id FROM video_actor va JOIN actor a ON a.id=va.actor_id WHERE va.video_id=?",
            (vid,))]
        d["siblings"] = [dict(x) for x in con.execute(
            """SELECT id, name, size, duration, part_no, version_tag FROM video
               WHERE series_key=? AND series_key<>'' AND id<>? ORDER BY part_no, id""",
            (r["series_key"] or "", vid))]
        d["overrides"] = {x[0]: x[1] for x in con.execute(
            "SELECT field, value FROM override WHERE video_id=?", (vid,))}
        if d["code"]:
            from core import codecache as cc
            e = cc.get(con, d["code"])
            if e:
                e["has_cover"] = bool(cc.cover_path(e))
            d["code_cache"] = e
        else:
            d["code_cache"] = None
        sub = con.execute("""SELECT model, src_lang, n_cues, srt_path, sidecar, created_at
                             FROM subtitle WHERE video_id=?
                             ORDER BY created_at DESC LIMIT 1""", (vid,)).fetchone()
        if sub:
            d["subtitle"] = dict(sub) | {
                "exists": bool(sub["srt_path"]) and os.path.exists(sub["srt_path"])}
        else:
            d["subtitle"] = None
        return d

    def patch(self, vid: int, body: dict) -> dict:
        con = self.con
        allowed = {"title", "actors", "summary", "code", "tags", "dir_tag"}
        for k, val in body.items():
            if k not in allowed:
                continue
            con.execute("INSERT INTO override(video_id,field,value,updated_at) VALUES(?,?,?,?) "
                        "ON CONFLICT(video_id,field) DO UPDATE SET value=excluded.value, "
                        "updated_at=excluded.updated_at",
                        (vid, k, json.dumps(val, ensure_ascii=False) if not isinstance(val, str) else val,
                         db.now()))
            if k == "title":
                con.execute("UPDATE video SET parsed_title=? WHERE id=?", (val, vid))
            elif k == "code":
                con.execute("UPDATE video SET code=? WHERE id=?", (val, vid))
            elif k == "actors":
                con.execute("DELETE FROM video_actor WHERE video_id=?", (vid,))
                names = val if isinstance(val, list) else re.split(r"[/,、\s]+", str(val))
                for nm in names:
                    nm = nm.strip()
                    if not nm:
                        continue
                    con.execute("INSERT OR IGNORE INTO actor(name) VALUES(?)", (nm,))
                    aid = con.execute("SELECT id FROM actor WHERE name=?", (nm,)).fetchone()[0]
                    con.execute("INSERT OR IGNORE INTO video_actor(video_id,actor_id,source,confidence) "
                                "VALUES(?,?, 'manual', 1)", (vid, aid))
            elif k == "tags":
                con.execute("DELETE FROM video_tag WHERE video_id=?", (vid,))
                names = val if isinstance(val, list) else re.split(r"[/,、]+", str(val))
                for nm in names:
                    nm = nm.strip()
                    if not nm:
                        continue
                    con.execute("INSERT OR IGNORE INTO tag(name,kind) VALUES(?,'manual')", (nm,))
                    tid = con.execute("SELECT id FROM tag WHERE name=?", (nm,)).fetchone()[0]
                    con.execute("INSERT OR IGNORE INTO video_tag(video_id,tag_id) VALUES(?,?)", (vid, tid))
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return self.video(vid)

    # ---------------------------------------------------------------- 番号缓存
    def codes(self, q: dict) -> dict:
        from core import codecache as cc
        con = self.con
        cc.ensure_migrated(con)
        try:
            page = max(1, int(q.get("page", ["1"])[0]))
            size = min(200, max(1, int(q.get("size", ["50"])[0])))
        except ValueError:
            page, size = 1, 50
        d = cc.list_codes(con, q=(q.get("q") or [""])[0].strip(),
                          status=(q.get("status") or [""])[0],
                          manual=(q.get("manual") or [""])[0],
                          fav=(q.get("fav") or [""])[0],
                          rated=(q.get("rated") or [""])[0],
                          sort=(q.get("sort") or ["updated"])[0],
                          page=page, size=size)
        d["stats"] = cc.stats(con)
        return d

    def code_get(self, code: str) -> dict:
        from core import codecache as cc
        con = self.con
        e = cc.get(con, code) or {"code": cc.norm(code), "actresses": [], "tags": [],
                                  "status": "", "source": "", "manual": False,
                                  "title": "", "summary": "", "studio": "",
                                  "release_date": "", "cover": "", "hits": 0,
                                  "updated_at": "", "fetched_at": "", "empty": True}
        e["videos"] = [dict(r) for r in con.execute(
            """SELECT id, name, size, duration, part_no FROM video WHERE code=?
               ORDER BY part_no, id""", (e["code"],))]
        e["has_cover"] = bool(cc.cover_path(e))
        return e

    def code_save(self, code: str, body: dict) -> dict:
        from core import codecache as cc
        con = self.con
        cur = cc.get(con, code) or {}
        merged = {k: body[k] if k in body else cur.get(k) for k in cc.FIELDS}
        if "cover" in body:
            raw = (body.get("cover") or "").strip()
            merged["cover"] = cc.store_cover(code, raw) if raw else ""
        e = cc.put(con, code, merged, source="manual", manual=True, status="ok")
        applied = cc.apply_to_videos(con, code) if body.get("apply", True) else 0
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "entry": cc.get(con, code) or e, "applied": applied}

    def code_delete(self, code: str) -> dict:
        from core import codecache as cc
        ok = cc.delete(self.con, code)
        self.con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": ok}

    def code_fetch(self, code: str) -> dict:
        from core import codecache as cc, enrich
        con = self.con
        cur = cc.get(con, code)
        if cur and cur["manual"]:
            return {"ok": False, "error": "该番号是人工维护的，自动抓取不会覆盖；如需重置请先删除缓存"}
        data = enrich.via_javcode(cc.norm(code))
        if not data:
            cc.mark_miss(con, code, "javcode")
            con.commit()
            return {"ok": False, "error": "三个源都没查到（自动补全会记 7 天内不再重试，手动抓取仍可再试）"}
        e = cc.put(con, code, data, source=data.get("source") or "javcode")
        applied = cc.apply_to_videos(con, code)
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "entry": cc.get(con, code) or e, "applied": applied}

    def code_apply(self, code: str) -> dict:
        from core import codecache as cc
        n = cc.apply_to_videos(self.con, code)
        self.con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "applied": n}

    def code_rate(self, code: str, body: dict) -> dict:
        from core import codecache as cc
        rating = body.get("rating")
        fav = body.get("fav")
        if rating is not None:
            cc.set_rating(self.con, code, rating)
        if fav is not None:
            cc.set_fav(self.con, code, fav)
        self.con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "entry": cc.get(self.con, code)}

    def actor_rate(self, aid: int, body: dict) -> dict:
        con = self.con
        if not con.execute("SELECT 1 FROM actor WHERE id=?", (aid,)).fetchone():
            return {"error": "not found"}
        rating = body.get("rating")
        fav = body.get("fav")
        sets, args = [], []
        if rating is not None:
            sets.append("rating=?")
            args.append(max(0, min(5, int(rating or 0))))
        if fav is not None:
            sets.append("fav=?")
            args.append(1 if fav else 0)
        if sets:
            sets.append("updated_at=?")
            args.append(db.now())
            args.append(aid)
            con.execute(f"UPDATE actor SET {', '.join(sets)} WHERE id=?", args)
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "entry": self.actor(aid)}

    # ---------------------------------------------------------------- 统计
    def stats(self) -> dict:
        with _cache_lock:
            if _stats_cache["data"] and time.time() - _stats_cache["ts"] < 30:
                return _stats_cache["data"]
        con = self.con
        one = lambda s, *a: con.execute(s, a).fetchone()[0]  # noqa: E731
        files = one("SELECT COUNT(*) FROM video")
        data = {
            "files": files,
            "bytes": one("SELECT COALESCE(SUM(size),0) FROM video"),
            "seconds": one("SELECT COALESCE(SUM(duration),0) FROM video"),
            "with_code": one("SELECT COUNT(*) FROM video WHERE code IS NOT NULL AND code<>''"),
            "with_thumb": one("SELECT COUNT(*) FROM video WHERE thumb IS NOT NULL AND thumb<>''"),
            "with_actor": one("SELECT COUNT(DISTINCT video_id) FROM video_actor"),
            "with_sub_ai": one("SELECT COUNT(DISTINCT video_id) FROM subtitle"),
            "broken": one("SELECT COUNT(*) FROM video WHERE broken=1"),
            "actors": one("SELECT COUNT(*) FROM actor"),
            "avg_bitrate": one("SELECT COALESCE(AVG(vbitrate),0) FROM video WHERE vbitrate>0"),
            "dups": one("""SELECT COALESCE(SUM(c-1),0) FROM (
                            SELECT COUNT(*) c FROM video WHERE series_key<>'' GROUP BY series_key
                            HAVING c>1)"""),
            "dup_wasted": one("""SELECT COALESCE(SUM(sz)-MAX(sz),0) FROM (
                            SELECT series_key, SUM(size) sz FROM video WHERE series_key<>''
                            GROUP BY series_key HAVING COUNT(*)>1)"""),
        }
        data["by_dir"] = [dict(r) for r in con.execute(
            f"""SELECT COALESCE(NULLIF(v.dir_tag,''),'根目录') AS name, COUNT(*) AS n, SUM(v.size) AS bytes,
                SUM(v.duration) AS seconds FROM video v GROUP BY 1 ORDER BY 3 DESC""")]
        data["by_res"] = sorted([dict(r) for r in con.execute(
            f"SELECT ({RES_SQL}) AS name, COUNT(*) AS n, SUM(size) AS bytes FROM video GROUP BY 1")],
            key=lambda x: RES_ORDER.get(x["name"], 9))
        data["by_codec"] = [dict(r) for r in con.execute(
            """SELECT COALESCE(NULLIF(vcodec,''),'未知') AS name, COUNT(*) AS n FROM video
               GROUP BY 1 ORDER BY 2 DESC LIMIT 8""")]
        data["by_actor"] = [dict(r) for r in con.execute(
            """SELECT a.name, COUNT(*) n, SUM(v.size) bytes FROM video_actor va
               JOIN actor a ON a.id=va.actor_id JOIN video v ON v.id=va.video_id
               GROUP BY a.name ORDER BY n DESC, bytes DESC LIMIT 20""")]
        data["by_prefix"] = [dict(r) for r in con.execute(
            """SELECT COALESCE(NULLIF(m.studio,''), SUBSTR(v.code,1,INSTR(v.code||'-','-')-1)) AS name,
                      COUNT(*) AS n, SUM(v.size) AS bytes
               FROM video v LEFT JOIN meta m ON m.video_id=v.id
               WHERE v.code IS NOT NULL AND v.code<>'' GROUP BY 1
               ORDER BY 2 DESC LIMIT 20""")]
        data["by_year"] = [dict(r) for r in con.execute(
            """SELECT strftime('%Y', mtime,'unixepoch','localtime') AS name, COUNT(*) AS n, SUM(size) AS bytes
               FROM video WHERE mtime>0 GROUP BY 1 ORDER BY 1""")]
        data["by_month"] = [dict(r) for r in con.execute(
            """SELECT strftime('%Y-%m', mtime,'unixepoch','localtime') AS name, COUNT(*) AS n, SUM(size) AS bytes
               FROM video WHERE mtime>0 GROUP BY 1 ORDER BY 1 DESC LIMIT 24""")][::-1]
        data["by_tags"] = [dict(r) for r in con.execute(
            """SELECT t.name, COUNT(*) n FROM video_tag vt JOIN tag t ON t.id=vt.tag_id
               GROUP BY t.name ORDER BY n DESC LIMIT 14""")]
        data["hist"] = self._histogram()
        data["scatter"] = [dict(r) for r in con.execute(
            """SELECT duration/60.0 m, size/1048576.0 mb, COALESCE(code,'') code FROM video
               WHERE duration>0 AND size>0 ORDER BY RANDOM() LIMIT 400""")]
        data["top"] = [dict(r) for r in con.execute(
            """SELECT id, COALESCE(NULLIF(code,''),name) name, size, duration FROM video
               ORDER BY size DESC LIMIT 10""")]
        try:
            from core import codecache as cc
            cc.ensure_migrated(con)
            cs = cc.stats(con)
            data["codes_cached"] = cs["cached"]
            data["codes_manual"] = cs["manual"]
            data["codes_total"] = cs["total_codes"]
            data["codes_miss"] = cs["miss"]
        except Exception:  # noqa: BLE001
            data["codes_cached"] = data["codes_total"] = 0
        with _cache_lock:
            _stats_cache["data"] = data
            _stats_cache["ts"] = time.time()
        return data

    def _histogram(self) -> list[dict]:
        buckets = [0, 1, 3, 5, 10, 20, 30, 45, 60, 90, 120, 180, 240, 10 ** 9]
        labels = ["<1m", "1-3m", "3-5m", "5-10m", "10-20m", "20-30m", "30-45m",
                  "45-60m", "1-1.5h", "1.5-2h", "2-3h", "3-4h", ">4h"]
        out = [{"name": l, "n": 0} for l in labels]
        for r in self.con.execute("SELECT duration FROM video WHERE duration>0"):
            m = r[0] / 60.0
            for i in range(len(buckets) - 1):
                if buckets[i] <= m < buckets[i + 1]:
                    out[i]["n"] += 1
                    break
        return out

    def filters(self) -> dict:
        con = self.con
        one = lambda s, *a: con.execute(s, a).fetchone()[0]  # noqa: E731
        counts = {
            "total": one("SELECT COUNT(*) FROM video"),
            "with_code": one("SELECT COUNT(*) FROM video WHERE code IS NOT NULL AND code<>''"),
            "with_thumb": one("SELECT COUNT(*) FROM video WHERE thumb IS NOT NULL AND thumb<>''"),
            "with_actor": one("SELECT COUNT(DISTINCT video_id) FROM video_actor"),
            "with_sub_ai": one("SELECT COUNT(DISTINCT video_id) FROM subtitle"),
            "sub": one("SELECT COUNT(*) FROM video WHERE has_sub=1"),
            "sub_ai": one("SELECT COUNT(DISTINCT video_id) FROM subtitle"),
            "sub_running": 1 if sub_running_id() else 0,
            "series": one("""SELECT COALESCE(SUM(c),0) FROM (SELECT COUNT(*) c FROM video
                             WHERE series_key<>'' GROUP BY series_key HAVING c>1)"""),
            "broken": one("SELECT COUNT(*) FROM video WHERE broken=1"),
            "cached": one("""SELECT COUNT(*) FROM video v WHERE v.code IS NOT NULL AND v.code<>''
                             AND EXISTS(SELECT 1 FROM code_cache cc
                                        WHERE cc.code=v.code AND cc.status='ok')"""),
            "cached_codes": one("SELECT COUNT(*) FROM code_cache WHERE status='ok'"),
            "cached_manual": one("SELECT COUNT(*) FROM code_cache WHERE manual=1"),
            "fav_codes": one("SELECT COUNT(*) FROM code_cache WHERE fav=1"),
            "fav_actors": one("SELECT COUNT(*) FROM actor WHERE fav=1"),
        }
        return {
            "counts": counts,
            "dirs": [dict(r) for r in con.execute(
                """SELECT COALESCE(NULLIF(dir_tag,''),'根目录') AS name, COUNT(*) AS n, SUM(size) AS bytes
                   FROM video GROUP BY 1 ORDER BY 2 DESC""")],
            "folders": [dict(r) for r in con.execute(
                """SELECT f.id, f.path, f.label, COUNT(v.id) n, COALESCE(SUM(v.size),0) bytes
                   FROM folder f LEFT JOIN video v ON v.folder_id=f.id
                   WHERE f.enabled=1 GROUP BY f.id""")],
            "actors": [dict(r) for r in con.execute(
                """SELECT a.name, COUNT(*) n FROM video_actor va JOIN actor a ON a.id=va.actor_id
                   GROUP BY a.name ORDER BY n DESC LIMIT 30""")],
            "tags": [dict(r) for r in con.execute(
                """SELECT t.name, COUNT(*) n FROM video_tag vt JOIN tag t ON t.id=vt.tag_id
                   GROUP BY t.name ORDER BY n DESC LIMIT 24""")],
            "years": [dict(r) for r in con.execute(
                """SELECT strftime('%Y', mtime,'unixepoch','localtime') name, COUNT(*) n
                   FROM video WHERE mtime>0 GROUP BY name ORDER BY name DESC""")],
        }

    # ---------------------------------------------------------------- 演员
    def _actor_row(self, a) -> dict:
        """把 actor 行转成字典；avatar 空时用关联视频的封面/缩略图兜底。"""
        d = dict(a)
        d["height"] = d.get("height") or 0
        d["bust"] = d.get("bust") or 0
        d["waist"] = d.get("waist") or 0
        d["hip"] = d.get("hip") or 0
        d["cup"] = d.get("cup") or ""
        d["bio"] = d.get("bio") or ""
        d["rating"] = d.get("rating") or 0
        d["fav"] = bool(d.get("fav"))
        return d

    def _actor_avatar(self, actor_id: int, cur_avatar: str = "") -> str:
        """演员照片：手动指定优先；否则取关联视频里第一个有封面/缩略图的。"""
        if cur_avatar:
            return cur_avatar
        con = self.con
        r = con.execute(
            """SELECT m.cover, v.thumb FROM video_actor va
               JOIN video v ON v.id=va.video_id LEFT JOIN meta m ON m.video_id=v.id
               WHERE va.actor_id=? AND (m.cover<>'' OR v.thumb<>'')
               ORDER BY va.video_id LIMIT 1""", (actor_id,)).fetchone()
        if not r:
            return ""
        cover = (r["cover"] or "").strip()
        if cover and not cover.startswith(("http://", "https://")):
            return f"/api/actor/{actor_id}/avatar"
        if r["thumb"]:
            return f"/api/actor/{actor_id}/avatar"
        return cover  # 远程 URL 原样给前端

    def actors(self, q: dict) -> dict:
        con = self.con
        kw = (q.get("q") or [""])[0].strip()
        where, args = ["1=1"], []
        if kw:
            like = f"%{kw}%"
            where.append("(a.name LIKE ? OR a.alias LIKE ? OR a.kana LIKE ?)")
            args += [like, like, like]
        if (q.get("fav") or [""])[0] == "1":
            where.append("a.fav=1")
        if (q.get("rated") or [""])[0] == "1":
            where.append("a.rating>0")
        try:
            page = max(1, int(q.get("page", ["1"])[0]))
            size = min(200, max(1, int(q.get("size", ["60"])[0])))
        except ValueError:
            page, size = 1, 60
        where_sql = " AND ".join(where)
        total = con.execute(f"SELECT COUNT(*) FROM actor a WHERE {where_sql}", args).fetchone()[0]
        rows = con.execute(
            f"""SELECT a.*, COUNT(va.video_id) AS n_videos, COALESCE(SUM(v.size),0) AS bytes
                FROM actor a LEFT JOIN video_actor va ON va.actor_id=a.id
                LEFT JOIN video v ON v.id=va.video_id
                WHERE {where_sql} GROUP BY a.id
                ORDER BY n_videos DESC, a.id DESC LIMIT ? OFFSET ?""",
            args + [size, (page - 1) * size]).fetchall()
        items = []
        for r in rows:
            it = self._actor_row(r)
            it["n_videos"] = r["n_videos"] or 0
            it["bytes"] = r["bytes"] or 0
            it["avatar"] = self._actor_avatar(r["id"], it["avatar"])
            items.append(it)
        return {"total": total, "page": page, "size": size, "items": items}

    def actor(self, aid: int) -> dict:
        con = self.con
        r = con.execute("SELECT * FROM actor WHERE id=?", (aid,)).fetchone()
        if not r:
            return {"error": "not found"}
        d = self._actor_row(r)
        d["avatar"] = self._actor_avatar(aid, d["avatar"])
        d["videos"] = [dict(x) for x in con.execute(
            """SELECT v.id, v.name, v.code, v.size, v.duration, v.thumb,
                      m.cover FROM video_actor va
               JOIN video v ON v.id=va.video_id LEFT JOIN meta m ON m.video_id=v.id
               WHERE va.actor_id=? ORDER BY v.mtime DESC""", (aid,))]
        return d

    def actor_save(self, aid: int, body: dict) -> dict:
        con = self.con
        cur = con.execute("SELECT * FROM actor WHERE id=?", (aid,)).fetchone()
        if not cur:
            return {"error": "not found"}
        def num(k):
            try:
                return int(body.get(k) or 0)
            except (TypeError, ValueError):
                return 0
        name = (body.get("name") or cur["name"] or "").strip()
        alias = (body.get("alias") or "").strip()
        kana = (body.get("kana") or "").strip()
        cup = (body.get("cup") or "").strip()
        bio = (body.get("bio") or "").strip()
        avatar = (body.get("avatar") or "").strip()
        # 照片上传（base64 data URL）→ 存到 cache/avatars/
        if avatar.startswith("data:"):
            avatar = _store_avatar_data(aid, avatar)
        elif avatar and not avatar.startswith(("http://", "https://")):
            avatar = _store_avatar_file(aid, avatar)
        if name and name != cur["name"]:
            # 重名保护：改名撞到已存在的名字则拒绝
            if con.execute("SELECT 1 FROM actor WHERE name=? AND id<>?", (name, aid)).fetchone():
                return {"error": f"演员「{name}」已存在"}
        con.execute(
            """UPDATE actor SET name=?, alias=?, kana=?, avatar=?,
               height=?, bust=?, waist=?, hip=?, cup=?, bio=?, updated_at=?
               WHERE id=?""",
            (name, alias, kana, avatar, num("height"), num("bust"), num("waist"),
             num("hip"), cup, bio, db.now(), aid))
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "entry": self.actor(aid)}

    def actor_create(self, body: dict) -> dict:
        con = self.con
        name = (body.get("name") or "").strip()
        if not name:
            return {"error": "演员名不能为空"}
        if con.execute("SELECT 1 FROM actor WHERE name=?", (name,)).fetchone():
            return {"error": f"演员「{name}」已存在"}
        con.execute("INSERT INTO actor(name,updated_at) VALUES(?,?)", (name, db.now()))
        aid = con.execute("SELECT id FROM actor WHERE name=?", (name,)).fetchone()[0]
        con.commit()
        return self.actor_save(aid, body)

    def actor_link(self, aid: int, body: dict) -> dict:
        """批量关联/取消关联视频。body: {add: [id...], remove: [id...]}"""
        con = self.con
        if not con.execute("SELECT 1 FROM actor WHERE id=?", (aid,)).fetchone():
            return {"error": "not found"}
        add = [int(x) for x in (body.get("add") or []) if str(x).isdigit()]
        remove = [int(x) for x in (body.get("remove") or []) if str(x).isdigit()]
        n_add = n_rm = 0
        for vid in add:
            if con.execute("SELECT 1 FROM video WHERE id=?", (vid,)).fetchone():
                cur = con.execute(
                    "INSERT OR IGNORE INTO video_actor(video_id,actor_id,source,confidence) "
                    "VALUES(?,?, 'manual', 1)", (vid, aid))
                n_add += cur.rowcount
        for vid in remove:
            cur = con.execute(
                "DELETE FROM video_actor WHERE video_id=? AND actor_id=?", (vid, aid))
            n_rm += cur.rowcount
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True, "added": n_add, "removed": n_rm}

    def actor_delete(self, aid: int) -> dict:
        con = self.con
        if not con.execute("SELECT 1 FROM actor WHERE id=?", (aid,)).fetchone():
            return {"error": "not found"}
        con.execute("DELETE FROM video_actor WHERE actor_id=?", (aid,))
        con.execute("DELETE FROM actor WHERE id=?", (aid,))
        con.commit()
        with _cache_lock:
            _stats_cache["ts"] = 0
        return {"ok": True}

    def actor_search(self, q: dict) -> dict:
        """视频详情里选演员用的搜索：按名字模糊匹配，带作品数。"""
        con = self.con
        kw = (q.get("q") or [""])[0].strip()
        if not kw:
            rows = con.execute(
                """SELECT a.id, a.name, COUNT(va.video_id) n FROM actor a
                   LEFT JOIN video_actor va ON va.actor_id=a.id
                   GROUP BY a.id ORDER BY n DESC, a.id DESC LIMIT 50""").fetchall()
        else:
            like = f"%{kw}%"
            rows = con.execute(
                """SELECT a.id, a.name, COUNT(va.video_id) n FROM actor a
                   LEFT JOIN video_actor va ON va.actor_id=a.id
                   WHERE a.name LIKE ? OR a.alias LIKE ? OR a.kana LIKE ?
                   GROUP BY a.id ORDER BY n DESC, a.id DESC LIMIT 50""",
                (like, like, like)).fetchall()
        return {"items": [{"id": r["id"], "name": r["name"], "n": r["n"] or 0} for r in rows]}


def _store_avatar_file(aid: int, src: str) -> str:
    """本地图片路径 → 复制进 cache/avatars/<id>.ext，返回相对 data/cache 路径。"""
    src = src.strip().strip('"')
    if not src or not os.path.isfile(src):
        return ""
    ext = os.path.splitext(src)[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    d = os.path.join(db.CACHE_DIR, "avatars")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f"{aid}{ext}")
    try:
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copyfile(src, dst)
    except OSError:
        return ""
    return f"avatars/{aid}{ext}"


def _store_avatar_data(aid: int, data_url: str) -> str:
    """base64 data URL → 解码写入 cache/avatars/<id>.ext。"""
    import base64
    m = re.match(r"^data:image/(\w+);base64,(.+)$", data_url, re.S)
    if not m:
        return ""
    ext = m.group(1).lower()
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ("jpg", "png", "webp", "gif"):
        ext = "jpg"
    try:
        raw = base64.b64decode(m.group(2))
    except Exception:  # noqa: BLE001
        return ""
    d = os.path.join(db.CACHE_DIR, "avatars")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f"{aid}.{ext}")
    with open(dst, "wb") as f:
        f.write(raw)
    return f"avatars/{aid}.{ext}"


API = None


def get_api() -> Api:
    global API
    if API is None:
        API = Api()
    return API


def _run_subtitle(**kw) -> None:
    from core import subtitle
    try:
        subtitle.run(**kw)
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoLib/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("VLIB_DEBUG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------------------------------------------------------------- 基础
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def _file(self, path: str, cache: str = "no-cache"):
        if not os.path.exists(path):
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        st = os.stat(path)
        etag = f'"{int(st.st_mtime)}-{st.st_size}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        with open(path, "rb") as f:
            body = f.read()
        self._send(200, body, ctype, {"ETag": etag, "Cache-Control": cache})

    # ---------------------------------------------------------------- 路由
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path, q = u.path, urllib.parse.parse_qs(u.query)
        api = get_api()
        try:
            if path == "/" or path == "/index.html":
                return self._file(os.path.join(WEB_DIR, "index.html"))
            if path.startswith("/static/"):
                rel = posixpath.normpath(path[len("/static/"):]).lstrip("/")
                full = os.path.join(WEB_DIR, rel)
                if not os.path.abspath(full).startswith(os.path.abspath(WEB_DIR)):
                    return self._send(403, b"forbidden", "text/plain")
                return self._file(full)
            if path == "/api/folders":
                return self._json(api.filters()["folders"])
            if path == "/api/filters":
                return self._json(api.filters())
            if path == "/api/updates":
                p = os.path.join(BASE_DIR, "更新.md")
                try:
                    import io
                    with io.open(p, "r", encoding="utf-8") as f:
                        text = f.read()
                except OSError:
                    text = "# 更新记录\n\n暂无更新记录。"
                return self._json({"text": text})
            if path == "/api/videos":
                return self._json(api.videos(q))
            if path == "/api/actors":
                return self._json(api.actors(q))
            m = re.match(r"^/api/actor/(\d+)/avatar$", path)
            if m:
                return self._actor_avatar_resp(int(m.group(1)))
            m = re.match(r"^/api/actor/(\d+)$", path)
            if m:
                return self._json(api.actor(int(m.group(1))))
            if path == "/api/actor/search":
                return self._json(api.actor_search(q))
            if path == "/api/stats":
                return self._json(api.stats())
            if path == "/api/codes":
                return self._json(api.codes(q))
            m = re.match(r"^/api/code/([^/]+)/cover$", path)
            if m:
                from core import codecache as cc
                e = cc.get(api.con, urllib.parse.unquote(m.group(1)))
                f = cc.cover_path(e) if e else ""
                if not f:
                    return self._send(404, b"no cover", "text/plain")
                return self._file(f, cache="public, max-age=86400")
            m = re.match(r"^/api/code/([^/]+)$", path)
            if m:
                return self._json(api.code_get(urllib.parse.unquote(m.group(1))))
            if path == "/api/scan/status":
                return self._json(scanner.snapshot())
            if path == "/api/enrich/status":
                try:
                    from core import enrich
                    return self._json(enrich.snapshot())
                except Exception as e:  # noqa: BLE001
                    return self._json({"running": False, "error": str(e)})
            if path == "/api/subtitle/models":
                from core import subtitle
                return self._json({"models": subtitle.model_status(),
                                   "mt": subtitle.mt_available()})
            if path == "/api/subtitle/status":
                from core import subtitle
                return self._json(subtitle.snapshot())
            m = re.match(r"^/api/subtitle/(\d+)/srt$", path)
            if m:
                from core import subtitle
                sub = subtitle.get(int(m.group(1)))
                if not sub or not sub.get("exists"):
                    return self._send(404, b"no subtitle", "text/plain")
                return self._file(sub["srt_path"], cache="no-store")
            m = re.match(r"^/api/subtitle/(\d+)$", path)
            if m:
                from core import subtitle
                return self._json(subtitle.get(int(m.group(1))) or {})
            if path == "/api/export.csv":
                return self._export_csv(q)
            m = re.match(r"^/api/video/(\d+)$", path)
            if m:
                return self._json(api.video(int(m.group(1))))
            m = re.match(r"^/api/thumb/(\d+)$", path)
            if m:
                return self._thumb(int(m.group(1)), large=False)
            m = re.match(r"^/api/poster/(\d+)$", path)
            if m:
                return self._thumb(int(m.group(1)), large=True)
            if path == "/api/health":
                return self._json({"ok": True, "ffmpeg": bool(__import__("core.probe", fromlist=["x"]).ffmpeg())})
            self._send(404, b"not found", "text/plain; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        api = get_api()
        try:
            if u.path == "/api/folders":
                path = (body.get("path") or "").strip().strip('"')
                if not os.path.isdir(path):
                    return self._json({"error": "目录不存在"}, 400)
                fid = scanner.add_folder(api.con, path, body.get("label"))
                return self._json({"ok": True, "id": fid})
            if u.path == "/api/scan":
                if scanner.snapshot()["running"]:
                    return self._json({"error": "已有扫描任务在跑"}, 409)
                t = threading.Thread(target=scanner.scan, kwargs=dict(
                    folder_ids=body.get("folder_ids") or None,
                    make_thumbs=body.get("thumbs", True),
                    workers=int(body.get("workers", 6)),
                    mode=body.get("mode", "incremental"),
                    sync_delete=bool(body.get("sync_delete", True)),
                ), daemon=True)
                t.start()
                return self._json({"ok": True})
            if u.path == "/api/enrich":
                from core import enrich
                if enrich.snapshot()["running"]:
                    return self._json({"error": "已有富化任务在跑"}, 409)
                threading.Thread(target=enrich.run, kwargs=dict(
                    scope=body.get("scope", "codes"),
                    video_ids=body.get("ids"),
                    only_missing=body.get("only_missing", True),
                    providers=body.get("providers"),
                    limit=int(body.get("limit", 0)),
                ), daemon=True).start()
                return self._json({"ok": True})
            if u.path == "/api/codes/fetch-missing":
                from core import codecache as cc, enrich
                if enrich.snapshot()["running"]:
                    return self._json({"error": "已有补全任务在跑"}, 409)
                ids = cc.missing_video_ids(api.con, int(body.get("limit") or 0))
                if not ids:
                    return self._json({"ok": True, "started": 0, "note": "所有番号都已有缓存"})
                threading.Thread(target=enrich.run, kwargs=dict(
                    video_ids=ids, only_missing=False), daemon=True).start()
                return self._json({"ok": True, "started": len(ids)})
            m = re.match(r"^/api/code/([^/]+)/(fetch|apply)$", u.path)
            if m:
                code = urllib.parse.unquote(m.group(1))
                if m.group(2) == "fetch":
                    return self._json(api.code_fetch(code))
                return self._json(api.code_apply(code))
            m = re.match(r"^/api/code/([^/]+)/rate$", u.path)
            if m:
                return self._json(api.code_rate(urllib.parse.unquote(m.group(1)), body))
            m = re.match(r"^/api/code/([^/]+)$", u.path)
            if m:
                return self._json(api.code_save(urllib.parse.unquote(m.group(1)), body))
            if u.path == "/api/subtitle":
                from core import subtitle
                if subtitle.snapshot()["running"]:
                    return self._json({"error": "已有字幕任务在跑"}, 409)
                try:
                    import faster_whisper  # noqa: F401
                except Exception:  # noqa: BLE001
                    return self._json(
                        {"error": "缺少语音识别依赖，请先在命令行执行："
                                  "pip install faster-whisper sentencepiece"}, 400)
                vid = int(body.get("video_id") or 0)
                if not vid:
                    return self._json({"error": "缺少视频 id"}, 400)
                threading.Thread(target=_run_subtitle, kwargs=dict(
                    video_id=vid,
                    model=body.get("model") or subtitle.DEFAULT_MODEL,
                    bilingual=bool(body.get("bilingual", True)),
                    lang=body.get("lang") or "auto",
                ), daemon=True).start()
                return self._json({"ok": True})
            if u.path == "/api/subtitle/cancel":
                from core import subtitle
                subtitle.cancel()
                return self._json({"ok": True})
            m = re.match(r"^/api/subtitle/(\d+)/sidecar$", u.path)
            if m:
                from core import subtitle
                try:
                    p = subtitle.copy_sidecar(int(m.group(1)))
                    return self._json({"ok": True, "path": p})
                except Exception as e:  # noqa: BLE001
                    return self._json({"error": str(e)}, 400)
            if u.path == "/api/open":
                vid = int(body.get("id") or 0)
                r = api.con.execute("SELECT path FROM video WHERE id=?", (vid,)).fetchone()
                if not r:
                    return self._json({"error": "不存在"}, 404)
                if body.get("mode") == "play":
                    os.startfile(r["path"])  # noqa: S606
                else:
                    subprocess.run(["explorer", "/select,", os.path.normpath(r["path"])],
                                   shell=False, check=False)
                return self._json({"ok": True})
            if u.path == "/api/reveal":
                p = body.get("path") or ""
                if p and os.path.exists(p):
                    subprocess.run(["explorer", "/select,", os.path.normpath(p)], check=False)
                    return self._json({"ok": True})
                return self._json({"error": "路径不存在"}, 404)
            m = re.match(r"^/api/video/(\d+)$", u.path)
            if m:
                return self._json(api.patch(int(m.group(1)), body))
            if u.path == "/api/actors":
                return self._json(api.actor_create(body))
            m = re.match(r"^/api/actor/(\d+)/videos$", u.path)
            if m:
                return self._json(api.actor_link(int(m.group(1)), body))
            m = re.match(r"^/api/actor/(\d+)/rate$", u.path)
            if m:
                return self._json(api.actor_rate(int(m.group(1)), body))
            m = re.match(r"^/api/actor/(\d+)$", u.path)
            if m:
                return self._json(api.actor_save(int(m.group(1)), body))
            self._send(404, b"not found", "text/plain; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self._json({"error": str(e)}, 500)

    def do_DELETE(self):
        u = urllib.parse.urlparse(self.path)
        api = get_api()
        m = re.match(r"^/api/code/([^/]+)$", u.path)
        if m:
            return self._json(api.code_delete(urllib.parse.unquote(m.group(1))))
        m = re.match(r"^/api/actor/(\d+)$", u.path)
        if m:
            return self._json(api.actor_delete(int(m.group(1))))
        m = re.match(r"^/api/folders/(\d+)$", u.path)
        if m:
            fid = int(m.group(1))
            api.con.execute("DELETE FROM video_tag WHERE video_id IN (SELECT id FROM video WHERE folder_id=?)", (fid,))
            api.con.execute("DELETE FROM video_actor WHERE video_id IN (SELECT id FROM video WHERE folder_id=?)", (fid,))
            api.con.execute("DELETE FROM video WHERE folder_id=?", (fid,))
            api.con.execute("DELETE FROM folder WHERE id=?", (fid,))
            api.con.commit()
            with _cache_lock:
                _stats_cache["ts"] = 0
            return self._json({"ok": True})
        self._send(404, b"not found", "text/plain; charset=utf-8")

    # ---------------------------------------------------------------- 资源
    def _actor_avatar_resp(self, aid: int):
        """演员照片：手动指定图片优先；否则取关联视频封面/缩略图。"""
        con = get_api().con
        r = con.execute("SELECT avatar FROM actor WHERE id=?", (aid,)).fetchone()
        # 1) 手动指定
        if r and r["avatar"]:
            av = r["avatar"]
            if av.startswith(("http://", "https://")):
                self.send_response(302)
                self.send_header("Location", av)
                self.end_headers()
                return
            f = os.path.join(db.CACHE_DIR, av.replace("/", os.sep))
            if os.path.isfile(f):
                return self._file(f, cache="public, max-age=604800")
        # 2) 关联视频封面 / 缩略图兜底
        vr = con.execute(
            """SELECT va.video_id, m.cover, v.thumb FROM video_actor va
               JOIN video v ON v.id=va.video_id LEFT JOIN meta m ON m.video_id=v.id
               WHERE va.actor_id=? AND (m.cover<>'' OR v.thumb<>'')
               ORDER BY va.video_id LIMIT 1""", (aid,)).fetchone()
        if not vr:
            return self._send(404, b"no avatar", "text/plain")
        cover = (vr["cover"] or "").strip()
        if cover:
            if cover.startswith(("http://", "https://")):
                self.send_response(302)
                self.send_header("Location", cover)
                self.end_headers()
                return
            f = os.path.join(db.CACHE_DIR, cover.replace("/", os.sep))
            if os.path.isfile(f):
                return self._file(f, cache="public, max-age=604800")
        return self._thumb(vr["video_id"], large=True)

    def _thumb(self, vid: int, large: bool):
        con = get_api().con
        r = con.execute("SELECT thumb, path, duration, size FROM video WHERE id=?", (vid,)).fetchone()
        if not r:
            return self._send(404, b"no", "text/plain")
        rel = r["thumb"]
        if not rel:
            tp = scanner._thumb_path(r["path"])
            abs_tp = os.path.join(db.CACHE_DIR, tp)
            from core import probe
            if probe.make_thumb(r["path"], abs_tp, r["duration"] or 0):
                rel = tp.replace("\\", "/")
                con.execute("UPDATE video SET thumb=? WHERE id=?", (rel, vid))
                con.commit()
        if not rel:
            return self._send(404, b"no thumb", "text/plain")
        full = os.path.join(db.CACHE_DIR, rel.replace("/", os.sep))
        return self._file(full, cache="public, max-age=604800")

    def _export_csv(self, q):
        import csv
        import io
        rows = get_api().videos({**q, "page": ["1"], "size": ["300"]})
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["番号", "标题", "演员", "时长(分)", "分辨率", "编码", "大小(GB)", "目录", "路径"])
        con = get_api().con
        ids = [i["id"] for i in rows["items"]]
        act = {}
        if ids:
            ph = ",".join("?" * len(ids))
            for r in con.execute(
                    f"""SELECT va.video_id, GROUP_CONCAT(a.name,'/') FROM video_actor va
                        JOIN actor a ON a.id=va.actor_id WHERE va.video_id IN ({ph})
                        GROUP BY va.video_id""", ids):
                act[r[0]] = r[1]
        for i in rows["items"]:
            w.writerow([i["code"], i["title"], act.get(i["id"], ""), round(i["duration"] / 60, 1),
                        f'{i["width"]}x{i["height"]}', i["vcodec"],
                        round(i["size"] / 1024 ** 3, 2), i["dir"], i["path"]])
        body = ("\ufeff" + buf.getvalue()).encode("utf-8")
        self._send(200, body, "text/csv; charset=utf-8",
                   {"Content-Disposition": 'attachment; filename="videolib.csv"'})


def main(port: int = 8770, host: str = "127.0.0.1"):
    db.ensure_dirs()
    scanner.STATE.update(running=False, phase="idle", done=0, added=0, updated=0)
    db.init(db.get())
    try:
        from core import codecache
        n = codecache.ensure_migrated(db.get())
        if n:
            print(f"已把旧缓存 enrich_cache.json 的 {n} 条迁入番号缓存")
        codecache.normalize(db.get())
    except Exception:  # noqa: BLE001
        pass
    srv = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"视频库已启动: {url}")
    print("按 Ctrl+C 停止")
    try:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
