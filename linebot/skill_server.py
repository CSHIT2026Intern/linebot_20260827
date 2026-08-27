"""
Skill server：104 醫院職缺／薪資 LINE Bot 後端 （v2 完整重構）
================================================================

舊版架構的問題（v1）：
  每次使用者問問題，都讓 LLM「現場生一句 SQL」直接執行。
  這造成三個實際症狀：
    1. 為了讓 SQL 符合「薪資型態過濾」「日期格式」等規則，程式會反覆
       重問 LLM，最壞情況一個問題要打到 7~8 次 Azure OpenAI API，
       導致回覆時間過長，超過 LINE reply token 的 30 秒時限
       → 使用者「偶爾收不到任何回覆」。
    2. LLM 生成的 SQL 只是單純取 (salary_low+salary_high)/2 當薪資，
       完全沒有時薪／日薪／年薪 → 月薪等值換算，統計數字容易失真。
    3. 沒有主題過濾，離題問題也會被丟進 LLM 嘗試生 SQL。

新版架構（v2）：
  1. 主題快速過濾（純關鍵字比對，不呼叫任何 LLM／DB）
     → 離題問題直接秒回，不會誤答。
  2. 意圖分類（LLM 只呼叫「一次」，只負責「選功能＋填參數」，
     不負責寫 SQL 或算薪資）。
  3. 依分類結果直接呼叫 db_query.py 裡已經寫好、邏輯正確、
     測試過的函式（search_jobs / get_salary_stats /
     get_salary_percentile / get_salary_distribution_by_hospital /
     get_hospital_names / get_job_by_no）。
  4. 需要「全部」「匯出」的資料改用 pandas 存成 Excel，
     不會把幾百筆資料硬塞進一則 LINE 訊息。

⚠️ 尚未解決、需要在 app.py（LINE webhook 那端）處理的事：
  LINE 的 reply token 大約 30 秒後失效。這支檔案已經把單次請求壓到
  最多 1 次 LLM 呼叫，正常情況下應該遠低於 30 秒，但仍建議在 app.py
  收到 webhook 時先用 reply_message 回「查詢中，請稍候...」，
  實際查詢結果改用 push_message 補送，徹底避免邊際情況造成超時。
  另外，Excel 匯出目前只會回傳「本機檔案路徑」，LINE 使用者無法直接
  下載——如果要讓使用者能拿到檔案，app.py 那端需要把檔案上傳到某個
  可公開存取的地方（例如雲端硬碟／自架靜態檔案伺服器），
  再把連結透過 push_message 傳給使用者。
"""
from flask import Flask, request, jsonify
import os
import re
import json
import datetime
from typing import Dict, Any, Optional, List, Tuple

from dotenv import load_dotenv
from openai import AzureOpenAI
import pandas as pd
from openpyxl import Workbook

# Use the specialized report builder (includes openpyxl charts)
import export_salary_report

import db_query as dq

load_dotenv()

app = Flask(__name__)

EXPORT_DIR = os.environ.get(
    'OPENCLAW_EXPORT_DIR',
    os.path.join(os.path.expanduser('~'), '.openclaw', 'workspace', 'exports'),
)

VALID_SALARY_TYPES = {"年薪", "月薪", "日薪", "時薪", "論件計酬", "面議"}


# ---------------------------------------------------------
# Step 1：主題快速過濾（不呼叫 LLM／DB，離題問題直接擋掉）
# ---------------------------------------------------------

RELEVANT_KEYWORDS = [
    '薪', '職缺', '工作', '職位', '醫院', '護理', '藥師', '藥劑師', '醫師',
    '技術師', '徵才', '招募', '待遇', '薪水', '薪資', '時薪', '月薪', '日薪',
    '年薪', '面議', '論件計酬', '門診', '病房', '診所', '衛生所', '職等',
    '職務', '醫檢', '放射師', '營養師', '社工', '看護', '照服', '104',
]

