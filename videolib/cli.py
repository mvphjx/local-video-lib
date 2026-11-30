"""命令行入口。

  python cli.py scan "D:\\片库" "Z:\\sata11"      # 添加并扫描（增量）
  python cli.py scan . --full --no-thumbs        # 全量重扫、跳过抽帧
  python cli.py serve --port 8770                # 启动 Web 界面
  python cli.py stats                            # 控制台统计
  python cli.py export out.csv                   # 导出 CSV
  python cli.py code ABF-306                     # 查番号（复用 javcode）
"""
from __future__ import annotations

import argparse
import csv
import os
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import db, scanner  # noqa: E402


def cmd_scan(args):
    con = db.get()
    ids = []
    for p in args.paths:
        p = os.path.abspath(p)
        if not os.path.isdir(p):
            print(f"[跳过] 不是目录: {p}")
            continue
        fid = scanner.add_folder(con, p, os.path.basename(p))
        ids.append(fid)
        print(f"[+] {p}  (folder_id={fid})")
    if not ids and not args.all:
        ids = [r["id"] for r in con.execute("SELECT id FROM folder WHERE enabled=1")]
    st = scanner.scan(ids or None, make_thumbs=not args.no_thumbs,
                      workers=args.workers, mode="full" if args.full else "incremental",
                      sync_delete=not args.no_sync_delete)
    print(f"移除失效记录 {st.get('removed', 0)} 条")
    print("\n" + str(scanner.stats_quick()))


def cmd_serve(args):
    from server import main
    main(port=args.port, host=args.host)


def cmd_stats(_args):
    con = db.get()
    q = lambda s, *a: con.execute(s, a).fetchone()  # noqa: E731
    n, b, d = q("SELECT COUNT(*),COALESCE(SUM(size),0),COALESCE(SUM(duration),0) FROM video")
    print(f"视频 {n} 个，总容量 {b/1024**3:.1f} GB，总时长 {d/3600:.1f} 小时")
    print(f"有番号 {q('SELECT COUNT(*) FROM video WHERE code IS NOT NULL')[0]}，"
          f"有缩略图 {q('SELECT COUNT(*) FROM video WHERE thumb IS NOT NULL AND thumb<>\"\"')[0]}，"
          f"探测失败 {q('SELECT COUNT(*) FROM video WHERE broken=1')[0]}")
    print("\n按目录:")
    for r in con.execute("""SELECT dir_tag, COUNT(*) n, SUM(size) b FROM video
                            GROUP BY dir_tag ORDER BY b DESC"""):
        print(f"  {(r['dir_tag'] or '根目录'):<12} {r['n']:>5} 个  {r['b']/1024**3:>7.1f} GB")
    print("\n分辨率分布:")
    for r in con.execute("""SELECT CASE WHEN width>=3800 THEN '4K' WHEN width>=1900 THEN '1080P'
                            WHEN width>=1200 THEN '720P' WHEN width>0 THEN '低清' ELSE '未知' END k,
                            COUNT(*) n FROM video GROUP BY k ORDER BY n DESC"""):
        print(f"  {r['k']:<8} {r['n']}")
    print("\n番号 Top 厂牌:")
    for r in con.execute("""SELECT SUBSTR(COALESCE(code,'无'),1,INSTR(COALESCE(code,'-')||'-','-')-1) s,
                            COUNT(*) n FROM video GROUP BY s ORDER BY n DESC LIMIT 8"""):
        print(f"  {r['s']:<12} {r['n']}")


def cmd_export(args):
    con = db.get()
    rows = con.execute("""SELECT v.*, GROUP_CONCAT(a.name,'/') actors
                          FROM video v LEFT JOIN video_actor va ON va.video_id=v.id
                          LEFT JOIN actor a ON a.id=va.actor_id GROUP BY v.id ORDER BY v.id""").fetchall()
    cols = ["id", "code", "parsed_title", "actors", "duration", "width", "height",
            "vcodec", "size", "dir_tag", "version_tag", "path"]
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] if c in r.keys() else "" for c in cols])
    print(f"导出 {len(rows)} 行 → {args.out}")


def cmd_code(args):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "javcode"))
    import javcode  # type: ignore
    print(javcode.look(args.code))


def main():
    ap = argparse.ArgumentParser(prog="vlib", description="本地视频库索引工具")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("scan", help="扫描目录")
    s.add_argument("paths", nargs="*")
    s.add_argument("--full", action="store_true", help="强制全量重扫")
    s.add_argument("--no-thumbs", action="store_true", help="不生成缩略图")
    s.add_argument("--workers", type=int, default=6)
    s.add_argument("--all", action="store_true", help="扫描所有已登记目录")
    s.add_argument("--no-sync-delete", action="store_true",
                   help="扫描后不同步清理磁盘上已不存在的记录")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("serve", help="启动 Web 界面")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--host", default="127.0.0.1")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("stats", help="控制台统计")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("export", help="导出 CSV")
    s.add_argument("out", nargs="?", default="videolib_export.csv")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("code", help="查番号演员")
    s.add_argument("code")
    s.set_defaults(func=cmd_code)

    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
