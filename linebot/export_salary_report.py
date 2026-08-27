"""
薪資分布報表 xlsx 匯出腳本
------------------
用法：
    python3 export_salary_report.py <db_path> <keyword> <output_path> [location]

產出兩個分頁：
    - raw_data：每一筆職缺的原始資料 + 月薪等值換算（用公式計算，不是寫死數字）
    - summary_by_hospital：依醫院分組的統計（用 COUNTIFS/AVERAGEIFS 等公式，
      引用 raw_data 分頁，資料源頭改變時會自動重新計算）

換算公式跟假設，都寫在 raw_data 分頁最上面的「假設」區塊，報表使用者一眼就
看得到，不是藏在程式碼裡的黑盒子。
"""

import sys
import sqlite3
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.chart import BarChart, LineChart, PieChart, Reference


def build_overview_export(db_path, output_path, keyword=None, hospital_names=None, location=None):
    """
    產出「總覽報表」，適合資料量大、沒有特定篩選（例如使用者問「全部」）的情境。
    跟 build_report() 不同：build_report() 是依醫院比較薪資，這個函式是給整體
    市場概況，包含三張圖：
        1. 薪資類型分布（月薪/時薪/日薪/年薪/面議/論件計酬 各幾筆）
        2. 各縣市職缺數量排行
        3. 每月新增職缺趨勢

    分頁：raw_data（原始資料）+ overview（三個統計表+三張圖）
    """
    rows = fetch_raw_rows(db_path, keyword=keyword, hospital_names=hospital_names, location=location)

    wb = Workbook()
    ws = wb.active
    ws.title = "raw_data"

    headers = ["job_no", "hospital_name", "job_title", "salary_type",
               "salary_low", "salary_high", "location", "job_url", "appear_date", "county", "year_month"]
    for col_idx, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col_idx, value=h)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL

    data_start_row = 2
    for i, row in enumerate(rows):
        r = data_start_row + i
        ws.cell(row=r, column=1, value=row["job_no"])
        ws.cell(row=r, column=2, value=row["hospital_name"])
        ws.cell(row=r, column=3, value=row["job_title"])
        ws.cell(row=r, column=4, value=row["salary_type"])
        ws.cell(row=r, column=5, value=row["salary_low"])
        ws.cell(row=r, column=6, value=row["salary_high"])
        ws.cell(row=r, column=7, value=row["location"])
        ws.cell(row=r, column=8, value=row["job_url"])
        ws.cell(row=r, column=9, value=row["appear_date"])
        # county：用公式從 location 取前3個字（台灣縣市名稱固定3個字，例如「台北市」「彰化縣」）
        ws.cell(row=r, column=10, value=f"=LEFT(G{r},3)")
        # year_month：appear_date 是 YYYYMMDD 字串，取前6碼變成 YYYYMM
        ws.cell(row=r, column=11, value=f"=LEFT(I{r},6)")

    data_end_row = data_start_row + len(rows) - 1
    for col in ws.columns:
        max_len = max((len(str(c.value)) for c in col if c.value is not None), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)

    # ============ 分頁 2：overview ============
    ws2 = wb.create_sheet("overview")
    salary_type_range = f"raw_data!$D$2:$D${data_end_row}"
    county_range = f"raw_data!$J$2:$J${data_end_row}"
    yearmonth_range = f"raw_data!$K$2:$K${data_end_row}"

    # --- 表格 A：薪資類型分布 ---
    ws2["A1"] = "薪資類型分布"
    ws2["A1"].font = Font(name=FONT_NAME, bold=True, size=13)
    salary_types = ["月薪", "時薪", "日薪", "年薪", "面議", "論件計酬"]
    ws2.cell(row=2, column=1, value="salary_type").font = HEADER_FONT
    ws2.cell(row=2, column=1).fill = HEADER_FILL
    ws2.cell(row=2, column=2, value="count").font = HEADER_FONT
    ws2.cell(row=2, column=2).fill = HEADER_FILL
    for i, st in enumerate(salary_types):
        r = 3 + i
        ws2.cell(row=r, column=1, value=st)
        ws2.cell(row=r, column=2, value=f'=COUNTIF({salary_type_range},A{r})')

    pie = PieChart()
    pie.title = "薪資類型分布"
    pie_data = Reference(ws2, min_col=2, min_row=2, max_row=2 + len(salary_types))
    pie_labels = Reference(ws2, min_col=1, min_row=3, max_row=2 + len(salary_types))
    pie.add_data(pie_data, titles_from_data=True)
    pie.set_categories(pie_labels)
    pie.height, pie.width = 8, 12
    ws2.add_chart(pie, "D2")

    # --- 表格 B：各縣市職缺數量排行 ---
    # 用 Python 先找出資料裡實際出現過的縣市（不是憑空列22縣市，資料沒有的
    # 縣市列出來也是0，沒意義），但 count 本身仍然是公式、會隨資料更新
    counties_in_data = sorted({row["location"][:3] for row in rows if row["location"]})

    section_b_start = 3 + len(salary_types) + 2
    ws2.cell(row=section_b_start, column=1, value="各縣市職缺數量").font = Font(name=FONT_NAME, bold=True, size=13)
    header_row_b = section_b_start + 1
    ws2.cell(row=header_row_b, column=1, value="county").font = HEADER_FONT
    ws2.cell(row=header_row_b, column=1).fill = HEADER_FILL
    ws2.cell(row=header_row_b, column=2, value="count").font = HEADER_FONT
    ws2.cell(row=header_row_b, column=2).fill = HEADER_FILL

    for i, county in enumerate(counties_in_data):
        r = header_row_b + 1 + i
        ws2.cell(row=r, column=1, value=county)
        ws2.cell(row=r, column=2, value=f'=COUNTIF({county_range},A{r})')

    county_end_row = header_row_b + len(counties_in_data)
    bar = BarChart()
    bar.type = "bar"  # 橫向長條圖，縣市名稱多的時候比較好讀
    bar.title = "各縣市職缺數量"
    bar_data = Reference(ws2, min_col=2, min_row=header_row_b, max_row=county_end_row)
    bar_cats = Reference(ws2, min_col=1, min_row=header_row_b + 1, max_row=county_end_row)
    bar.add_data(bar_data, titles_from_data=True)
    bar.set_categories(bar_cats)
    bar.height, bar.width = 10, 14
    bar.x_axis.delete = False
    bar.y_axis.delete = False
    ws2.add_chart(bar, f"D{section_b_start}")

    # --- 表格 C：每月新增職缺趨勢 ---
    yearmonths_in_data = sorted({row["appear_date"][:6] for row in rows if row["appear_date"]})

    section_c_start = county_end_row + 3
    ws2.cell(row=section_c_start, column=1, value="每月新增職缺趨勢").font = Font(name=FONT_NAME, bold=True, size=13)
    header_row_c = section_c_start + 1
    ws2.cell(row=header_row_c, column=1, value="year_month").font = HEADER_FONT
    ws2.cell(row=header_row_c, column=1).fill = HEADER_FILL
    ws2.cell(row=header_row_c, column=2, value="count").font = HEADER_FONT
    ws2.cell(row=header_row_c, column=2).fill = HEADER_FILL

    for i, ym in enumerate(yearmonths_in_data):
        r = header_row_c + 1 + i
        ws2.cell(row=r, column=1, value=ym)
        ws2.cell(row=r, column=2, value=f'=COUNTIF({yearmonth_range},A{r})')

    ym_end_row = header_row_c + len(yearmonths_in_data)
    line = LineChart()
    line.title = "每月新增職缺趨勢"
    line_data = Reference(ws2, min_col=2, min_row=header_row_c, max_row=ym_end_row)
    line_cats = Reference(ws2, min_col=1, min_row=header_row_c + 1, max_row=ym_end_row)
    line.add_data(line_data, titles_from_data=True)
    line.set_categories(line_cats)
    line.height, line.width = 8, 14
    line.x_axis.delete = False
    line.y_axis.delete = False
    ws2.add_chart(line, f"D{section_c_start}")

    for col_letter in ["A", "B"]:
        ws2.column_dimensions[col_letter].width = 18

    wb.save(output_path)
    print(f"已產出總覽報表：{output_path}（共 {len(rows)} 筆資料，"
          f"{len(counties_in_data)} 個縣市，{len(yearmonths_in_data)} 個月份）")

