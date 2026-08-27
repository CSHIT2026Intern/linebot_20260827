"""
104 龍蝦小助手 - 護理師薪資落點 PDF 報表產生器

用法：
 python3 generate_pdf.py --db <hospital_jobs.db路徑> --out <輸出pdf路徑> [--region 地區] [--occupation 職業關鍵字]

範例：
 python3 generate_pdf.py --db hospital_jobs.db --out report.pdf --region 中部 --occupation 護理師
 python3 generate_pdf.py --db hospital_jobs.db --out report.pdf --region 台中市 --occupation 藥師
 python3 generate_pdf.py --db hospital_jobs.db --out report.pdf # 不篩地區/職業，全部資料

資料源是 hospital_jobs.db（跟 104-hospital-query skill 共用同一份 SQLite），
不是 Excel。轉檔引擎用 Playwright（headless Chromium 列印成 PDF），
不用 weasyprint，避免 Windows 上還要另外裝 GTK3 Runtime 這個坑。

用法建議：排程（爬蟲跑完）呼叫一次本腳本 -> 存成 latest.pdf ->
LINE Bot 使用者問報表時，直接把 latest.pdf 回傳，不用每次現算。
"""
import sys
import shutil
import argparse
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))


def number(value):
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (ValueError, TypeError):
        return str(value)


FOOTER_TEMPLATE = """
<div style="font-family: 'WenQuanYi Zen Hei'; font-size: 8px; color: #8a8f98; width: 100%; text-align: center;">
 第 <span class="pageNumber"></span> 頁 / 共 <span class="totalPages"></span> 頁
</div>
"""
HEADER_TEMPLATE = "<div></div>"


def render_pdf(html_content: str, out_pdf: Path, base_url: str):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(html_content, wait_until="networkidle")
        page.emulate_media(media="print")
        page.pdf(
            path=str(out_pdf),
            format="A4",
            print_background=True,
            display_header_footer=True,
            header_template=HEADER_TEMPLATE,
            footer_template=FOOTER_TEMPLATE,
            margin={"top": "15mm", "bottom": "15mm", "left": "15mm", "right": "15mm"},
        )
        browser.close()


def main():
    parser = argparse.ArgumentParser(description="產生醫院職缺薪資落點 PDF 報表")
    parser.add_argument("--db", required=True, help="hospital_jobs.db 的路徑")
    parser.add_argument("--out", required=True, help="輸出 PDF 的路徑")
    parser.add_argument("--region", default=None, help="地區，例如「中部」或「台中市」，不給就是全地區")
    parser.add_argument("--occupation", default=None, help="職業關鍵字，例如「護理師」「藥師」，不給就是全職業")
    parser.add_argument("--hospital-level", dest="hospital_level", default=None,
                         help="醫院等級，例如「醫學中心」「區域醫院」「地區醫院」，不給就是全部等級")
    parser.add_argument("--no-ai-fallback", action="store_true",
                         help="關閉「未標明科別」的 AI 補判斷（dept_llm_fallback），純用關鍵字分類，跑更快、不燒 AI 額度")
    args = parser.parse_args()

    db_path = Path(args.db).resolve()
    out_pdf = Path(args.out).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)

    import build_data
    import db_query
    build_data.SRC = str(db_path)
    # db_query.DB_PATH 也要跟著設成同一個 --db 路徑，不然 build_data.py
    # 裡透過 db_query.get_hospital_names_by_region_tier() 做的醫院等級
    # 配對（hospital_level 篩選用的）會去查到 db_query.py 裡寫死的預設
    # 路徑，兩邊資料庫對不起來。
    db_query.DB_PATH = str(db_path)
    data = build_data.build(region=args.region, occupation=args.occupation, hospital_level=args.hospital_level, use_ai_fallback=not args.no_ai_fallback)

    # 篩選條件查不到任何職缺時，不要產出一份每個區塊都空白的 PDF——
    # 那種報表對使用者沒有意義，還可能被誤以為「這個範圍真的沒人在徵」。
    # 印出 NO_DATA 這個標記讓呼叫端（OpenClaw 外掛）知道要改回覆文字。
    if data["total_jobs"] == 0:
        print("NO_DATA")
        print(f"查無資料：地區={data['region']} 職業={data['occupation']} 醫院等級={data['hospital_level']}")
        return

    env = Environment(loader=FileSystemLoader(str(Path(__file__).parent)))
    env.filters["number"] = number
    template = env.get_template("template.html")
    html_content = template.render(**data)

    render_pdf(html_content, out_pdf, base_url=str(Path(__file__).parent))

    latest_path = out_pdf.parent / "latest.pdf"
    shutil.copy(out_pdf, latest_path)

    print(f"完成：{out_pdf}")
    print(f"最新版（固定檔名，供 Bot 直接回傳）：{latest_path}")
    print(f"地區：{data['region']} 職業：{data['occupation']} 醫院等級：{data['hospital_level']}")
    print(f"資料日期：{data['generated_at']}")


if __name__ == "__main__":
    main()
