"""
資料庫查詢模組
------------------
支援薪資分群（年薪、月薪、時薪、面議），並執行先分群、再由薪水高到低排序。
"""

import os
import sqlite3
import statistics
from pathlib import Path

# 用絕對路徑，要跟 crawler.py 裡設定的路徑完全一樣，兩邊才會讀寫同一個資料庫檔案
# 資料庫路徑：優先吃 HOSPITAL_JOBS_DB 環境變數，沒設定就抓「這支檔案
# 所在資料夾底下的 hospital_jobs.db」。不要寫死絕對路徑——換機器、交接、
# demo 的時候寫死的路徑一定會炸。
DB_PATH = os.environ.get(
    "HOSPITAL_JOBS_DB",
    str(Path(__file__).resolve().parent / "hospital_jobs.db"),
)


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def format_salary(salary_type: str, salary_low: int, salary_high: int) -> str:

    if salary_type == "面議":
        return "面議"

    unit_map = {
        "年薪": "元/年",
        "月薪": "元/月",
        "時薪": "元/時",
        "日薪": "元/日",
        "論件計酬": "元/件",
    }

    unit = unit_map.get(
        salary_type,
        "元"
    )

    if salary_low == salary_high:
        return f"{salary_low:,} {unit} 以上"

    return f"{salary_low:,} ~ {salary_high:,} {unit}"


def search_jobs(
    hospital: str = None,
    keyword: str = None,
    location: str = None,
    salary_group: str = None,
    min_salary: int = None,
    limit: int = 20,
    offset: int = 0,
) -> list[dict]:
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

    if salary_group:
        conditions.append("salary_type = ?")
        params.append(salary_group)

    if min_salary is not None:
        conditions.append("salary_type != '面議'")
        conditions.append("salary_high >= ?")
        params.append(min_salary)

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    sql = f"""
        SELECT job_no, hospital_name, job_title, salary_type, salary_low, salary_high,
               location, job_url, appear_date
        FROM hospital_jobs
        {where_clause}
        ORDER BY 
            CASE salary_type
    WHEN '年薪' THEN 1
    WHEN '月薪' THEN 2
    WHEN '日薪' THEN 3
    WHEN '時薪' THEN 4
    WHEN '論件計酬' THEN 5
    WHEN '面議' THEN 6
    ELSE 7
END ASC,
salary_high DESC,
appear_date DESC
        LIMIT ? OFFSET ?
    """
    params.extend([limit, offset])

    cur.execute(sql, params)
    rows = cur.fetchall()
    conn.close()

    return [dict(row) for row in rows]


def count_jobs(
    hospital: str = None,
    keyword: str = None,
    location: str = None,
    salary_group: str = None,
) -> int:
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
    if salary_group:
        conditions.append("salary_type = ?")
        params.append(salary_group)

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    cur.execute(f"SELECT COUNT(*) FROM hospital_jobs {where_clause}", params)
    total = cur.fetchone()[0]
    conn.close()
    return total


def get_hospital_names(keyword: str = None) -> list[str]:
    conn = get_connection()
    cur = conn.cursor()
    if keyword:
        cur.execute(
            "SELECT DISTINCT hospital_name FROM hospital_jobs WHERE hospital_name LIKE ? ORDER BY hospital_name",
            (f"%{keyword}%",),
        )
    else:
        cur.execute("SELECT DISTINCT hospital_name FROM hospital_jobs ORDER BY hospital_name")
    names = [row["hospital_name"] for row in cur.fetchall()]
    conn.close()
    return names


def get_job_by_no(job_no: str) -> dict | None:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM hospital_jobs WHERE job_no = ?", (job_no,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def format_job_summary(job: dict) -> str:

    salary_text = format_salary(
        job["salary_type"],
        job["salary_low"],
        job["salary_high"]
    )

    return (
        f"🏥 {job['hospital_name']}\n"
        f"📋 {job['job_title']}\n"
        f"💰 {salary_text}\n"
        f"🏷️ 薪資類型：{job['salary_type']}\n"
        f"📍 {job['location']}\n"
        f"🔗 {job['job_url']}"
    )


