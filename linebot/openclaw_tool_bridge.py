"""
openclaw_tool_bridge.py — 給 OpenClaw Skill 呼叫的橋接腳本

用途：把 db_query.py 裡已經寫好、測過的函式包成命令列可以呼叫、輸出 JSON
的形式，讓 hospital-salary-tools 這個 OpenClaw 外掛（TypeScript）透過
subprocess 呼叫，取代 agent 自己臨場對資料庫寫查詢邏輯。

刻意只暴露這兩個功能，不開放任意 SQL：
  salary_stats      — 統計指定條件（職業/醫院/地區）的月薪分布
                       （固定只計入 salary_type='月薪'，跟 db_query.py
                       get_salary_stats() 的規則一致，不會把面議/年薪/
                       時薪/日薪/論件計酬混進來）
  salary_by_region  — 依北/中/南/東分組列出月薪統計，分組規則直接寫在
                       程式碼裡（沿用 db_query.py 的 REGION_COUNTY_MAP），
                       不是靠 agent 自己記得要分組

用法：
    python openclaw_tool_bridge.py salary_stats --keyword 護理師
    python openclaw_tool_bridge.py salary_stats --keyword 護理師 --location 台北市
    python openclaw_tool_bridge.py salary_by_region --keyword 護理師

輸出：一行 JSON 印到 stdout：
    成功：{"ok": true, "data": {...}}
    失敗：{"ok": false, "error": "錯誤訊息"}
"""
import argparse
import json
import sys
from pathlib import Path

# db_query.py 跟這支橋接腳本不一定在同一個資料夾執行（OpenClaw 外掛會從
# hospital-salary-tools 那邊呼叫），所以把 linebot 資料夾路徑加進
# sys.path，才能 import 到 db_query。用環境變數可覆寫，預設抓這支檔案
# 自己所在的資料夾（放在 linebot 資料夾底下執行時就不用額外設定）。
import os

LINEBOT_DIR = os.environ.get("LINEBOT_DIR", str(Path(__file__).resolve().parent))
if LINEBOT_DIR not in sys.path:
    sys.path.insert(0, LINEBOT_DIR)

import db_query as dq  # noqa: E402


def cmd_salary_stats(args) -> dict:
    stats = dq.get_salary_stats(
        keyword=args.keyword,
        hospital=args.hospital,
        location=args.location,
        salary_type=args.salary_type or "月薪",
    )
    return stats


def cmd_salary_by_region(args) -> dict:
    """依北/中/南/東分組，各自呼叫 get_salary_stats()（只計入月薪），
    location 參數輪流帶入該地區底下每個縣市，個別查詢後才合併——
    get_salary_stats() 本身一次只吃一個 location 字串，沒辦法一次查
    「這幾個縣市的其中之一」，所以這裡用 SQL LIKE 的方式，直接組合
    多個縣市關鍵字去查，而不是呼叫 dq 的高階函式多次再合併統計
    （合併統計會讓中位數、百分位數算錯，不能拿多筆子集的中位數直接
    平均當成整體中位數）。
    """
    result = {}
    for region, counties in dq.REGION_COUNTY_MAP.items():
        conn = dq.get_connection()
        cur = conn.cursor()

        conditions = ["salary_type = ?"]
        params = [args.salary_type or "月薪"]

        if args.keyword:
            conditions.append("job_title LIKE ?")
            params.append(f"%{args.keyword}%")

        location_conditions = " OR ".join(["location LIKE ?"] * len(counties))
        conditions.append(f"({location_conditions})")
        params.extend(f"%{c}%" for c in counties)

        where_clause = " AND ".join(conditions)
        cur.execute(
            f"SELECT salary_low, salary_high FROM hospital_jobs WHERE {where_clause}",
            params,
        )
        rows = cur.fetchall()
        conn.close()

        midpoints = []
        for low, high in rows:
            try:
                l = float(low) if low not in (None, "", "NULL") else None
            except (TypeError, ValueError):
                l = None
            try:
                h = float(high) if high not in (None, "", "NULL") else None
            except (TypeError, ValueError):
                h = None
            if l and h:
                mid = (l + h) / 2.0
            elif l:
                mid = l
            elif h:
                mid = h
            else:
                continue
            if mid > 0:
                midpoints.append(mid)

        if not midpoints:
            result[region] = {"count": 0}
            continue

        midpoints.sort()
        n = len(midpoints)
        result[region] = {
            "count": n,
            "min": midpoints[0],
            "max": midpoints[-1],
            "avg": round(sum(midpoints) / n),
            "median": round(midpoints[n // 2] if n % 2 else (midpoints[n // 2 - 1] + midpoints[n // 2]) / 2),
        }

    return result


def main():
    parser = argparse.ArgumentParser(description="OpenClaw hospital-salary-tools 橋接腳本")
    sub = parser.add_subparsers(dest="command", required=True)

    p_stats = sub.add_parser("salary_stats")
    p_stats.add_argument("--keyword", default=None)
    p_stats.add_argument("--hospital", default=None)
    p_stats.add_argument("--location", default=None)
    p_stats.add_argument("--salary-type", dest="salary_type", default=None)

    p_region = sub.add_parser("salary_by_region")
    p_region.add_argument("--keyword", default=None)
    p_region.add_argument("--salary-type", dest="salary_type", default=None)

    args = parser.parse_args()

    try:
        if args.command == "salary_stats":
            data = cmd_salary_stats(args)
        elif args.command == "salary_by_region":
            data = cmd_salary_by_region(args)
        else:
            raise ValueError(f"未知指令：{args.command}")
        print(json.dumps({"ok": True, "data": data}, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