HELP_KEYWORDS = ['你好', '哈囉', '嗨', 'hello', 'hi', '怎麼用', '功能', '說明', '能做什麼', '可以做什麼', '幫助', 'help']

HELP_TEXT = (
    "我是「醫院職缺薪資查詢小幫手」，可以幫你查 104 上醫院的職缺與薪資資訊，例如：\n"
    "• 查職缺：「台北 護理師 職缺」「XX醫院 藥師」\n"
    "• 查薪資統計：「護理師 平均薪資」「藥師月薪中位數」\n"
    "• 查薪資落點：「我護理師月薪4萬5算高嗎」\n"
    "• 比較醫院：「各醫院護理師薪資比較」\n"
    "• 查醫院清單：「有哪些醫院」\n"
    "• 匯出資料：在查詢後面加「匯出」或直接說「全部」\n"
)

OFF_TOPIC_TEXT = (
    "我是醫院職缺薪資查詢小幫手，只能回答與「醫院職缺／薪資」相關的問題喔，"
    "換個問題問我看看吧！輸入「說明」可以看範例。"
)


def _topic_precheck(text: str) -> Optional[str]:
    """回傳 None 表示放行，可以繼續往下走意圖分類；
    否則回傳應該直接回覆使用者的文字（不會再呼叫 LLM／DB）。
    """
    if not text:
        return '請提供查詢問題。'
    if any(k in text for k in RELEVANT_KEYWORDS):
        return None
    s = text.lower()
    if any(k in s for k in HELP_KEYWORDS):
        return HELP_TEXT
    return OFF_TOPIC_TEXT


# ---------------------------------------------------------
# Step 2：意圖分類（LLM 只做「選功能＋填參數」，單次呼叫）
# ---------------------------------------------------------

FUNCTION_SPECS = """
可用功能（intent）清單，你只能從裡面選一個，絕對不能自己編造功能名稱或欄位：

1. search_jobs — 依條件搜尋職缺列表
   args: hospital(醫院名稱關鍵字,可空), keyword(職稱關鍵字,可空), location(地點關鍵字,可空),
         salary_group(限定薪資型態，只能是 "年薪"/"月薪"/"日薪"/"時薪"/"論件計酬"/"面議" 其中之一，可空),
         min_salary(最低薪資門檻的整數，可空)

2. salary_stats — 計算薪資統計（平均/中位數/最低/最高/四分位）
   args: keyword(職稱關鍵字,可空), hospital(醫院名稱,可空), location(地點,可空),
         salary_type(只能是 "年薪"/"月薪"/"日薪"/"時薪" 其中之一，預設 "月薪")

3. salary_percentile — 使用者想知道「自己/某個薪資數字」在整體職缺裡的排名位置
   （關鍵字例如：薪資落點、薪水落點、算不算高、贏過多少%、輸給多少人）
   args: salary_value(整數。使用者問題裡如果有明確講出薪資數字就填那個數字；
         沒有講出具體數字也沒關係，這個欄位可以留空/省略，不要因為問題裡
         沒有數字就改選其他 intent），keyword(可空), hospital(可空), location(可空),
         salary_type(同上，預設 "月薪")
   ⚠️ 重要：只要問題語意是在問「薪資落點」「算不算高」這類『排名位置』的問題，
   就一律選 salary_percentile，即使句子裡完全沒出現任何數字也一樣——
   沒給數字的情況系統會自動回問使用者要他補充，這是設計好的正常流程，
   不是你要迴避的錯誤，你不需要、也不能因為缺數字就自己改判成別的 intent
   （尤其不要因為句子裡出現「各醫院」「各醫學中心」這種字眼就跳去選
   salary_distribution——那個字眼只是在講「範圍」，不代表使用者要的是
   「跨醫院比較」，語意判斷要以「落點/算不算高」這類個人排名字眼為準）。

4. salary_distribution — 依醫院分組比較薪資（已換算成月薪等值）
   用途是使用者明確想「比較不同醫院之間薪水高低」（關鍵字例如：哪些醫院薪水
   比較高、各醫院薪資比較、醫院排名），而不是想知道某個薪資數字的排名位置——
   跟 salary_percentile 的差異在於：percentile 問的是「一個數字的位置」，
   distribution 問的是「醫院跟醫院之間的比較」，兩者常會同時出現「各醫院」
   這種字眼，判斷關鍵要看整句語意而不是單一字眼。
   args: keyword(可空), location(可空)

5. hospital_list — 列出資料庫裡有職缺的醫院名稱
   args: keyword(可空)

6. job_detail — 依職缺編號查詳細內容
   args: job_no(字串，必填)

如果問題跟以上功能都對不上，或其實跟「醫院職缺/薪資」無關，回傳 intent="unclear"。
"""

