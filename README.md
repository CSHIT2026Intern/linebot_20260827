# 104 龍蝦小助手（104 職缺薪資查詢 LINE Bot）

醫院職缺／薪資查詢 LINE Bot。定期爬取 104 人力銀行的醫院職缺公開資料，
使用者在 LINE 上用自然語言查詢，可以問單一數字統計、依地區分組比較，
或產生完整的 PDF 薪資落點報表。

---

## 1. 整體架構

```
使用者 LINE 訊息
    │
    ▼
app.py（Flask，收 LINE webhook）
    │  轉發文字給 OpenClaw Gateway（HTTP，帶 session 識別碼）
    ▼
OpenClaw Gateway（本機服務，port 18789）
    │  agent 判斷後呼叫下面三個工具其中之一
    ▼
hospital-salary-tools（自訂 OpenClaw 外掛，TypeScript）
    │  透過 subprocess 呼叫 Python
    ▼
db_query.py / build_data.py / generate_pdf.py（實際查資料庫、算統計、產 PDF）
    │
    ▼
hospital_jobs.db（SQLite，crawler.py 排程寫入）
```

**兩個獨立的執行環境**：
- **Python 這邊**（`linebot/` 資料夾）：Flask app、資料庫查詢、報表產生
- **Node.js 這邊**（`hospital-salary-tools/` 資料夾）：OpenClaw 外掛，登記三個工具給 agent 呼叫，實際計算邏輯還是呼叫 Python 完成，外掛本身不重寫查詢邏輯

**為什麼要繞這一圈（不是 agent 自己查資料庫）**：
一開始讓 agent 自己臨場對資料庫寫查詢、自己算統計，結果不穩定（算法時對時錯、不會主動做該做的分組、有時乾脆自己寫一支不存在的腳本去跑）。改成把「查詢/統計/產報表」寫成三個固定、測過的工具，agent 只負責「聽懂使用者要什麼、決定呼叫哪個工具」，結果的正確性才有保障。

---

## 2. 資料夾結構

```
linebot/                          ← 專案根目錄，app.py 在這裡執行
├── README.md                     本文件
├── requirements.txt              Python 套件清單
├── package_for_handoff.py        打包交接用 zip 的腳本
├── .env                          機密設定（金鑰、token）— 不進 git，見「環境設定」
│
├── app.py                        Flask 入口，收 LINE webhook、轉發給 Gateway
├── db_query.py                   所有 SQL 查詢的統一入口
├── hospital_tier.py              醫院名稱 → 評鑑等級 即時比對邏輯
├── hospital_tier_reference.csv   衛福部醫院評鑑等級公開名單（比對用的參照表）
├── classify.py                   職稱關鍵字 → 職業/科別 分類規則
├── dept_llm_fallback.py          關鍵字分類不到科別時，交給 AI 判斷（有本地快取）
├── build_data.py                 組裝報表資料：篩選、統計、分類拆解
├── template.html                 PDF 報表的 Jinja2 排版模板
├── generate_pdf.py               命令列工具：build_data.py + template.html → PDF（Playwright）
├── openclaw_tool_bridge.py       命令列橋接：把 db_query.py 包成 JSON 輸出，給外掛用
│
├── hospital_jobs.db              SQLite 資料庫（爬蟲寫入、所有查詢的資料來源）
├── crawler.py                    104 人力銀行醫院職缺爬蟲
├── pipeline_runner.py            排程執行 crawler、備份、清理
│
├── ai_dept_cache.json            dept_llm_fallback.py 的本地快取（執行後自動產生，不用手動建立）
│
├── skill_server.py               【已不使用】舊架構的本機 skill server（agent 直接呼叫，繞過 Gateway）
├── ai_parser.py                  【已不使用】skill_server.py 的自然語言解析層
├── stats_query.py                【已不使用】skill_server.py 用的統計查詢
├── export_salary_report.py       【已不使用】更早期的 Excel 匯出邏輯（已被 PDF 報表取代）
├── exporter.py                   【已不使用】舊版通用匯出工具
│
├── ai_utils/
│   └── location_normalizer.py    地名模糊比對工具（給 ai_parser.py 用，skill_server.py 那條路徑一起停用中）
│
├── scripts/                      104 醫院評鑑名單的爬取/整理腳本（用來產生 hospital_tier_reference.csv，
│                                  平常不需要跑，名單要更新時才用）
│   ├── scrape_mohw_playwright.py
│   ├── fetch_mohw_list_and_merge.py
│   ├── upsert_hospitals_eval.py
│   ├── check_detail_api.py
│   └── （其餘為當初開發這批腳本時的測試/除錯用途）
│
└── public/exports/                app.py 提供下載的匯出檔案存放處（Excel 舊功能用；
                                    PDF 報表預設存在 ~/.openclaw/workspace/exports，見下方）
```