# ---------------------------------------------------------
# 薪資分布報表（依醫院分組，涵蓋所有薪資類型）
# ---------------------------------------------------------

HOURLY_TO_MONTHLY_HOURS = 172   # 時薪 → 月薪等值：乘以這個月工時基準（台灣勞基法常用值）
DAILY_TO_MONTHLY_DAYS = 22      # 日薪 → 月薪等值：乘以這個月工作天數基準
NON_CONVERTIBLE_SALARY_TYPES = {"面議", "論件計酬"}  # 無法換算成月薪等值的類型


def convert_to_monthly_equivalent(salary_type: str, low: int, high: int):
    """把單筆職缺的薪資換算成「月薪等值」，方便不同薪資類型放在同一基準比較。
    回傳 None 代表無法換算（面議/論件計酬），呼叫端要把這種情況另外處理，
    不能當作 0 或忽略，要讓使用者知道「這幾筆存在，只是没被算進統計」。"""
    if salary_type in NON_CONVERTIBLE_SALARY_TYPES:
        return None
    mid = (low + high) / 2 if high > 0 else low
    if salary_type == "月薪":
        return mid
    elif salary_type == "時薪":
        return mid * HOURLY_TO_MONTHLY_HOURS
    elif salary_type == "日薪":
        return mid * DAILY_TO_MONTHLY_DAYS
    elif salary_type == "年薪":
        return mid / 12
    return None


