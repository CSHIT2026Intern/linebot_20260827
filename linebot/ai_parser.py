"""
AI 邏輯層
------------------
把使用者的自然語言問句，解析成 db_query.search_jobs() 看得懂的參數，
再呼叫查詢、組成回覆文字。
"""

import json
import re
import os
from openai import AzureOpenAI
from dotenv import load_dotenv

load_dotenv()

from db_query import search_jobs, count_jobs, format_job_summary
from stats_query import get_salary_stats, format_salary_stats


# ---------------------------------------------------------
# 1. 呼叫 LLM 的部分（使用老師給的 GPT-5-Mini 正式憑證）
# ---------------------------------------------------------

SYSTEM_PROMPT = """你是一個醫院職缺查詢系統的語意解析器。
使用者會用自然語言問醫院職缺相關問題，你要把問句轉換成查詢條件的 JSON。

只能輸出 JSON，不要有任何其他文字、不要用 markdown 的 ```json 包起來。

JSON 格式如下：
{
    "intent": "list 或 stats。使用者想看「職缺清單」用 list；想知道「薪資行情、平均薪水、薪資落點、薪資分布」這類統計問題用 stats",
    "hospital": "醫院名稱關鍵字，例如「奇美」「台大」，沒提到就是 null",
    "keyword": "職稱關鍵字，例如「護理師」「藥師」「行政」，沒提到就是 null",
    "location": "地區關鍵字，例如「台北市」「三民區」，沒提到就是 null",
    "region": "地區分類，例如「北部」「中部」「南部」「東部」，或直接填縣市名稱（例如「台北市」）；沒提到就是 null",
    "hospital_type": "醫院類型，例如「醫學中心」「區域醫院」「地區醫院」，沒提到就是 null",
    "min_salary": "最低薪資數字（整數，不要單位），沒提到就是 null，stats 問題通常這欄是 null"
}

範例：
問句：「柳營奇美醫院薪水4萬以上的護理師」
輸出：{"intent": "list", "hospital": "柳營奇美", "keyword": "護理師", "location": null, "min_salary": 40000}

問句：「台北有哪些醫院在找藥師」
輸出：{"intent": "list", "hospital": null, "keyword": "藥師", "location": "台北", "min_salary": null}

問句：「護理師薪水行情大概多少」
輸出：{"intent": "stats", "hospital": null, "keyword": "護理師", "location": null, "min_salary": null}

問句：「藥師的薪資落點在哪」
輸出：{"intent": "stats", "hospital": null, "keyword": "藥師", "location": null, "min_salary": null}

問句：「同職位薪水分布」（如果問句本身沒指定職稱，keyword 就填 null，之後系統會提示使用者補充）
輸出：{"intent": "stats", "hospital": null, "keyword": null, "location": null, "min_salary": null}
"""


def call_llm(user_text: str) -> str:

    client = AzureOpenAI(
        api_version="2024-12-01-preview",
        azure_endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT"),
        api_key=os.environ.get("AZURE_OPENAI_API_KEY"),
    )

    response = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ],
        max_completion_tokens=16384,
    )

    return response.choices[0].message.content


# ---------------------------------------------------------
# 2. 驗證 / 清理 LLM 輸出
# ---------------------------------------------------------

def parse_query(user_text: str) -> dict:
    raw = call_llm(user_text)

    # 清理可能夾帶的 markdown 符號
    raw = raw.strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {"intent": "list", "hospital": None, "keyword": None, "location": None, "region": None, "hospital_type": None, "min_salary": None}

    cleaned = {}
    cleaned["intent"] = data.get("intent") if data.get("intent") in ("list", "stats") else "list"

    for field in ["hospital", "keyword", "location", "region", "hospital_type"]:
        value = data.get(field)
        cleaned[field] = str(value) if value else None

    # post-process location/region with local normalizer
    try:
        from ai_utils.location_normalizer import normalize_input, match_location
        # prefer explicit location, else region
        loc_field = cleaned.get('location') or cleaned.get('region')
        if loc_field:
            norm = normalize_input(loc_field)
            matches = match_location(norm, n=5)
            # if exact or high-confidence match found, use first; if multiple, return candidates
            if matches:
                if len(matches) == 1:
                    cleaned['location'] = matches[0]
                else:
                    cleaned['location_candidates'] = matches
    except Exception:
        # if normalizer fails, just continue with raw fields
        pass

    salary = data.get("min_salary")
    try:
        cleaned["min_salary"] = int(salary) if salary is not None else None
    except (ValueError, TypeError):
        cleaned["min_salary"] = None

    return cleaned


# ---------------------------------------------------------
# 3. 串接查詢 + 組成回覆文字
# ---------------------------------------------------------