**PDF 報表的實際存放位置**跟上面這個資料夾**不是同一個**：`hospital_salary_pdf_report` 這個工具預設把檔案存在 `~/.openclaw/workspace/exports/`（可用 `OPENCLAW_EXPORT_DIR` 環境變數覆寫），`app.py` 的 `/exports/<filename>` 下載路由也是讀這個資料夾，不是讀 `public/exports/`。`public/exports/` 只有舊的 Excel 匯出功能還在用。

**外掛在另一個獨立資料夾**（不在 `linebot/` 底下）：

```
hospital-salary-tools/            ← 獨立的 Node.js/TypeScript 專案
├── src/
│   └── index.ts                  外掛本體：登記三個工具，透過 subprocess 呼叫上面的 Python 腳本
├── dist/                         編譯後的 JS（npm run plugin:build 產生，不用手動改）
├── package.json / package-lock.json
├── openclaw.plugin.json          外掛的 manifest（openclaw plugins build 自動產生/更新）
├── tsconfig.json
└── node_modules/                 npm install 產生，不用打包進交接檔
```

---

## 3. 核心程式碼（依資料流順序）

| 檔案 | 語言 | 做什麼 |
|---|---|---|
| `crawler.py` | Python | 排程爬取 104 人力銀行醫院職缺，寫進 `hospital_jobs.db` |
| `pipeline_runner.py` | Python | 排程執行 crawler，處理備份/清理 |
| `hospital_jobs.db` | SQLite | 唯一的資料來源，欄位：`hospital_name`, `job_title`, `salary_type`, `salary_low`, `salary_high`, `location`, `hospital_level`（**不可信，見下方說明**）, `appear_date` 等 |
| `hospital_tier.py` + `hospital_tier_reference.csv` | Python | 把資料庫裡的醫院名稱，即時比對到衛福部公開的醫院評鑑等級名單（醫學中心/區域醫院/地區醫院）。**這才是等級資料的正確來源**，`hospital_jobs.hospital_level` 欄位是舊的、過時的，不要用 |
| `classify.py` | Python | 職稱關鍵字規則，把職缺分類成「職業 - 科別」，例如「護理師 - 加護/重症」 |
| `dept_llm_fallback.py` | Python | 關鍵字規則抓不到科別時，把職稱丟給 Azure OpenAI（gpt-5-mini）猜一個，結果標「（AI判斷）」。有本地快取 `ai_dept_cache.json`，同樣職稱不會重複問 |
| `db_query.py` | Python | 所有 SQL 查詢的統一入口：薪資統計、地區比對、醫院等級比對、地區/縣市對照表（`REGION_COUNTY_MAP` / `REGION_MAP`） |
| `build_data.py` | Python | 組裝 PDF 報表要用的完整資料結構：篩選（地區/職業/醫院等級）、月薪統計、時薪/日薪/年薪另外統計、依科別/依醫院拆解 |
| `template.html` | Jinja2 | PDF 報表的排版模板 |
| `generate_pdf.py` | Python | 命令列工具，串接 `build_data.py` + `template.html`，用 **Playwright**（不是 weasyprint）把 HTML 轉成 PDF |
| `openclaw_tool_bridge.py` | Python | 命令列橋接腳本，把 `db_query.py` 的函式包成 JSON 輸出，給 Node.js 外掛用 subprocess 呼叫 |
| `hospital-salary-tools/src/index.ts` | TypeScript | OpenClaw 外掛本體，登記三個工具：`hospital_salary_stats`、`hospital_salary_by_region`、`hospital_salary_pdf_report`，各自透過 subprocess 呼叫上面的 Python 腳本 |
| `app.py` | Python | Flask app，收 LINE webhook（`/callback`），轉發訊息給 OpenClaw Gateway 的 `/v1/chat/completions`，也提供報表下載路由（`/exports/<filename>`） |