SYSTEM_PROMPT = (
    "你是醫院職缺/薪資查詢系統的意圖判斷器。"
    "只能輸出 JSON，不要有任何其他文字，格式："
    '{"intent": 功能名稱或"unclear", "args": {...}, "export_excel": true/false}\n'
    "export_excel 只有在使用者明確要「全部」「匯出」「excel」「下載」等字眼時才設 true。\n"
    + FUNCTION_SPECS
)


def _call_llm_for_intent(client: AzureOpenAI, user_text: str) -> str:
    resp = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"使用者問題：{user_text}\n只回傳 JSON。"},
        ],
        # gpt-5-mini 這類模型在輸出前可能會先用掉一部分 token 做內部推理，
        # 400 太緊，遇到稍長的推理就會把 JSON 截斷、解析失敗，
        # 症狀是「同樣的問題，有時答對、有時被判成離題/看不懂」。
        max_completion_tokens=800,
        # 強制模型只能輸出合法 JSON，減少多餘文字/markdown 圍欄造成的解析失敗
        response_format={"type": "json_object"},
    )
    return resp.choices[0].message.content or ''


def _parse_intent_json(content: str) -> Optional[Dict[str, Any]]:
    m = re.search(r'\{.*\}', content, re.S)
    raw = m.group(0) if m else content
    try:
        return json.loads(raw)
    except Exception:
        return None


def _classify_intent(user_text: str) -> Dict[str, Any]:
    try:
        client = AzureOpenAI(
            api_version="2024-12-01-preview",
            azure_endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT"),
            api_key=os.environ.get("AZURE_OPENAI_API_KEY"),
            timeout=15,
        )
    except Exception as e:
        return {"intent": "error", "args": {}, "export_excel": False, "error": str(e)}

    last_raw = ''
    for attempt in range(2):  # 最多打 2 次：第一次失敗才重試，不是每次都重試
        try:
            content = _call_llm_for_intent(client, user_text)
        except Exception as e:
            return {"intent": "error", "args": {}, "export_excel": False, "error": str(e)}

        last_raw = content
        parsed = _parse_intent_json(content)
        if parsed is not None:
            parsed.setdefault("args", {})
            parsed.setdefault("export_excel", False)
            parsed.setdefault("intent", "unclear")
            return parsed

    # 兩次都解析失敗：這是系統面的問題（LLM 輸出被截斷/格式跑掉），
    # 不是使用者問題離題，回傳 error 讓上層顯示「系統忙線」而不是「離題」，
    # 避免誤導使用者以為自己問錯問題。
    return {
        "intent": "error",
        "args": {},
        "export_excel": False,
        "error": f"JSON 解析失敗，模型原始輸出：{last_raw[:300]}",
    }


# ---------------------------------------------------------
# Step 3：把分類結果對應到 db_query.py 的實際函式
# ---------------------------------------------------------

def _clean_str(v) -> Optional[str]:
    if v is None:
        return None
    v = str(v).strip()
    return v or None


def _clean_int(v) -> Optional[int]:
    if v in (None, ''):
        return None
    try:
        return int(re.sub(r'[^\d]', '', str(v)))
    except Exception:
        return None