def answer_general(user_text: str) -> str:
    """Fallback: answer general questions using the LLM when the user's query is not a
    job-search/statistics request. This allows the LINE bot to reply to arbitrary
    questions beyond the job database.
    """
    client = AzureOpenAI(
        api_version="2024-12-01-preview",
        azure_endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT"),
        api_key=os.environ.get("AZURE_OPENAI_API_KEY"),
    )

    system = (
        "你是一個簡潔且友善的助理，使用中文回覆（若使用者以其他語言詢問，也請以該語言回覆）。"
        " 儘量直接回答問題，必要時給出具體步驟或範例。"
    )

    resp = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_text},
        ],
        max_completion_tokens=2048,
    )

    return resp.choices[0].message.content


def handle_query(user_text: str, limit: int = 5) -> str:
    params = parse_query(user_text)

    # If the parser didn't extract any job-related fields, treat this as a general
    # question and answer directly with the LLM so the bot can handle arbitrary Q&A.
    if (
        params.get("intent") == "list"
        and not params.get("hospital")
        and not params.get("keyword")
        and not params.get("location")
        and not params.get("min_salary")
    ):
        return answer_general(user_text)

    if params["intent"] == "stats":
        if not params["keyword"] and not params["hospital"] and not params.get('location') and not params.get('location_candidates'):
            return (
                "想查薪資行情的話，麻煩告訴我職稱或醫院名稱或地區，"
                "例如「護理師薪水行情」「奇美醫院的薪資落點」「醫檢師 台中 薪水」"
            )

        # If we have multiple location candidates, ask the user to pick one
        if params.get('location_candidates'):
            cands = params['location_candidates']
            msg = "我找到幾個可能的地區，請選擇你要的：\n"
            for i, c in enumerate(cands, 1):
                msg += f"{i}. {c}\n"
            msg += "（可點選下方快速回覆）"
            return msg

        # support export command: if user included '匯出' token, produce export
        if '匯出' in (params.get('keyword') or '') or '匯出' in (params.get('hospital') or ''):
            filename, outpath = export_jobs_to_csv(keyword=params.get('keyword'), hospital=params.get('hospital'), location=params.get('location'), region=None, hospital_type=params.get('hospital_type'))
            # return dict indicating export
            return {'export_file': filename, 'count': count_jobs(hospital=params.get('hospital'), keyword=params.get('keyword'), location=params.get('location'), min_salary=params.get('min_salary'))}

        stats = get_salary_stats(
            keyword=params["keyword"],
            hospital=params["hospital"],
            location=params.get("location"),
            region=params.get("region"),
            hospital_type=params.get("hospital_type"),
        )
        label = params["keyword"] or params["hospital"] or params.get('location') or ""
        # If no monthly-salary samples are available, return an interactive
        # suggestion payload so the webhook can show quick-reply actions.
        if stats.get('count', 0) == 0:
            text = f"『{label}』目前沒有足夠的月薪資料可以統計薪資行情。"
            # build helpful quick-reply options:
            # 1) show keyword-only global stats
            quick = []
            if params.get('keyword'):
                quick.append({'type': 'action', 'action': {'type': 'message', 'label': f"顯示『{params['keyword']}』全站統計", 'text': f"{params['keyword']} 薪資"}})
            # 2) attempt live fetch (user-initiated)
            quick.append({'type': 'action', 'action': {'type': 'message', 'label': '立即抓最新104再算', 'text': f"即時抓取 {user_text}"}})
            # 3) list candidate hospitals (let user pick)
            if params.get('region') or params.get('hospital'):
                quick.append({'type': 'action', 'action': {'type': 'message', 'label': '列出候選醫院', 'text': f"{user_text} 候選醫院"}})

            return {'text': text, 'quick_reply': quick}

        return format_salary_stats(stats, label)

    total = count_jobs(
        hospital=params["hospital"],
        keyword=params["keyword"],
        location=params["location"],
        min_salary=params["min_salary"],
    )

    if total == 0:
        return "沒有查到符合條件的職缺，可以換個關鍵字或放寬薪資條件試試看。"

    jobs = search_jobs(
        hospital=params["hospital"],
        keyword=params["keyword"],
        location=params["location"],
        min_salary=params["min_salary"],
        limit=limit,
    )

    header = f"共查到 {total} 筆職缺"
    if total > limit:
        header += f"，顯示前 {limit} 筆："
    else:
        header += "："

    body = "\n\n".join(format_job_summary(job) for job in jobs)
    tip = "\n\n💡 想知道這個職位的薪資行情，可以問我「OO薪水行情」喔！"
    return f"{header}\n\n{body}{tip}"


if __name__ == "__main__":
    test_questions = [
        "柳營奇美醫院薪水4萬以上的護理師",
        "台北有哪些醫院在找藥師",
        "有沒有薪水5萬以上的工作",
        "彰化的技術員職缺",
    ]

    for q in test_questions:
        print(f"問句：{q}")
        print(f"解析結果：{parse_query(q)}")
        print(f"回覆：\n{handle_query(q, limit=2)}")
        print("=" * 50)