"""
build_data.py — 104 龍蝦小助手 薪資落點報表：資料組裝層

跟舊版（Excel raw_data + weasyprint 那一版）的差異：
  - 直接讀 hospital_jobs.db（SQLite），不吃 Excel。欄位對應到
    hospital_jobs 資料表的實際 schema：
      job_no, hospital_name, job_title, salary_type,
      salary_low, salary_high, location, job_url, appear_date,
      updated_at, bas_agency_id, hospital_level
    （沒有 monthly_equivalent / included_in_stats 這兩個欄位，
    是在這裡當場算出來，不是資料庫裡現成的）
  - 主要統計只計入真正的「月薪」型別職缺，不對時薪/日薪/年薪做「換算成
    月薪」這件事（換算涉及每月工時/工作天數等假設值，容易失真、也容易
    讓使用者誤以為是實際開出的薪水）。時薪/日薪/年薪各自用自己的原始
    單位（元/小時、元/天、元/年）另外統計，見 other_salary_stats，
    不會混進主要的月薪統計、分類、依醫院分布等區塊。
  - 科別分類改用新版 classify.py：不會再有「ambiguous / 待複核」這個
    中間狀態，每筆職缺都會拿到明確分類，所以這裡不再產生 review_list。
  - 新增 category_classification_summary：呼叫 classify.classification_summary()
    判斷「依科別拆解」在目前這批資料上有沒有意義（例如篩出來的職業本身
    大多沒標科別、或科別種類太少）。沒意義的話 by_category /
    by_hospital_category 仍然會回傳，但範本會依 template_patch_note.md
    的規則改顯示「依職業」的版本，並在報表上加註說明。

用法（由 generate_pdf.py 呼叫，不需要自己執行這支檔案）：
    import build_data
    build_data.SRC = "<hospital_jobs.db 路徑>"
    data = build_data.build(region="中部", occupation="護理師")
"""
import sqlite3
import statistics
from datetime import datetime

from classify import classify, classification_summary
import db_query as dq
from db_query import REGION_COUNTY_MAP

SRC = "hospital_jobs.db"

# 地區 -> 縣市關鍵字：直接沿用 db_query.py 既有的 REGION_COUNTY_MAP
# （同一份對照表也用在 get_hospital_names_by_region_tier()），不要在這裡
# 另外維護一份，不然兩處地區清單之後會慢慢兜不起來。
# location 欄位是自由文字（例如「台南市安南區」），沒有獨立的縣市/地區欄位，
# 所以地區篩選是用「地區包含哪些縣市字串」做子字串比對，不是精確查詢。


def number(value):
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (ValueError, TypeError):
        return str(value)


def _load_rows(region: str = None, occupation: str = None, hospital_level: str = None):
    con = sqlite3.connect(SRC)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    sql = (
        "SELECT job_no, hospital_name, job_title, salary_type, "
        "salary_low, salary_high, location, job_url, appear_date "
        "FROM hospital_jobs WHERE 1=1"
    )
    params = []

    if region and region not in ("全區域", None):
        cities = REGION_COUNTY_MAP.get(region)
        if cities:
            sql += " AND (" + " OR ".join(["location LIKE ?"] * len(cities)) + ")"
            params.extend(f"%{c}%" for c in cities)
        else:
            # 不是預先定義好的地區名稱（例如直接給「台中市」這種縣市名），
            # 就直接拿使用者輸入的字串本身去比對 location。
            sql += " AND location LIKE ?"
            params.append(f"%{region}%")

    if occupation and occupation not in ("全職業", None):
        # occupation 允許一次給多個關鍵字，用逗號分隔（半形或全形都吃），
        # 例如「資訊,MIS,資訊工程師」——任一命中就算。這是必要的：像
        # 「資訊室」這種需求，實際職稱可能寫成「資訊工程師」「MIS」
        # 「系統管理師」等等，只用單一關鍵字比對會查不到東西。
        keywords = [k.strip() for k in occupation.replace("，", ",").split(",") if k.strip()]
        if keywords:
            sql += " AND (" + " OR ".join(["job_title LIKE ?"] * len(keywords)) + ")"
            params.extend(f"%{k}%" for k in keywords)

    hospital_level_unmatched_count = 0
    if hospital_level and hospital_level not in ("全部", None):
        # 不用資料庫裡 hospital_jobs.hospital_level 這個欄位——那是舊的、
        # 沒有跟著資料庫更新的靜態值（實測會漏掉不少本來配對得到的醫院）。
        # 改用 db_query.py 現成的 get_hospital_names_by_region_tier()，
        # 它會用 hospital_tier.py 的邏輯即時重新配對，比較新，而且會回報
        # 「配對不到評鑑等級」的醫院數量，讓報表可以誠實揭露資料缺口
        # （這是 hospital_tier.py 自己的註解要求的，不能假裝全部配對成功）。
        tier_result = dq.get_hospital_names_by_region_tier(region=None, tier=hospital_level)
        matched_names = tier_result["hospital_names"]
        hospital_level_unmatched_count = tier_result["unmatched_count"]
        if matched_names:
            sql += " AND hospital_name IN (" + ",".join(["?"] * len(matched_names)) + ")"
            params.extend(matched_names)
        else:
            # 一個都配不到的話，直接回傳空結果，不要整份資料庫都算進去
            # （沒有 IN (...) 條件會等於沒篩選，那是錯的）。
            sql += " AND 1=0"

    cur.execute(sql, params)
    rows = cur.fetchall()
    con.close()
    return rows, hospital_level_unmatched_count


