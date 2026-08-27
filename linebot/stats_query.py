"""
薪資統計 (BI) 查詢模組
------------------
跟 db_query.py 是分開的檔案：db_query.py 負責「列出職缺清單」，
這支負責「統計分析」（平均薪資、中位數、薪資分布等）。

只統計 salary_type != '面議' 的職缺，因為面議沒有實際數字可以拿來算。
"""

import statistics
from db_query import get_connection


def _midpoint(low: int, high: int) -> float:
    """用薪資區間的中點代表這筆職缺的薪資，例如 35000~45000 就當作 40000"""
    return (low + high) / 2


def get_salary_stats(
    keyword: str = None,
    hospital: str = None,
    location: str = None,
    region: str = None,
    hospital_type: str = None,
) -> dict:
    """
    計算符合條件的職缺薪資統計。

    回傳範例：
    {
        "count": 23,               # 有薪資數字可統計的筆數
        "excluded_face_to_face": 5, # 面議、無法統計的筆數
        "min": 32000,
        "max": 60000,
        "avg": 42500,
        "median": 41000,
        "by_salary_type": {"月薪": 20, "時薪": 3},
    }
    如果一筆可統計的資料都沒有，count 會是 0。
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params = []

    if hospital:
        conditions.append("hospital_name LIKE ?")
        params.append(f"%{hospital}%")
    if keyword:
        conditions.append("job_title LIKE ?")
        params.append(f"%{keyword}%")
    if location:
        conditions.append("location LIKE ?")
        params.append(f"%{location}%")

    # region expansion (北部/中部/南部/東部 or specific city)
    if region:
        from db_query import REGION_MAP
        regs = REGION_MAP.get(region)
        if regs:
            subconds = []
            for r in regs:
                subconds.append("location LIKE ?")
                params.append(f"%{r}%")
            conditions.append("(" + " OR ".join(subconds) + ")")
        else:
            conditions.append("location LIKE ?")
            params.append(f"%{region}%")

    # hospital_type best-effort matching
    # Prefer matching the normalized hospital_level column when available,
    # fall back to hospital_name LIKE for legacy entries.
    if hospital_type:
        conditions.append("(hospital_level = ? OR hospital_name LIKE ?)")
        params.append(hospital_type)
        params.append(f"%{hospital_type}%")

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    cur.execute(
        f"SELECT salary_type, salary_low, salary_high FROM hospital_jobs {where_clause}",
        params,
    )
    rows = cur.fetchall()
    conn.close()

    # conversion assumptions
    WORKDAYS_PER_MONTH = 21.75  # approx 52 weeks * 5 days / 12 months
    HOURS_PER_DAY = 8

    salary_type_counts = {}
    midpoints = []
    excluded = 0
    # per-type midpoints (for optional breakdown)
    per_type_values = {}

    for row in rows:
        stype = row["salary_type"]
        salary_type_counts[stype] = salary_type_counts.get(stype, 0) + 1

        low = row["salary_low"]
        high = row["salary_high"]

        # require numeric bounds
        if low is None or high is None:
            excluded += 1
            continue

        # compute midpoint in original units
        mid = _midpoint(low, high)

        # convert to monthly equivalent where possible
        monthly_eq = None
        if stype == "月薪":
            monthly_eq = mid
        elif stype == "年薪":
            monthly_eq = mid / 12.0
        elif stype == "日薪":
            monthly_eq = mid * WORKDAYS_PER_MONTH
        elif stype == "時薪":
            monthly_eq = mid * HOURS_PER_DAY * WORKDAYS_PER_MONTH
        else:
            # 論件計酬、面議或其他非可換算類型
            monthly_eq = None

        if monthly_eq is not None:
            midpoints.append(monthly_eq)
            per_type_values.setdefault(stype, []).append(monthly_eq)
        else:
            excluded += 1

    if not midpoints:
        return {
            "count": 0,
            "excluded_face_to_face": excluded,
            "min": None,
            "max": None,
            "avg": None,
            "median": None,
            "by_salary_type": salary_type_counts,
            "conversion_applied": False,
            "per_type_stats": {},
        }

    # build per-type summary (min/avg/median/max) for those we converted
    per_type_stats = {}
    for stype, vals in per_type_values.items():
        per_type_stats[stype] = {
            "count": len(vals),
            "min": round(min(vals)),
            "max": round(max(vals)),
            "avg": round(statistics.mean(vals)),
            "median": round(statistics.median(vals)),
        }

    return {
        "count": len(midpoints),
        "excluded_face_to_face": excluded,
        "min": round(min(midpoints)),
        "max": round(max(midpoints)),
        "avg": round(statistics.mean(midpoints)),
        "median": round(statistics.median(midpoints)),
        "by_salary_type": salary_type_counts,
        "conversion_applied": True,
        "per_type_stats": per_type_stats,
    }


def format_salary_stats(stats: dict, label: str = "") -> str:
    """把統計結果組成 LINE 訊息文字

    現在會在可能時把不同薪資類型換算為月薪等值並一併統計，回覆會標註是否做了換算，
    並提供每種薪資類型（若有換算）的簡要統計（count/avg/median）。
    """
    if stats.get("count", 0) == 0:
        # If no numeric samples, try to be more helpful by listing available type counts
        by_type = stats.get('by_salary_type', {})
        if by_type:
            parts = [f"『{label}』目前沒有足夠的可換算月薪樣本可以計算整體統計。\n\n不同薪資類型的記錄數："]
            for t, c in by_type.items():
                parts.append(f"- {t}: {c} 筆")
            parts.append("\n你可以：輸入『顯示 全站 X 薪資』或點選快速選項讓我幫你匯出或嘗試即時抓最新資料。")
            return "\n".join(parts)
        return f"『{label}』目前沒有足夠的月薪資料可以統計薪資行情。"

    lines = [
        f"📊 {label} 薪資行情（已換算為月薪等值並統計，共 {stats['count']} 筆）",
        f"💰 平均薪資：約 {stats['avg']:,} 元/月",
        f"📈 薪資區間：{stats['min']:,} ~ {stats['max']:,} 元/月",
        f"➗ 中位數：{stats['median']:,} 元/月",
    ]

    # show per-type breakdown if available
    per = stats.get('per_type_stats') or {}
    if per:
        lines.append("\n各薪資類型（已換算為月薪等值）摘要：")
        for t, s in per.items():
            lines.append(f"- {t}: 樣本 {s['count']} 筆，平均 {s['avg']:,}，中位 {s['median']:,}，範圍 {s['min']:,}-{s['max']:,}")

    if stats.get("excluded_face_to_face"):
        lines.append(f"\n（另有 {stats['excluded_face_to_face']} 筆為面議或不可換算類型，未納入主統計）")

    # note about conversion assumptions
    if stats.get('conversion_applied'):
        lines.append("\n（說明：年薪/日薪/時薪已換算為月薪等值；換算假設：21.75 工作日/月、8 小時/日）")

    return "\n".join(lines)


if __name__ == "__main__":
    stats = get_salary_stats(keyword="護理師")
    print(format_salary_stats(stats, "護理師"))
