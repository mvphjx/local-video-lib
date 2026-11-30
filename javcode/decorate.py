#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 番号汇总.csv 补一列「文件名中的演员」，便于与核对结果比对。

用法: python decorate.py <番号汇总.csv>
"""
import csv
import sys

# 文件名里出现过的“演员名”候选（中文别名 + 日文真名）
NAMES = [
    "李媛媛", "赵航", "趙航", "小娴", "小萬", "小万", "倪墨", "王璐爽", "金灵", "赵玉叶", "趙玉葉",
    "君岛美绪", "君島美緒", "福原みな", "竹内有纪", "竹内有紀", "山岸逢花", "上羽絢", "一乃葵",
    "水卜樱", "水端", "広瀬ゆり", "伊藤雪舞", "美乃雀", "北野未奈", "楓可憐", "役野満里奈",
    "佐山爱", "楪可怜", "木下", "黑岛", "倉木華", "山手梨愛", "鈴原みらん", "本庄铃", "本庄◯",
    "神木丽", "彩月七緒", "天音环奈", "一宫",
]


def main(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        fields = list(rows[0].keys())
    if "文件名中的演员" not in fields:
        fields.insert(4, "文件名中的演员")
    hits = 0
    for r in rows:
        found = [n for n in NAMES if n in (r.get("文件名") or "")]
        r["文件名中的演员"] = "/".join(dict.fromkeys(found))
        if found:
            hits += 1
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"{path}: {len(rows)} 行，其中 {hits} 行带演员名标注")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "番号汇总.csv")