def get_salary_distribution_by_hospital(
    keyword: str = None,
    hospital_names: list = None,
    location: str = None,
) -> list:
    """
    依醫院分組，計算薪資分布統計（已用月薪等值換算，涵蓋月薪/時薪/日薪/年薪
    所有類型；面議/論件計酬會被記錄在 excluded_count，但不會憑空消失）。

    這個函式不需要傳 db_path，用的是本檔案開頭的 DB_PATH，呼叫方式：
        get_salary_distribution_by_hospital(keyword="護理師")
        get_salary_distribution_by_hospital()  # 完全不篩選，全部資料都算

    hospital_names 參數：如果要限定查特定醫院，一定要先用
    get_hospital_names() 撈出資料庫裡真實存在的名稱，不要用憑印象/背出來的
    醫院名單，名稱對不上會導致資料被漏掉、卻誤判成「這間醫院沒有職缺」。

    回傳 list of dict，每筆：
        {
            "hospital_name": str,
            "count": 納入統計的筆數,
            "excluded_count": 面議/論件計酬 的筆數,
            "by_salary_type": {"月薪": 3, "時薪": 1, ...},
            "avg": 平均月薪等值 (或 None),
            "median": 中位數月薪等值 (或 None),
            "min": 最低月薪等值 (或 None),
            "max": 最高月薪等值 (或 None),
        }
        依 avg 由高到低排序，沒有可用數字的醫院排最後。
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = []
    params = []
    if keyword:
        conditions.append("job_title LIKE ?")
        params.append(f"%{keyword}%")
    if location:
        conditions.append("location LIKE ?")
        params.append(f"%{location}%")
    if hospital_names:
        placeholders = ",".join("?" for _ in hospital_names)
        conditions.append(f"hospital_name IN ({placeholders})")
        params.extend(hospital_names)

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    cur.execute(
        f"SELECT hospital_name, salary_type, salary_low, salary_high FROM hospital_jobs {where_clause}",
        params,
    )
    rows = cur.fetchall()
    conn.close()

    by_hospital = {}
    for row in rows:
        h = row["hospital_name"]
        by_hospital.setdefault(h, {"values": [], "excluded": 0, "type_counts": {}})
        by_hospital[h]["type_counts"][row["salary_type"]] = (
            by_hospital[h]["type_counts"].get(row["salary_type"], 0) + 1
        )
        monthly_eq = convert_to_monthly_equivalent(row["salary_type"], row["salary_low"], row["salary_high"])
        if monthly_eq is None:
            by_hospital[h]["excluded"] += 1
        else:
            by_hospital[h]["values"].append(monthly_eq)

    result = []
    for hospital_name, data in by_hospital.items():
        values = data["values"]
        entry = {
            "hospital_name": hospital_name,
            "count": len(values),
            "excluded_count": data["excluded"],
            "by_salary_type": data["type_counts"],
        }
        if values:
            entry["avg"] = round(sum(values) / len(values))
            entry["median"] = round(statistics.median(values))
            entry["min"] = round(min(values))
            entry["max"] = round(max(values))
        else:
            entry["avg"] = entry["median"] = entry["min"] = entry["max"] = None
        result.append(entry)

    result.sort(key=lambda x: (x["avg"] is None, -(x["avg"] or 0)))
    return result


# ---------------------------------------------------------
# 醫院評鑑等級（醫學中心/區域醫院/地區醫院）
# ---------------------------------------------------------
# 這份資料 104 完全沒有，是另外接的官方公開資料：
# 衛生福利部評鑑合格之醫院名單（政府資料開放平台 / 勞動部提供）
# https://data.gov.tw/dataset/6271
# 對照邏輯寫在同資料夾的 hospital_tier.py，這裡只是包一層方便呼叫

REGION_COUNTY_MAP = {
    "北部": ["臺北市", "台北市", "新北市", "基隆市", "桃園市", "新竹市", "新竹縣", "宜蘭縣"],
    "中部": ["臺中市", "台中市", "彰化縣", "南投縣", "雲林縣", "苗栗縣"],
    "南部": ["臺南市", "台南市", "高雄市", "屏東縣", "嘉義市", "嘉義縣"],
    "東部": ["花蓮縣", "臺東縣", "台東縣"],
}


def get_hospital_names_by_region_tier(region: str = None, tier: str = None) -> dict:
    """
    依地區（北部/中部/南部/東部）跟評鑑等級（醫學中心/區域醫院/地區醫院），
    找出資料庫裡符合條件的真實醫院名稱清單。

    用法：
        get_hospital_names_by_region_tier(region="中部", tier="醫學中心")

    回傳：
        {
            "hospital_names": [符合條件、且在資料庫裡真實存在的醫院名稱, ...],
            "unmatched_count": 資料庫裡有職缺、但比對不到評鑑等級的醫院數量
                                （這個數字不能忽略不提，代表報表有一部分資料
                                缺漏，要讓使用者知道）
        }
    """
    from hospital_tier import build_hospital_tier_map

    db_names = get_hospital_names()
    tier_map = build_hospital_tier_map(db_names)

    counties = REGION_COUNTY_MAP.get(region) if region else None

    matched_names = []
    for db_name, info in tier_map["matched"].items():
        if tier and info["tier"] != tier:
            continue
        if counties and info["county"] not in counties:
            continue
        matched_names.append(db_name)

    return {
        "hospital_names": matched_names,
        "unmatched_count": len(tier_map["unmatched"]),
    }


# ---------------------------------------------------------
# BI / 薪資統計分析
# ---------------------------------------------------------

def get_salary_stats(
    keyword: str = None,
    hospital: str = None,
    location: str = None,
    salary_type: str = "月薪",
) -> dict:
    """
    計算符合條件的職缺，薪資分布的統計數字（平均、中位數、最低、最高、四分位）。

    重要：預設只統計 salary_type="月薪" 的職缺，因為把時薪、月薪、年薪混在一起算
    平均沒有意義（時薪 220 元跟月薪 45000 元不能放一起比）。想比較別種薪資類型，
    自己把 salary_type 換掉即可。

    用薪資「中點」（(salary_low + salary_high) / 2）當作每筆職缺的代表數字去算統計，
    面議的職缺會被排除（沒有實際數字可以算）。

    回傳：
        {
            "count": 符合條件的筆數,
            "min": 最低,
            "max": 最高,
            "avg": 平均,
            "median": 中位數,
            "p25": 第25百分位,
            "p75": 第75百分位,
        }
        如果符合條件的筆數是 0，回傳 {"count": 0}，其他欄位不會出現，呼叫端要自己判斷。
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = ["salary_type = ?"]
    params = [salary_type]

    if keyword:
        conditions.append("job_title LIKE ?")
        params.append(f"%{keyword}%")
    if hospital:
        conditions.append("hospital_name LIKE ?")
        params.append(f"%{hospital}%")
    if location:
        conditions.append("location LIKE ?")
        params.append(f"%{location}%")

    where_clause = "WHERE " + " AND ".join(conditions)
    cur.execute(f"SELECT salary_low, salary_high FROM hospital_jobs {where_clause}", params)
    rows = cur.fetchall()
    conn.close()

    if not rows:
        return {"count": 0}

    midpoints = sorted((row["salary_low"] + row["salary_high"]) / 2 for row in rows)
    n = len(midpoints)

    result = {
        "count": n,
        "min": int(min(midpoints)),
        "max": int(max(midpoints)),
        "avg": round(sum(midpoints) / n),
        "median": round(statistics.median(midpoints)),
    }

    if n >= 4:
        quartiles = statistics.quantiles(midpoints, n=4)
        result["p25"] = round(quartiles[0])
        result["p75"] = round(quartiles[2])
    else:
        # 樣本數太少（少於 4 筆），四分位數字沒有統計意義，就不提供
        result["p25"] = None
        result["p75"] = None

    return result


