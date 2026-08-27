"""
LINE Bot Webhook 服務層
------------------
接收 LINE 使用者傳來的訊息，判斷查詢類型（固定指令 or 自然語言），
自然語言問句會轉發給 OpenClaw Gateway 處理（讓 OpenClaw 呼叫
104-hospital-query skill 查資料庫、算統計），拿到回覆後回傳給使用者。
如果 OpenClaw 呼叫失敗，會退回用本地的 ai_parser.handle_query() 當備援，
避免 OpenClaw 那邊出狀況時整個 Bot 完全無法回應。

使用的是 line-bot-sdk v3（跟網路上很多舊教學的語法不一樣，import 路徑不同）。

執行方式：
    1. 先設定環境變數（或直接改下面 CHANNEL_SECRET / CHANNEL_ACCESS_TOKEN 兩個變數）：
       Windows (cmd):
           set LINE_CHANNEL_SECRET=你的secret
           set LINE_CHANNEL_ACCESS_TOKEN=你的access token
           set OPENCLAW_GATEWAY_URL=http://localhost:18789/v1/chat/completions
           set OPENCLAW_GATEWAY_TOKEN=你的openclaw gateway token
    2. python app.py
    3. 本機測試需要讓 LINE 伺服器連得到你的電腦，可以用 ngrok：
           ngrok http 5000
       把 ngrok 給的網址（https://xxxx.ngrok.io/callback）填到
       LINE Developers Console > Messaging API > Webhook URL

⚠️ 重要：OPENCLAW_GATEWAY_URL 這個路徑是照網路上第三方文章寫的，
   不是官方文件截圖，務必自己對照 docs.openclaw.ai 核對一次 port 號碼、
   路徑、認證方式是否正確，跟你實際安裝的版本可能有出入。
"""

import os
import re
import threading

import requests
from flask import Flask, request, abort, send_from_directory

from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    PushMessageRequest,
    TextMessage,
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

from ai_parser import handle_query
from db_query import search_jobs, count_jobs, format_job_summary

app = Flask(__name__)

# ---------------------------------------------------------
# 設定：優先讀環境變數，沒有的話用空字串（會在啟動時報錯提醒你）
# ---------------------------------------------------------
CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")


# OpenClaw Gateway（真正的 18789 通用對話入口，不是 skill_server 的 8765）。
# call_openclaw() 改打這裡之後，訊息會用跟平常開發時一樣的 openclaw agent
# 權限處理，不再限定在醫院職缺/HR這個主題——這是刻意的架構決定，不是疏忽。
OPENCLAW_GATEWAY_URL = os.environ.get(
    "OPENCLAW_GATEWAY_URL", "http://127.0.0.1:18789/v1/chat/completions"
)
OPENCLAW_GATEWAY_TOKEN = os.environ.get("OPENCLAW_GATEWAY_TOKEN", "")
OPENCLAW_GATEWAY_TIMEOUT_SECONDS = 150  # 要跑腳本、查資料庫，給多一點時間

# 匯出的 Excel 檔案存放資料夾。務必跟 skill_server.py 裡的 EXPORT_DIR 是
# 同一個路徑（兩支程式跑在同一台機器上才會讀到同一批檔案），
# 建議兩邊都用 OPENCLAW_EXPORT_DIR 這個環境變數指定，避免路徑寫死在兩處、
# 改一邊忘了改另一邊。
EXPORT_DIR = os.environ.get(
    "OPENCLAW_EXPORT_DIR",
    os.path.join(os.path.expanduser("~"), ".openclaw", "workspace", "exports"),
)

# 你的 app.py 對外的網址（例如 ngrok 給的 https://xxxx.ngrok-free.app，
# 正式上線後就是你的正式網域）。用來組成 Excel 檔案的下載連結。
# 每次重啟 ngrok（免費版）網址都會變，記得同步更新這個環境變數。
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "")

# 只允許下載檔名符合這個格式的檔案（英數字/底線/連字號 + .xlsx），
# 防止路徑跳脫（例如 ../../ 這種攻擊）去讀到 exports 資料夾以外的檔案。
EXPORT_FILENAME_RE = re.compile(r"^[A-Za-z0-9_\-]+\.(xlsx|pdf)$")

if not CHANNEL_SECRET or not CHANNEL_ACCESS_TOKEN:
    print("⚠️ 還沒設定 LINE_CHANNEL_SECRET / LINE_CHANNEL_ACCESS_TOKEN 環境變數，")
    print("   webhook 簽章驗證跟回覆訊息都會失敗，記得先設定好再啟動。")