# 換算邏輯直接沿用 db_query.py 那份，不要在這裡重複寫一份，避免以後兩邊
# 各自修改、換算結果對不上（這正是之前分頭開發時發生過的問題）
from db_query import convert_to_monthly_equivalent

FONT_NAME = "Arial"
HEADER_FILL = PatternFill(start_color="028090", end_color="028090", fill_type="solid")
HEADER_FONT = Font(name=FONT_NAME, bold=True, color="FFFFFF")
ASSUMPTION_FILL = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")


def fetch_raw_rows(db_path, keyword=None, hospital_names=None, location=None):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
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
        f"""SELECT job_no, hospital_name, job_title, salary_type, salary_low,
                   salary_high, location, job_url, appear_date
            FROM hospital_jobs {where_clause} ORDER BY hospital_name""",
        params,
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def build_report(db_path, keyword, output_path, hospital_names=None, location=None):
    rows = fetch_raw_rows(db_path, keyword=keyword, hospital_names=hospital_names, location=location)

    wb = Workbook()

    # ============ 分頁 1：raw_data ============
    ws = wb.active
    ws.title = "raw_data"

    # 假設區塊（黃底標示，人一看就知道是可調整的參數）
    ws["A1"] = "換算假設（可調整，改這裡的數字，下面公式會自動重算）"
    ws["A1"].font = Font(name=FONT_NAME, bold=True)
    assumptions = [
        ("時薪→月薪等值 月工時基準", 172, "B2"),
        ("日薪→月薪等值 月工作天數基準", 22, "B3"),
    ]
    ws["A2"] = "時薪換算月工時基準（小時）"
    ws["B2"] = 172
    ws["A3"] = "日薪換算月工作天數基準（天）"
    ws["B3"] = 22
    for cell in ["A2", "B2", "A3", "B3"]:
        ws[cell].fill = ASSUMPTION_FILL
        ws[cell].font = Font(name=FONT_NAME)
    ws["A4"] = "年薪換算：年薪 ÷ 12　|　面議、論件計酬：無法換算，排除於統計外（但仍列在下表中，count_flag 標示為排除）"
    ws["A4"].font = Font(name=FONT_NAME, italic=True, size=9)

    headers = [
        "job_no", "hospital_name", "job_title", "salary_type",
        "salary_low", "salary_high", "monthly_equivalent", "included_in_stats",
        "location", "job_url", "appear_date",
    ]
    header_row = 6
    for col_idx, h in enumerate(headers, start=1):
        c = ws.cell(row=header_row, column=col_idx, value=h)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL

    data_start_row = header_row + 1
    for i, row in enumerate(rows):
        r = data_start_row + i
        ws.cell(row=r, column=1, value=row["job_no"])
        ws.cell(row=r, column=2, value=row["hospital_name"])
        ws.cell(row=r, column=3, value=row["job_title"])
        ws.cell(row=r, column=4, value=row["salary_type"])
        ws.cell(row=r, column=5, value=row["salary_low"])
        ws.cell(row=r, column=6, value=row["salary_high"])

        # monthly_equivalent：用公式呈現換算邏輯，引用假設區塊的 B2/B3，
        # 不是把 Python 算好的數字直接寫死進去
        mid_expr = f"IF(F{r}>0,(E{r}+F{r})/2,E{r})"
        formula = (
            f'=IF(D{r}="月薪",{mid_expr},'
            f'IF(D{r}="時薪",{mid_expr}*$B$2,'
            f'IF(D{r}="日薪",{mid_expr}*$B$3,'
            f'IF(D{r}="年薪",{mid_expr}/12,'
            f'""))))'
        )
        ws.cell(row=r, column=7, value=formula)

        included_formula = f'=IF(G{r}="","排除（面議/論件計酬）","納入統計")'
        ws.cell(row=r, column=8, value=included_formula)

        ws.cell(row=r, column=9, value=row["location"])
        ws.cell(row=r, column=10, value=row["job_url"])
        ws.cell(row=r, column=11, value=row["appear_date"])

    data_end_row = data_start_row + len(rows) - 1

    for col in ws.columns:
        max_len = max((len(str(c.value)) for c in col if c.value is not None), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 45)

    # ============ 分頁 2：summary_by_hospital ============
    ws2 = wb.create_sheet("summary_by_hospital")

    # 依「平均月薪等值」由高到低排序，而不是按醫院名稱排序——這是報表的
    # 重點欄位，使用者最在意的是「哪些醫院薪水比較高」，排序要對這件事有幫助
    def hospital_avg_for_sort(hospital_name):
        values = []
        for row in rows:
            if row["hospital_name"] != hospital_name:
                continue
            monthly_eq = convert_to_monthly_equivalent(row["salary_type"], row["salary_low"], row["salary_high"])
            if monthly_eq is not None:
                values.append(monthly_eq)
        # 沒有任何可用數字的醫院排最後面（用負無窮大讓它排序時墊底）
        return sum(values) / len(values) if values else float("-inf")

    hospitals = sorted({row["hospital_name"] for row in rows}, key=hospital_avg_for_sort, reverse=True)

    headers2 = ["hospital_name", "count", "excluded_count", "avg", "median", "min", "max"]
    for col_idx, h in enumerate(headers2, start=1):
        c = ws2.cell(row=1, column=col_idx, value=h)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL

    raw_range = f"raw_data!$B${data_start_row}:$B${data_end_row}"
    mid_range = f"raw_data!$G${data_start_row}:$G${data_end_row}"

    for i, hospital in enumerate(hospitals):
        r = i + 2
        ws2.cell(row=r, column=1, value=hospital)

        # 注意：COUNTIFS 搭配 "<>" 判斷「不是空白」，對「公式回傳空字串」的儲存格會誤判
        # （回傳"" 的儲存格不算真正的空白，"<>" 還是會把它算進去），改用
        # SUMPRODUCT + ISNUMBER 才能正確只算出「真的有數字」的筆數
        count_formula = f'=SUMPRODUCT(({raw_range}=A{r})*ISNUMBER({mid_range}))'
        ws2.cell(row=r, column=2, value=count_formula)
        ws2.cell(row=r, column=3, value=f'=COUNTIF({raw_range},A{r})-B{r}')
        ws2.cell(row=r, column=4, value=f'=IFERROR(ROUND(AVERAGEIFS({mid_range},{raw_range},A{r}),0),"")')

        # median 用陣列公式（傳統 CSE array formula，相容於 Excel 與 LibreOffice，
        # 不是新版的 spilling function，不會有相容性問題）
        median_formula = f'=IFERROR(ROUND(MEDIAN(IF({raw_range}=A{r},{mid_range})),0),"")'
        ws2.cell(row=r, column=5, value=ArrayFormula(f"E{r}", median_formula))

        ws2.cell(row=r, column=6, value=f'=IFERROR(ROUND(_xlfn.MINIFS({mid_range},{raw_range},A{r}),0),"")')
        ws2.cell(row=r, column=7, value=f'=IFERROR(ROUND(_xlfn.MAXIFS({mid_range},{raw_range},A{r}),0),"")')

    for col in ws2.columns:
        ws2.column_dimensions[col[0].column_letter].width = 16
    ws2.column_dimensions["A"].width = 30

    # ============ 圖表：各醫院平均/中位數薪資比較 ============
    # 用 openpyxl 原生圖表，不是貼圖片，資料改了圖表會自動跟著更新
    last_row = len(hospitals) + 1  # +1 因為第 1 列是表頭
    if len(hospitals) > 0:
        chart = BarChart()
        chart.type = "col"
        chart.title = "各醫院薪資比較（月薪等值）"
        chart.y_axis.title = "薪資（元）"
        chart.x_axis.title = "醫院"
        # 明確設定座標軸要顯示，不要留給 Excel 自己猜——openpyxl 常見的相容性
        # 陷阱：不明確設定 delete=False 時，LibreOffice 會自動顯示座標軸，
        # 但正牌 Excel 有時候會把它當成「沒設定=隱藏」，導致打開檔案座標軸
        # 標籤消失，這正是這次遇到的問題
        chart.x_axis.delete = False
        chart.y_axis.delete = False
        chart.height = 10
        chart.width = max(20, len(hospitals) * 1.5)  # 醫院數多時圖表自動加寬，避免擠成一團

        # avg（D欄）、median（E欄）兩個數列一起比較
        data = Reference(ws2, min_col=4, max_col=5, min_row=1, max_row=last_row)
        categories = Reference(ws2, min_col=1, min_row=2, max_row=last_row)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(categories)

        anchor_row = last_row + 3
        ws2.add_chart(chart, f"A{anchor_row}")

    wb.save(output_path)
    print(f"已產出：{output_path}（共 {len(rows)} 筆原始資料，{len(hospitals)} 間醫院）")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("用法：python3 export_salary_report.py <db_path> <keyword> <output_path> [location]")
        sys.exit(1)
    db_path, keyword, output_path = sys.argv[1], sys.argv[2], sys.argv[3]
    location = sys.argv[4] if len(sys.argv) > 4 else None
    build_report(db_path, keyword, output_path, location=location)
