"""
dept_llm_fallback.py — 科別 AI 補判斷

classify.py 是純關鍵字規則判斷：遇到「有職業、沒科別」的職缺，一律回傳
「<職業> - 未標明科別」，不會硬猜。這支檔案補上你原本系統有、但這次
zip/上傳檔案裡都找不到程式碼的那一層——把這批「未標明科別」的職缺標題
丟給 LLM，從固定的科別清單（ALLOWED_DEPARTMENTS，取自 classify.py 的
CANONICAL_DEPT，再加一個「一般病房」給你提到的那種只寫「病房」但沒寫
哪一科的職稱）裡選一個最像的。猜對了在分類後面加「（AI判斷）」，讓報表
使用者知道這是 AI 猜的、不是關鍵字直接命中；標題完全看不出線索的，
LLM 會回 null，維持「未標明科別」，不硬湊。

呼叫方式沿用 ai_parser.py 既有的 Azure OpenAI 設定（同一組
AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY 環境變數、gpt-5-mini），
所以不需要另外申請新的金鑰。沒設定這兩個環境變數的話，
guess_departments_batch() 直接回傳空字典、不會呼叫也不會噴錯，
build_data.py 那邊會維持「未標明科別」，報表照樣能產出來，只是這批
職缺不會有 AI 補判斷的科別。

本地快取：同一個職稱字串問過一次 LLM 之後，結果存進 ai_dept_cache.json
（跟這支檔案同資料夾）。下次遇到一模一樣的職稱字串（很常見，同一批
職缺報表重複產好幾次、或不同地區/職業篩選之間有重疊）不會重複呼叫、
不會重複燒 API 額度。

⚠️ 這是我這次新寫的，不是從你原本系統救回來的——我手上完全沒有你原本
dept_llm_fallback 的程式碼（只有 classify.py 裡提到這個函式名字的註解，
沒有實作本體），所以無法保證跟你原本猜測結果一模一樣，只能保證行為
合理、有快取、失敗不會拖垮整份報表。
"""
import os
import json
import re
from pathlib import Path
from dotenv import load_dotenv

from classify import CANONICAL_DEPT

# 這專案裡每支要用到 AZURE_OPENAI_* 的檔案都是自己在檔案開頭呼叫
# load_dotenv()（ai_parser.py / skill_server.py 都是這樣），不是靠 app.py
# 統一載入一次全域生效。generate_pdf.py 常常是被排程或人直接
# `python3 generate_pdf.py` 單獨執行，不會經過 app.py，所以這裡要自己
# 呼叫一次，不然即使 .env 裡有金鑰，這支檔案也讀不到。
# 明確指定 .env 路徑為「這支檔案所在的資料夾」，不要靠 load_dotenv() 從
# 當下工作目錄往上找——這支檔案會被 OpenClaw 外掛從別的資料夾呼叫，
# 靠工作目錄找會不穩定。
load_dotenv(Path(__file__).parent / ".env")

CACHE_PATH = Path(__file__).parent / "ai_dept_cache.json"

# 允許 AI 選的科別清單：沿用 classify.py 關鍵字規則已經定義好的正式科別
# 名稱，另外加「一般病房」——給那些真的沒有具體科別、只是普通病房護理
# 的職缺（例如「病房護理師」「內外科病房護理師」）用，不然這類職缺會被
# LLM 硬塞進感染管制之類不相關的科別，或者乾脆亂猜。
ALLOWED_DEPARTMENTS = sorted(set(CANONICAL_DEPT.values())) + ["一般病房"]

BATCH_SIZE = 25  # 一次問 LLM 幾筆；太大容易讓輸出被截斷，或跟輸入對不上順序

SYSTEM_PROMPT = f"""你是醫院職缺的科別分類器。以下是允許選擇的科別清單，只能從這份清單裡選一個：
{json.dumps(ALLOWED_DEPARTMENTS, ensure_ascii=False)}

使用者會給你一批職缺標題（JSON 陣列的字串），每一筆都是「已知是醫護相關
職業、但關鍵字規則抓不到明確科別」的職稱。請針對每一筆，從上面清單裡選
出最符合的一個科別；如果標題完全看不出任何科別線索（例如只寫「護理師」
「護理人員」，沒有任何病房/單位/業務內容可以判斷），就填 null，不要亂猜。

只能輸出一個 JSON 陣列，長度必須跟輸入的職稱陣列一樣，且順序要一一對應，
每個元素是「清單裡的科別名稱字串」或 null。不要輸出其他文字、不要用
markdown 的 ```json 包起來。"""


def _load_cache() -> dict:
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_cache(cache: dict):
    try:
        CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _parse_llm_json_array(raw: str, expected_len: int):
    raw = raw.strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw)
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        return [None] * expected_len
    if not isinstance(result, list) or len(result) != expected_len:
        return [None] * expected_len
    return [v if v in ALLOWED_DEPARTMENTS else None for v in result]


def _call_llm_batch(titles: list) -> list:
    from openai import AzureOpenAI

    client = AzureOpenAI(
        api_version="2024-12-01-preview",
        azure_endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT"),
        api_key=os.environ.get("AZURE_OPENAI_API_KEY"),
    )
    response = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(titles, ensure_ascii=False)},
        ],
        max_completion_tokens=4096,
    )
    raw = response.choices[0].message.content
    return _parse_llm_json_array(raw, len(titles))


def guess_departments_batch(titles: list) -> dict:
    """輸入一批職稱字串，回傳 {職稱: 科別猜測結果 or None} 的字典。
    有快取的直接用快取，沒快取的才真的呼叫 LLM（依 BATCH_SIZE 分批送出）。
    沒設定 AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY 的話，整個直接
    回傳空字典，呼叫端（build_data.py）要自己處理「查不到就維持原分類」，
    不會因為缺金鑰讓報表整份產不出來。"""
    if not os.environ.get("AZURE_OPENAI_ENDPOINT") or not os.environ.get("AZURE_OPENAI_API_KEY"):
        print("⚠️ 未設定 AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY，跳過 AI 科別補判斷（分類會維持「未標明科別」）。")
        return {}

    cache = _load_cache()
    result = {}
    to_query = []
    for t in titles:
        if t in cache:
            result[t] = cache[t]
        elif t not in to_query:
            to_query.append(t)

    for i in range(0, len(to_query), BATCH_SIZE):
        batch = to_query[i:i + BATCH_SIZE]
        try:
            guesses = _call_llm_batch(batch)
        except Exception as e:
            print(f"⚠️ AI 科別補判斷呼叫失敗（第 {i}-{i + len(batch)} 筆，跳過這批，維持原分類）：{e}")
            guesses = [None] * len(batch)
        for title, dept in zip(batch, guesses):
            cache[title] = dept
            result[title] = dept

    if to_query:
        _save_cache(cache)
    return result


if __name__ == "__main__":
    # 快速本地測試：不需要真的有 Azure 金鑰也能看到「沒設定金鑰時安全跳過」的行為
    samples = ["內、外科病房計時護理師(純白班)", "手術室 護理師(外助)", "護理師/護士"]
    print(guess_departments_batch(samples))