if not PUBLIC_BASE_URL:
    print("⚠️ 還沒設定 PUBLIC_BASE_URL 環境變數，Excel 匯出功能暫時無法產生下載連結。")

handler = WebhookHandler(CHANNEL_SECRET)
configuration = Configuration(access_token=CHANNEL_ACCESS_TOKEN)

# 一次最多顯示幾筆職缺，避免 LINE 訊息太長
MAX_RESULTS_PER_REPLY = 5


@app.route("/exports/<path:filename>", methods=["GET"])
def download_export(filename):
    """提供 Excel 匯出檔案下載。filename 必須符合白名單格式，避免路徑跳脫攻擊。"""
    if not EXPORT_FILENAME_RE.match(filename):
        abort(404)
    full_path = os.path.join(EXPORT_DIR, filename)
    if not os.path.isfile(full_path):
        abort(404)
    return send_from_directory(EXPORT_DIR, filename, as_attachment=True)


def build_download_url(filename: str) -> str:
    if not PUBLIC_BASE_URL:
        return "（尚未設定 PUBLIC_BASE_URL，暫時無法產生下載連結，請通知管理員設定後再試一次）"
    return f"{PUBLIC_BASE_URL.rstrip('/')}/exports/{filename}"


@app.route("/callback", methods=["POST"])
def callback():
    """LINE 平台會把使用者傳的訊息 POST 到這個路徑（就是你要填進 LINE Developers
    Console 的 Webhook URL，記得後面要加 /callback）。"""
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        # handler.handle 會驗證簽章是不是真的來自 LINE，並自動分派給下面對應的處理函式
        handler.handle(body, signature)
    except InvalidSignatureError:
        # 簽章不對，通常是 Channel Secret 填錯，或這個請求根本不是 LINE 傳來的
        abort(400)

    return "OK"


@handler.add(MessageEvent, message=TextMessageContent)
def handle_text_message(event):
    """收到文字訊息時的處理邏輯。

    重點改變：不再讓整條查詢（呼叫 OpenClaw / 本地 ai_parser）卡在
    reply_message 裡面完成。原因：
      - LINE 的 reply_token 大約 30 秒後失效，用一次就失效；
        skill_server 那邊可能要跑 LLM + DB 查詢，時間不一定短。
      - callback() 要等這裡整個處理完才會回 "OK" 給 LINE 平台，
        處理太久 LINE 可能誤判逾時、重送同一個事件，造成重複回覆。

    新做法：
      1. 先用 reply_token 立刻回一句「查詢中」，把 reply_token 用掉
         （token 只能用一次，越早用掉越安全）。
      2. 真正查詢丟到背景執行緒處理，跑完用 push_message 補送答案，
         push_message 沒有 30 秒限制。
      3. 群組聊天室某些情況下拿不到 user_id，這時無法用 push_message，
         先印 log 提醒，之後有需要可以改成用 event.source 判斷聊天室類型
         另外處理。
    """
    user_text = event.message.text.strip()
    reply_token = event.reply_token
    user_id = getattr(event.source, "user_id", None)

    with ApiClient(configuration) as api_client:
        line_bot_api = MessagingApi(api_client)
        try:
            line_bot_api.reply_message(
                ReplyMessageRequest(
                    reply_token=reply_token,
                    messages=[TextMessage(text="🔍 查詢中，請稍候...")],
                )
            )
        except Exception as e:
            print(f"⚠️ reply_message 失敗（reply_token 可能已過期）：{e}")

    if not user_id:
        print("⚠️ 無法取得 user_id（可能是群組/多人聊天室），無法用 push_message 補送查詢結果。")
        return

    def _worker():
        reply_text = build_reply(user_text, user_id)
        with ApiClient(configuration) as worker_api_client:
            worker_line_bot_api = MessagingApi(worker_api_client)
            try:
                worker_line_bot_api.push_message(
                    PushMessageRequest(
                        to=user_id,
                        messages=[TextMessage(text=reply_text)],
                    )
                )
            except Exception as e:
                print(f"⚠️ push_message 失敗：{e}")

    threading.Thread(target=_worker, daemon=True).start()