def load(region: str = None, occupation: str = None, hospital_level: str = None, use_ai_fallback: bool = True):
    records = []
    rows, hospital_level_unmatched_count = _load_rows(region=region, occupation=occupation, hospital_level=hospital_level)
    for r in rows:
        title = r["job_title"] or ""
        category, ambiguous, matched = classify(title)

        # 主要統計只算真正的「月薪」職缺，不對時薪/日薪/年薪做「換算成月薪」
        # 這件事——換算涉及每月工時/工作天數這些假設值，容易失真、也常常
        # 讓使用者搞混「這是實際開出的薪水」還是「換算過的估計值」。
        # 時薪/日薪/年薪職缺改成各自用自己的原始單位（元/小時、元/天、
        # 元/年）另外分開統計，不跟月薪混在一起，見 other_salary_stats。
        salary_low = r["salary_low"] or 0
        salary_high = r["salary_high"] or 0
        if salary_high > 0:
            raw_value = (salary_low + salary_high) / 2 if salary_low > 0 else salary_high
        elif salary_low > 0:
            raw_value = salary_low
        else:
            raw_value = None

        is_monthly = r["salary_type"] == "月薪"
        included = is_monthly and raw_value is not None and raw_value > 0

        records.append({
            "job_no": r["job_no"],
            "hospital": r["hospital_name"],
            "title": title,
            "salary_type": r["salary_type"],
            "monthly": raw_value if included else None,
            "included": included,
            # raw_value：不分薪資型別，只要有算出原始數字就存著，給
            # other_salary_stats 那些非月薪型別的統計使用（月薪型別的
            # raw_value 就是 monthly，兩者這裡是同一個數字，避免重算）。
            "raw_value": raw_value,
            "location": r["location"],
            "url": r["job_url"],
            "appear_date": r["appear_date"] or "",
            "category": category,
            "matched_categories": matched,
        })

    if use_ai_fallback:
        _apply_ai_department_fallback(records)

    return records, hospital_level_unmatched_count


def _apply_ai_department_fallback(records):
    """對 classify() 判斷成「<職業> - 未標明科別」的職缺，把職稱丟給
    dept_llm_fallback 猜一次科別，猜到的話把 category 改成
    「<職業> - <科別>（AI判斷）」，猜不到（或沒設定 AI 金鑰）就維持原樣。
    非醫護職業（行政人員等）本來就不會被分類成「未標明科別」，不會進到
    這裡，不會浪費 LLM 額度去問「行政人員該歸哪一科」這種沒意義的問題。"""
    import dept_llm_fallback

    pending = [r for r in records if r["category"].endswith(" - 未標明科別")]
    if not pending:
        return

    titles = [r["title"] for r in pending]
    guesses = dept_llm_fallback.guess_departments_batch(titles)
    if not guesses:
        return

    for r in pending:
        dept = guesses.get(r["title"])
        if dept:
            profession = r["category"].rsplit(" - ", 1)[0]
            r["category"] = f"{profession} - {dept}（AI判斷）"