def _export_to_excel(rows: List[dict], prefix: str) -> str:
    os.makedirs(EXPORT_DIR, exist_ok=True)
    fname = f"{prefix}_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}.xlsx"
    path = os.path.join(EXPORT_DIR, fname)
    # Write using openpyxl so we can control formatting and keep compatibility
    # with the chart-based exports (avoid pandas.to_excel which won't create
    # the openpyxl-native charts). For more advanced salary-distribution
    # reports we call export_salary_report.build_report() directly elsewhere.
    wb = Workbook()
    ws = wb.active
    ws.title = "jobs"

    if not rows:
        wb.save(path)
        return path

    headers = list(rows[0].keys())
    for col_idx, h in enumerate(headers, start=1):
        ws.cell(row=1, column=col_idx, value=h)

    for r_idx, row in enumerate(rows, start=2):
        for c_idx, h in enumerate(headers, start=1):
            ws.cell(row=r_idx, column=c_idx, value=row.get(h))

    # adjust column widths
    for col in ws.columns:
        max_len = max((len(str(c.value)) for c in col if c.value is not None), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 45)

    wb.save(path)
    return path


def _handle_search_jobs(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    hospital = _clean_str(args.get('hospital'))
    keyword = _clean_str(args.get('keyword'))
    location = _clean_str(args.get('location'))
    salary_group = _clean_str(args.get('salary_group'))
    if salary_group and salary_group not in VALID_SALARY_TYPES:
        salary_group = None
    min_salary = _clean_int(args.get('min_salary'))

    limit = 500 if export_excel else 10
    rows = dq.search_jobs(hospital=hospital, keyword=keyword, location=location,
                           salary_group=salary_group, min_salary=min_salary, limit=limit)
    total = dq.count_jobs(hospital=hospital, keyword=keyword, location=location, salary_group=salary_group)

    if not rows:
        return f"沒有找到符合條件的職缺（條件：{keyword or hospital or location or '（無特定條件）'}）。", None

    if export_excel:
        path = _export_to_excel(rows, 'jobs')
        return f"已幫你整理成 Excel，共 {total} 筆職缺資料。", os.path.basename(path)

    body = "\n---\n".join(dq.format_job_summary(r) for r in rows)
    header = f"共找到 {total} 筆職缺，顯示前 {len(rows)} 筆：\n\n"
    footer = f"\n\n（還有 {total - len(rows)} 筆，若要看全部可在問題後加「匯出」）" if total > len(rows) else ""
    return header + body + footer, None


def _handle_salary_stats(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    keyword = _clean_str(args.get('keyword'))
    hospital = _clean_str(args.get('hospital'))
    location = _clean_str(args.get('location'))
    salary_type = _clean_str(args.get('salary_type')) or '月薪'
    if salary_type not in VALID_SALARY_TYPES:
        salary_type = '月薪'
    stats = dq.get_salary_stats(keyword=keyword, hospital=hospital, location=location, salary_type=salary_type)
    label = keyword or hospital or ''
    return dq.format_salary_stats(stats, label=label), None


def _handle_salary_percentile(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    salary_value = _clean_int(args.get('salary_value'))
    if salary_value is None:
        return '請告訴我你的薪資數字，例如：「我護理師月薪4萬5算高嗎」。', None
    keyword = _clean_str(args.get('keyword'))
    hospital = _clean_str(args.get('hospital'))
    location = _clean_str(args.get('location'))
    salary_type = _clean_str(args.get('salary_type')) or '月薪'
    if salary_type not in VALID_SALARY_TYPES:
        salary_type = '月薪'
    result = dq.get_salary_percentile(salary_value, keyword=keyword, hospital=hospital,
                                       location=location, salary_type=salary_type)
    label = keyword or hospital or ''
    return dq.format_salary_percentile(result, salary_value, label=label), None


def _format_other_salary_types(other_salary_types: List[dict]) -> str:
    """把非月薪（時薪/日薪/年薪）的原始薪資範圍組成一行文字，不換算、不算進平均。"""
    unit_map = {"時薪": "元/時", "日薪": "元/日", "年薪": "元/年"}
    parts = []
    for ot in other_salary_types:
        unit = unit_map.get(ot["salary_type"], "元")
        if ot["low_min"] == ot["high_max"]:
            rng = f"{ot['low_min']:,}"
        else:
            rng = f"{ot['low_min']:,}~{ot['high_max']:,}"
        parts.append(f"{ot['salary_type']} {ot['count']} 筆（{rng} {unit}，未換算、未計入平均）")
    return "、".join(parts)


def _handle_salary_distribution(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    keyword = _clean_str(args.get('keyword'))
    location = _clean_str(args.get('location'))
    dist = dq.get_salary_distribution_by_hospital(keyword=keyword, location=location)

    if not dist:
        return f"沒有找到符合條件的資料（條件：{keyword or location or '（無特定條件）'}）。", None

    if export_excel:
        # Produce a PDF report by invoking generate_pdf.py as a separate process
        # (keeps Playwright out of this Flask process; generate_pdf.py / build_data.py
        # are left untouched). --no-ai-fallback is passed so the live LINE reply stays
        # fast -- AI-judged categories are a separate, offline concern, not this path.
        import subprocess
        import sys as _sys

        os.makedirs(EXPORT_DIR, exist_ok=True)
        fname = f"salary_report_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}.pdf"
        path = os.path.join(EXPORT_DIR, fname)

        gen_script = os.path.join(os.path.dirname(__file__), "generate_pdf.py")
        cmd = [_sys.executable, gen_script, "--db", dq.DB_PATH, "--out", path]
        if location:
            cmd += ["--region", location]
        if keyword:
            cmd += ["--occupation", keyword]
        cmd += ["--no-ai-fallback"]

        try:
            completed = subprocess.run(
                cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=120,
            )
            if completed.returncode != 0:
                err_msg = (completed.stderr or completed.stdout or "").strip()
                return f"產生 PDF 時發生錯誤：{err_msg}", None
        except Exception as e:
            return f"產生 PDF 時發生錯誤：{e}", None

        return f"已幫你產生薪資報表，共 {len(dist)} 間醫院的薪資分布統計。", os.path.basename(path)

    shown = dist[:15]
    lines = [
        f"📊 薪資分布比較（只用月薪職缺算平均/中位數並排序；時薪/日薪/年薪"
        f"職缺會列出原始薪資但不換算、不計入平均，共 {len(dist)} 間醫院）：\n"
    ]
    for d in shown:
        if d['avg'] is not None:
            block = (
                f"🏥 {d['hospital_name']}：月薪平均 {d['avg']:,} 元／中位數 {d['median']:,} 元"
                f"（{d['count']} 筆月薪職缺計入）"
            )
        else:
            block = f"🏥 {d['hospital_name']}：無月薪職缺可供比較"

        if d['other_salary_types']:
            block += "\n　　" + _format_other_salary_types(d['other_salary_types'])
        if d['excluded_count']:
            block += f"\n　　另有 {d['excluded_count']} 筆面議/論件計酬未列入"

        lines.append(block)

    if len(dist) > len(shown):
        lines.append(f"\n（只顯示前 {len(shown)} 間，若要看全部 {len(dist)} 間可以說「匯出」）")

    return "\n".join(lines), None


def _handle_hospital_list(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    keyword = _clean_str(args.get('keyword'))
    names = dq.get_hospital_names(keyword=keyword)
    if not names:
        return '沒有找到符合條件的醫院。', None
    if len(names) > 30:
        return f"共有 {len(names)} 間醫院，太多無法一次顯示，請加關鍵字縮小範圍（例如「台北 醫院」）。", None
    return f"共 {len(names)} 間醫院：\n" + "、".join(names), None


def _handle_job_detail(args: Dict[str, Any], export_excel: bool) -> "Tuple[str, Optional[str]]":
    job_no = _clean_str(args.get('job_no'))
    if not job_no:
        return '請提供職缺編號。', None
    job = dq.get_job_by_no(job_no)
    if not job:
        return f'查無職缺編號 {job_no} 的資料。', None
    return dq.format_job_summary(job), None


DISPATCH = {
    'search_jobs': _handle_search_jobs,
    'salary_stats': _handle_salary_stats,
    'salary_percentile': _handle_salary_percentile,
    'salary_distribution': _handle_salary_distribution,
    'hospital_list': _handle_hospital_list,
    'job_detail': _handle_job_detail,
}


# ---------------------------------------------------------
# Step 4：對外主入口
# ---------------------------------------------------------

def process_skill_request(payload: Dict[str, Any]) -> Dict[str, Any]:
    text = (payload.get('text') or '').strip()

    precheck = _topic_precheck(text)
    if precheck is not None:
        return {'reply': precheck, 'attachment': None, 'debug': {'stage': 'topic_precheck'}}

    intent_out = _classify_intent(text)
    intent = intent_out.get('intent')
    args = intent_out.get('args', {}) or {}
    export_excel = bool(intent_out.get('export_excel'))

    # --- Region/tier pre-processing: detect regional terms (北部/中部/南部/東部) and tier words
    # If found, resolve to actual hospital names via get_hospital_names_by_region_tier()
    try:
        region_match = re.search(r'(北部|中部|南部|東部)', text)
        tier_match = re.search(r'(醫學中心|區域醫院|地區醫院)', text)
        region = region_match.group(1) if region_match else None
        tier = tier_match.group(1) if tier_match else None
        if region or tier:
            # Ask db_query for the exact hospital names that match this region+tier
            try:
                rt = dq.get_hospital_names_by_region_tier(region=region, tier=tier)
                args['hospital_names'] = rt.get('hospital_names')
                # Attach lookup result to debug so we can inspect what was returned
                region_tier_info = rt
            except Exception as e:
                region_tier_info = {'error': str(e)}
            # If the user-provided location is just the region word (e.g. '中部'), clear it
            if args.get('location') in ('北部','中部','南部','東部'):
                args['location'] = None
    except Exception:
        region_tier_info = {'error': 'region/tier detection failed'}

    debug = {'intent': intent, 'args': args, 'export_excel': export_excel}
    try:
        debug['region_tier_info'] = region_tier_info
    except NameError:
        pass
    if intent == 'error':
        return {
            'reply': '抱歉，查詢時發生問題（LLM 呼叫失敗），請稍後再試。',
            'attachment': None,
            'debug': {**debug, 'error': intent_out.get('error')},
        }

    if intent == 'unclear' or intent not in DISPATCH:
        return {'reply': OFF_TOPIC_TEXT, 'attachment': None, 'debug': debug}

    try:
        reply, attachment = DISPATCH[intent](args, export_excel)
    except Exception as e:
        reply = f"查詢時發生錯誤：{e}"
        attachment = None
        debug['exception'] = repr(e)

    return {'reply': reply, 'attachment': attachment, 'debug': debug}


@app.route('/run_skill', methods=['POST'])
def run_skill():
    auth = request.headers.get('Authorization', '')
    if auth:
        # TODO: 正式環境請驗證這個 Bearer token
        pass
    payload = request.get_json(force=True)
    out = process_skill_request(payload.get('input', payload))
    return jsonify({'status': 'ok', 'result': out})


if __name__ == '__main__':
    # 本機手動測試幾個常見情境
    for q in [
        '台北 護理師 職缺',
        '護理師平均薪資',
        '我護理師月薪4萬5算高嗎',
        '各醫院護理師薪資比較',
        '有哪些醫院',
        '今天天氣如何',
        '你好',
    ]:
        print('Q:', q)
        print(process_skill_request({'text': q})['reply'])
        print('=' * 40)

    app.run(port=8765, debug=True)