OPENCLAW_SYSTEM_HINT = (
    "你是「醫院職缺薪資查詢小幫手」，專門回答醫院職缺與薪資相關的問題。"
    "請盡量把回覆內容限定在這個主題範圍內。"
    "計算薪資統計時，請只計入 salary_type 為「月薪」的職缺，"
    "排除「面議」「年薪」「時薪」「日薪」「論件計酬」等其他類型，"
    "不要把它們換算或混進月薪統計裡。"
    "如果使用者沒有指定地區，請依下列縣市分組，分別列出北部／中部／"
    "南部／東部的統計結果："
    "北部＝臺北市/新北市/基隆市/桃園市/新竹市/新竹縣/宜蘭縣，"
    "中部＝臺中市/彰化縣/南投縣/雲林縣/苗栗縣，"
    "南部＝臺南市/高雄市/屏東縣/嘉義市/嘉義縣，"
    "東部＝花蓮縣/臺東縣。"
)


def call_openclaw(user_text: str, user_id: str | None = None) -> str | None:
    """
    把使用者的問句轉發給 OpenClaw Gateway 的 /v1/chat/completions（18789），
    用 openclaw agent 本身處理（不再限定在醫院職缺/HR主題——這是刻意的
    架構決定，已經跟使用者確認過風險）。

    user_id 有值的話會帶 "user": "conv:<user_id>"，讓同一個 LINE 使用者的
    連續對話能維持在同一個 Gateway session 裡（文件範例：Stable session
    for one app conversation）。

    回傳 None 代表呼叫失敗（連不到、逾時、回傳格式不對、沒設定 token），
    呼叫端要自己決定要不要退回用本地 ai_parser 處理。
    """
    if not OPENCLAW_GATEWAY_TOKEN:
        print("⚠️ 未設定 OPENCLAW_GATEWAY_TOKEN，跳過 Gateway 呼叫，退回本地 ai_parser。")
        return None

    try:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENCLAW_GATEWAY_TOKEN}",
        }
        payload = {
            "model": "openclaw/default",
            "messages": [
                {"role": "system", "content": OPENCLAW_SYSTEM_HINT},
                {"role": "user", "content": user_text},
            ],
        }
        if user_id:
            payload["user"] = f"conv:{user_id}"

        resp = requests.post(
            OPENCLAW_GATEWAY_URL,
            headers=headers,
            json=payload,
            timeout=OPENCLAW_GATEWAY_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        data = resp.json()

        choices = data.get("choices") or []
        if not choices:
            print(f"⚠️ Gateway 回傳沒有 choices：{data}")
            return None
        reply = (choices[0].get("message") or {}).get("content")
        if not reply:
            return None
        return reply.strip()
    except Exception as e:
        print(f"⚠️ 呼叫 OpenClaw Gateway 失敗，退回本地 ai_parser 處理。錯誤訊息：{e}")
        return None


def build_reply(user_text: str, user_id: str | None = None) -> str:
    """
    判斷查詢類型並組成回覆文字。

    - 固定指令（例如「全部」）：直接查資料庫，不用花 AI 額度
    - 其他自然語言問句：優先轉發給 OpenClaw 處理，失敗才退回本地 ai_parser
    """
    # 固定指令：查全部（可以依需求增加更多固定指令，例如「說明」「幫助」）
    if user_text in ("全部", "所有職缺", "全部職缺"):
        total = count_jobs()
        jobs = search_jobs(limit=MAX_RESULTS_PER_REPLY)
        if not jobs:
            return "目前資料庫是空的，晚點再查查看。"
        body = "\n\n".join(format_job_summary(job) for job in jobs)
        return (
            f"資料庫目前共有 {total} 筆職缺，這裡先顯示最新 {len(jobs)} 筆：\n\n"
            f"{body}\n\n"
            f"💡 想找特定條件的話，可以直接問我，例如「奇美醫院薪水4萬以上的護理師」"
            f"「台北的藥師職缺」，這樣比較容易找到你要的資訊喔！"
        )

    if user_text in ("說明", "幫助", "help"):
        return (
            "你可以這樣問我：\n"
            "・「奇美醫院薪水4萬以上的護理師」\n"
            "・「台北的藥師職缺」\n"
            "・「護理師平均薪水多少」\n"
            "・「我護理師薪水4萬5，算高嗎」\n"
            "・輸入「全部」查看最新職缺預覽"
        )

    # 其他情況：優先轉發給 OpenClaw，失敗才退回本地 ai_parser
    openclaw_reply = call_openclaw(user_text, user_id)
    if openclaw_reply:
        return openclaw_reply

    return handle_query(user_text, limit=MAX_RESULTS_PER_REPLY)


if __name__ == "__main__":
    # threaded=True：現在每個請求會先快速回覆再開背景執行緒處理，
    # 開 threaded 可以讓多個使用者同時傳訊息時不會互相卡住。
    app.run(port=5000, debug=True, threaded=True, use_reloader=False)