def get_salary_percentile(
    salary_value: int,
    keyword: str = None,
    hospital: str = None,
    location: str = None,
    salary_type: str = "月薪",
) -> dict:
    """
    給一個薪資數字，算出它在符合條件的職缺裡贏過多少百分比。
    用途：使用者問「我護理師薪水4萬5，算高嗎」這種「我的薪水落點」問題。

    回傳：
        {"count": 符合條件的總筆數, "percentile": 贏過幾%的職缺（0~100）}
        如果符合條件的筆數是 0，回傳 {"count": 0}
    """
    conn = get_connection()
    cur = conn.cursor()

    conditions = ["salary_type = ?"]
    params = [salary_type]

    if keyword:
        conditions.append("job_title LIKE ?")
        params.append(f"%{keyword}%")
    if hospital:
        conditions.append("hospital_name LIKE ?")
        params.append(f"%{hospital}%")
    if location:
        conditions.append("location LIKE ?")
        params.append(f"%{location}%")

    where_clause = "WHERE " + " AND ".join(conditions)
    cur.execute(f"SELECT salary_low, salary_high FROM hospital_jobs {where_clause}", params)
    rows = cur.fetchall()
    conn.close()

    if not rows:
        return {"count": 0}

    midpoints = [(row["salary_low"] + row["salary_high"]) / 2 for row in rows]
    n = len(midpoints)
    beaten = sum(1 for m in midpoints if m <= salary_value)
    percentile = round(beaten / n * 100)

    return {"count": n, "percentile": percentile}


def format_salary_stats(stats: dict, label: str = "") -> str:
    """把 get_salary_stats() 的結果轉成 LINE 訊息用的文字。"""
    if stats["count"] == 0:
        return f"沒有找到符合條件的{label}薪資資料，換個關鍵字試試看。"

    lines = [f"📊 {label}薪資統計（共 {stats['count']} 筆月薪職缺）"]
    lines.append(f"最低：{stats['min']:,} 元")
    lines.append(f"最高：{stats['max']:,} 元")
    lines.append(f"平均：{stats['avg']:,} 元")
    lines.append(f"中位數：{stats['median']:,} 元")
    if stats["p25"] is not None:
        lines.append(f"前 25%：{stats['p75']:,} 元以上")
        lines.append(f"後 25%：{stats['p25']:,} 元以下")
    return "\n".join(lines)


def format_salary_percentile(result: dict, salary_value: int, label: str = "") -> str:
    """把 get_salary_percentile() 的結果轉成 LINE 訊息用的文字。"""
    if result["count"] == 0:
        return f"沒有找到符合條件的{label}薪資資料，沒辦法幫你比較，換個關鍵字試試看。"

    pct = result["percentile"]
    return (
        f"你的薪水 {salary_value:,} 元，在 {result['count']} 筆{label}月薪職缺中，"
        f"打敗了 {pct}% 的職缺（換句話說，有 {100 - pct}% 的職缺開的薪水比你高）。"
    )


if __name__ == "__main__":
    print("=== 測試：綜合查詢（看先分群、再薪水高到低的排序效果） ===")
    for job in search_jobs(limit=15):
        print(format_job_summary(job))
        print("---")