### 已經不再使用、但還留著的檔案
- `skill_server.py`、`ai_parser.py`、`stats_query.py`：舊架構（agent 直接呼叫本機 skill server，而不是走 Gateway + 外掛）留下的程式碼。目前 `app.py` 完全不會呼叫到它們，保留是為了有備援可以退回。
- `export_salary_report.py`：更早期的 Excel 匯出邏輯，已被 PDF 報表取代。
- `run_*.py`、`test_*.py`、`median_sql.py`、`compute_mid_stats.py`、`print_env.py`、`checkdata.py` 等：開發過程中的一次性除錯/測試腳本，不影響系統運作，可以整批清掉。

---

## 4. 環境設定

### 3.1 `.env`（放在 `linebot/` 資料夾根目錄）

```env
LINE_CHANNEL_SECRET=c9acc22f14e6a628659f9d431afc1e03
LINE_CHANNEL_ACCESS_TOKEN=X2q+OGrTikbwldXK+/isBtDtwpdxfmhKKF4F+mTRxdIFSTpTHNv2VsEeuljOs0Ae6h96T4udHPiy9O1kAQ4RWOd/TzELHvp2rnBvCboZePnmVlTCIx2Xi677rLVrWBVcmkivzV+LebX/DKXISrFN4AdB04t89/1O/w1cDnyilFU=
AZURE_OPENAI_ENDPOINT=https://cshitinterngpt5.openai.azure.com/
AZURE_OPENAI_API_KEY=AziRKcd5lgIz4EdHQ3J9MBqvf9Wlj92ngNkLR5u4XRmHr4l6jnE4JQQJ99BHACHYHv6XJ3w3AAABACOGe05W
OPENCLAW_GATEWAY_URL=http://127.0.0.1:18789/v1/chat/completions
OPENCLAW_GATEWAY_TOKEN=1bf5f268d42ab22171c19dd464245f56481d390460281588
PUBLIC_BASE_URL=https://citadel-neurosis-hatless.ngrok-free.dev
```

- `PUBLIC_BASE_URL`：對外可以連到 `app.py` 的網址（開發環境用 ngrok，正式環境要換成固定網域，因為 ngrok 免費版每次重開網址會變）。這個變數 Python（`app.py`）跟 Node（`hospital-salary-tools`）兩邊都會讀，**只用維護這一份**。
- `OPENCLAW_GATEWAY_TOKEN`：去 openclaw 的 Control UI 或 `openclaw dashboard --no-open` 指令拿。**這是機密資訊，不要提交進 git、不要貼在任何對話或文件裡**。

### 3.2 openclaw.json（`~/.openclaw/openclaw.json`）

需要的關鍵設定：

```json5
"tools": {
    "profile": "coding",
    "alsoAllow": [
      "group:plugins"
    ]
  },
  "agents": {
    "defaults": {
      "reasoningDefault": "off",
      "verboseDefault": "off"
    }
  }
}
```

- `tools.profile: "minimal"` + `deny` 那串：**安全性設定**，把 agent 的內建能力（執行指令、讀寫檔案、上網等）全部關掉，只留我們自訂的三個工具能用。這是因為這個 Bot 對外開放、使用者不特定，要防止有人用提示注入誘導 agent 去存取伺服器上的檔案。**這條設定不要移除或放寬**，除非同時想清楚安全性後果。
- `reasoningDefault` / `verboseDefault: "off"`：避免 agent 內部的推理過程外洩到使用者看到的回覆裡。