def stats_block(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"count": 0, "avg": None, "median": None, "min": None, "max": None}
    return {
        "count": len(values),
        "avg": round(sum(values) / len(values)),
        "median": round(statistics.median(values)),
        "min": round(min(values)),
        "max": round(max(values)),
    }


def _group_stats(records, included_records, key_fn):
    keys = sorted(set(key_fn(r) for r in records))
    out = []
    for k in keys:
        vals = [r["monthly"] for r in included_records if key_fn(r) == k]
        excl = len([r for r in records if key_fn(r) == k and not r["included"]])
        s = stats_block(vals)
        s["name"] = k
        s["excluded_count"] = excl
        out.append(s)
    out.sort(key=lambda x: x["count"], reverse=True)
    return out


def _occupation_of(category: str) -> str:
    """從 classify() 回傳的分類字串取出「職業」層級。
    有科別的分類長這樣「護理師 - 加護/重症」，取前半段；
    非醫護分類（行政人員等）本身就是職業層級，直接回傳。"""
    return category.split(" - ", 1)[0]


def build(region: str = None, occupation: str = None, hospital_level: str = None, use_ai_fallback: bool = True):
    records, hospital_level_unmatched_count = load(region=region, occupation=occupation, hospital_level=hospital_level, use_ai_fallback=use_ai_fallback)
    total_jobs = len(records)
    included_records = [r for r in records if r["included"]]
    excluded_records = [r for r in records if not r["included"]]

    # 時薪/日薪/年薪：有算出原始數字（raw_value），只是型別不是月薪，
    # 不列進主要統計，改在 other_salary_stats 裡各自用自己的單位統計。
    # 面議/論件計酬/沒有任何薪資數字的職缺，才是真正「沒資料可用」的排除。
    OTHER_SALARY_TYPES = ["時薪", "日薪", "年薪"]
    OTHER_SALARY_UNITS = {"時薪": "元/小時", "日薪": "元/天", "年薪": "元/年"}
    other_salary_stats = []
    for t in OTHER_SALARY_TYPES:
        vals = [r["raw_value"] for r in records if r["salary_type"] == t and r["raw_value"]]
        if not vals:
            continue
        s = stats_block(vals)
        s["salary_type"] = t
        s["unit"] = OTHER_SALARY_UNITS[t]
        other_salary_stats.append(s)
    max_other_avg = max((s["avg"] or 0 for s in other_salary_stats), default=0)
    for s in other_salary_stats:
        s["bar_pct"] = round((s["avg"] or 0) / max_other_avg * 100, 1) if max_other_avg else 0
    other_salary_type_count = sum(s["count"] for s in other_salary_stats)
    truly_excluded_count = len(excluded_records) - other_salary_type_count

    hospitals = sorted(set(r["hospital"] for r in records))
    by_hospital = _group_stats(records, included_records, lambda r: r["hospital"])

    by_category = _group_stats(records, included_records, lambda r: r["category"])
    cat_summary = classification_summary([r["category"] for r in records])

    by_occupation = _group_stats(records, included_records, lambda r: _occupation_of(r["category"]))

    # 依「醫院 x 科別」交叉統計，跟 by_category 用途不同：這裡看的是
    # 「同一科別在不同醫院薪水差多少」，不是整體行情。
    by_hospital_category = []
    max_avg_overall = 0
    group_key = (lambda r: r["category"]) if cat_summary["useful"] else (lambda r: _occupation_of(r["category"]))
    for h in by_hospital:
        hospital_name = h["name"]
        hospital_records = [r for r in included_records if r["hospital"] == hospital_name]
        groups = sorted(set(group_key(r) for r in hospital_records))
        grp_stats = []
        for g in groups:
            vals = [r["monthly"] for r in hospital_records if group_key(r) == g]
            s = stats_block(vals)
            s["name"] = g
            grp_stats.append(s)
        grp_stats.sort(key=lambda x: (x["avg"] is None, -(x["avg"] or 0)))
        for s in grp_stats:
            if s["avg"]:
                max_avg_overall = max(max_avg_overall, s["avg"])
        by_hospital_category.append({"hospital": hospital_name, "categories": grp_stats})

    for hc in by_hospital_category:
        for s in hc["categories"]:
            s["bar_pct"] = round((s["avg"] or 0) / max_avg_overall * 100, 1) if max_avg_overall else 0

    overall = stats_block([r["monthly"] for r in included_records])

    # 地區分布（依縣市）：只算納入統計的職缺，跟摘要總覽裡的
    # included_count 對得起來。county 用 location 前 3 個字取得——
    # 台灣縣市名稱固定 3 個字（台北市/新竹縣/南投縣...皆是），
    # export_salary_report.py 裡本來就是用同樣的規則切 county，這裡沿用。
    county_counts = {}
    for r in included_records:
        loc = r["location"] or ""
        county = loc[:3] if len(loc) >= 3 else (loc or "未標明地區")
        county_counts[county] = county_counts.get(county, 0) + 1
    by_region = sorted(
        [{"name": k, "count": v} for k, v in county_counts.items()],
        key=lambda x: x["count"], reverse=True,
    )
    max_region_count = max((r["count"] for r in by_region), default=0)
    for r in by_region:
        r["bar_pct"] = round(r["count"] / max_region_count * 100, 1) if max_region_count else 0

    # 職缺刊登趨勢（依月）：用「全部職缺」（不分納入/排除），依 appear_date
    # 的年月分組，依時間先後排序。appear_date 是 YYYYMMDD 純文字，直接切
    # 前 6 碼當年月 key。appear_date 缺漏或格式不對的職缺跳過，不硬湊。
    month_counts = {}
    for r in records:
        d = r["appear_date"] or ""
        if len(d) < 6 or not d[:6].isdigit():
            continue
        ym = f"{d[0:4]}/{d[4:6]}"
        month_counts[ym] = month_counts.get(ym, 0) + 1
    by_month = sorted(
        [{"name": k, "count": v} for k, v in month_counts.items()],
        key=lambda x: x["name"],
    )
    max_month_count = max((m["count"] for m in by_month), default=0)
    for m in by_month:
        m["bar_pct"] = round(m["count"] / max_month_count * 100, 1) if max_month_count else 0

    # 依科別（或依職業）統計的橫向長條圖：只取前 15 大，長條長度用「前 15
    # 名裡最高的平均薪資」當基準，跟表格（列出全部類別）分開，圖表只是
    # 摘要用途。
    category_chart_source = by_category if cat_summary["useful"] else by_occupation
    category_chart_top15 = sorted(
        [c for c in category_chart_source if c["count"] > 0],
        key=lambda x: x["count"], reverse=True,
    )[:15]
    max_cat_avg = max((c["avg"] or 0 for c in category_chart_top15), default=0)
    for c in category_chart_top15:
        c["bar_pct"] = round((c["avg"] or 0) / max_cat_avg * 100, 1) if max_cat_avg else 0

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d"),
        "region": region or "全區域",
        "occupation": occupation or "全職業",
        "hospital_level": hospital_level or "全部等級",
        "hospital_level_unmatched_count": hospital_level_unmatched_count,
        "total_jobs": total_jobs,
        "included_count": len(included_records),
        "excluded_count": truly_excluded_count,
        "other_salary_stats": other_salary_stats,
        "other_salary_type_count": other_salary_type_count,
        "hospital_count": len(hospitals),
        "overall": overall,
        "by_hospital": by_hospital,
        "by_category": by_category,
        "by_occupation": by_occupation,
        "by_hospital_category": by_hospital_category,
        "by_region": by_region,
        "by_month": by_month,
        "category_chart_top15": category_chart_top15,
        "category_useful": cat_summary["useful"],
        "records": sorted(records, key=lambda r: (r["hospital"] or "", r["category"])),
    }


if __name__ == "__main__":
    import json
    d = build()
    print(json.dumps({k: v for k, v in d.items() if k != "records"}, ensure_ascii=False, indent=2, default=str))