---

## 5. 主機需要裝的東西

**Python 3.14**，套件見 `requirements.txt`。另外要跑一次：
```
python -m playwright install chromium
```
（PDF 產生用 Playwright 內建的 headless Chromium，這行只需要跑一次）

**Node.js 22+**、**OpenClaw CLI**（`npm install -g openclaw` 或依官方文件安裝），版本要跟 `hospital-salary-tools/package.json` 裡標注的相容。

---

## 6. 怎麼啟動

需要同時跑起來的東西（各自獨立的視窗/程序）：

1. **OpenClaw Gateway**：`openclaw gateway start`（通常是排程服務自動啟動，可用 `openclaw gateway status --deep` 確認）
2. **`app.py`**：`python app.py`（Flask，監聽 5000 port，收 LINE webhook）
3. **對外網址**（開發環境）：`ngrok http 5000`，把產生的網址設回 LINE Developers 後台的 Webhook URL、也更新 `.env` 的 `PUBLIC_BASE_URL`

外掛（`hospital-salary-tools`）不需要另外啟動一個程序——它是被 OpenClaw Gateway 載入執行的，改完程式碼要重新建置＋安裝＋重啟 Gateway（見下方「開發／修改流程」）。

---

## 7. 開發／修改流程

### 改 Python 那邊（`build_data.py` / `generate_pdf.py` / `classify.py` / `db_query.py` 等）
存檔即生效，不用重新建置什麼。下次 Gateway 呼叫工具、工具呼叫 Python 腳本時就會用到新版。

### 改外掛（`hospital-salary-tools/src/index.ts`）
```
cd hospital-salary-tools
npm run plugin:build
openclaw plugins build --entry ./dist/index.js
openclaw plugins install . --force
openclaw gateway stop
openclaw gateway start
```
（第一次安裝用 `openclaw plugins install .` 即可；之後修改要加 `--force`，`openclaw plugins update` 對本機路徑安裝的外掛不會生效）

### 驗證改動有沒有生效
```
openclaw plugins inspect hospital-salary-tools --runtime
```
看 `Status: loaded`、`Tools:` 底下有沒有列出三個工具名稱、`Installed at` 時間是不是最新。

---

## 8. 已知限制 / 之後可以做的事

- **對話沒有記憶**：`app.py` 目前故意不帶 session 識別碼給 Gateway（見 `call_openclaw()` 裡被註解掉的兩行），因為同一個 LINE 使用者的 session 累積太多歷史紀錄後，agent 的回覆會出問題（內部推理外洩、下載連結消失）。代價是每一句話都是獨立的，沒辦法接續對話。**需要的話，之後要做的是「定期清理舊 session」而不是完全不用 session。**
- **ngrok 免費版網址會變**：正式上線前要換成固定網域，不然網址一變，LINE webhook 設定跟 `.env` 都要手動更新。
- **`PUBLIC_BASE_URL` 沒設定時**，`hospital_salary_pdf_report` 這個工具會直接回報錯誤（不會產生報表），這是刻意設計，不是壞掉。

---

## 9. 除錯提醒

- `app.py` 啟動時務必帶 `use_reloader=False`（已經是預設值），否則 Flask 的自動重啟會砍掉正在等 Gateway 回應的背景執行緒，使用者收不到任何回覆。
- Gateway 是用排程服務啟動的，它的 `PATH` 環境變數跟你自己開的命令視窗不一樣，`PYTHON_BIN` 在 `index.ts` 裡是寫死的絕對路徑（`C:\Python314\python.exe`），換機器記得改，或改用 `PYTHON_BIN` 環境變數覆寫。
- 改了 `openclaw.json` 之後，用 `openclaw config get <key>` 確認設定真的套用進去了，不要只看檔案內容就相信它生效。
