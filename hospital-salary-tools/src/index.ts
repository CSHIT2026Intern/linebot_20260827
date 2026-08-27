import { Type } from "typebox";
import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import path from "node:path";
import fs from "node:fs";
import os from "node:os";
import dotenv from "dotenv";

const execFileAsync = promisify(execFile);

// linebot 專案資料夾。這支外掛是被 Gateway 從別的資料夾載入執行的，
// 沒辦法用「相對於自己」的方式推算出 linebot 在哪，所以一定要有一個
// 絕對路徑。優先吃 LINEBOT_DIR 環境變數；沒設定就用下面這個預設值。
// 換機器/交接/demo 時，設環境變數 LINEBOT_DIR 就好，不用改程式碼。
const LINEBOT_DIR =
  process.env.LINEBOT_DIR ?? "C:\\Users\\cjj91\\Downloads\\linebot";
const BRIDGE_SCRIPT = path.join(LINEBOT_DIR, "openclaw_tool_bridge.py");
const GENERATE_PDF_SCRIPT = path.join(LINEBOT_DIR, "generate_pdf.py");
const DB_PATH = path.join(LINEBOT_DIR, "hospital_jobs.db");
const PYTHON_BIN = process.env.PYTHON_BIN ?? "C:\\Python314\\python.exe";

// 產出的報表保留幾天，超過就在下次產報表時自動刪掉。
const RETENTION_DAYS = Number(process.env.REPORT_RETENTION_DAYS ?? 7);

// PDF 產報表工具（跟 app.py 是各自獨立的 process，不會共用 app.py 讀進去
// 的環境變數，所以這裡自己重新讀一次 linebot 資料夾底下的 .env，
// 拿 PUBLIC_BASE_URL / OPENCLAW_EXPORT_DIR——這樣以後只要維護那一份
// .env，兩邊都讀得到，不用兩處分別改。讀不到就照 app.py 自己的預設值
// 走（同一個資料夾），兩邊才會真的指向同一批檔案。
const dotenvPath = path.join(LINEBOT_DIR, ".env");
if (fs.existsSync(dotenvPath)) {
  dotenv.config({ path: dotenvPath });
}
const PUBLIC_BASE_URL = process.env.PUBLIC_BASE_URL ?? "";
const EXPORT_DIR =
  process.env.OPENCLAW_EXPORT_DIR ??
  path.join(os.homedir(), ".openclaw", "workspace", "exports");

interface BridgeResult {
  ok: boolean;
  data?: unknown;
  error?: string;
}

async function runBridge(args: string[]): Promise<BridgeResult> {
  const { stdout } = await execFileAsync(PYTHON_BIN, [BRIDGE_SCRIPT, ...args], {
    timeout: 30_000,
    cwd: LINEBOT_DIR,
    env: { ...process.env, LINEBOT_DIR },
  });
  return JSON.parse(stdout.trim()) as BridgeResult;
}

export default defineToolPlugin({
  id: "hospital-salary-tools",
  name: "Hospital Salary Tools",
  description:
    "查詢醫院職缺薪資統計的固定、經過測試的工具，取代 agent 自己臨場對資料庫寫查詢。",
  tools: (tool) => [
    tool({
      name: "hospital_salary_stats",
      label: "醫院職缺薪資統計",
      description:
        "查詢指定職業/醫院/地區的月薪統計（平均、中位數、最低、最高、四分位數）。" +
        "固定只計入月薪職缺，會排除面議、年薪、時薪、日薪、論件計酬。" +
        "使用者問「XX 平均薪水多少」「XX 薪資中位數」這類單一數字統計時用這個。",
      parameters: Type.Object({
        keyword: Type.Optional(
          Type.String({ description: "職稱關鍵字，例如「護理師」「藥師」" }),
        ),
        hospital: Type.Optional(
          Type.String({ description: "醫院名稱關鍵字" }),
        ),
        location: Type.Optional(
          Type.String({ description: "地區/縣市關鍵字，例如「台北市」" }),
        ),
      }),
      async execute({ keyword, hospital, location }) {
        const args = ["salary_stats"];
        if (keyword) args.push("--keyword", keyword);
        if (hospital) args.push("--hospital", hospital);
        if (location) args.push("--location", location);

        const result = await runBridge(args);
        if (!result.ok) {
          return `查詢失敗：${result.error ?? "未知錯誤"}`;
        }
        return result.data;
      },
    }),
    tool({
      name: "hospital_salary_by_region",
      label: "依地區分組薪資統計",
      description:
        "依北部/中部/南部/東部分組列出指定職業的月薪統計。" +
        "使用者問「依地區比較」「北中南東部薪水差多少」，或沒有指定地區、" +
        "但想看整體地區分布時，一律用這個工具，不要自己手動查詢後分組。" +
        "固定只計入月薪職缺，會排除面議、年薪、時薪、日薪、論件計酬。",
      parameters: Type.Object({
        keyword: Type.Optional(
          Type.String({ description: "職稱關鍵字，例如「護理師」「藥師」" }),
        ),
      }),
      async execute({ keyword }) {
        const args = ["salary_by_region"];
        if (keyword) args.push("--keyword", keyword);

        const result = await runBridge(args);
        if (!result.ok) {
          return `查詢失敗：${result.error ?? "未知錯誤"}`;
        }
        return result.data;
      },
    }),
    tool({
      name: "hospital_salary_pdf_report",
      label: "薪資落點 PDF 報表",
      description:
        "產生一份完整的薪資落點 PDF 報表（含摘要、地區分布、依科別統計、" +
        "各醫院比較、附錄完整清單），回傳一個下載連結。" +
        "使用者要求「產報表」「PDF」「匯出」「完整報告」「報告書」這類需求時，" +
        "必須呼叫這個工具，不要自己用 exec 或寫檔案的方式產生 PDF、" +
        "也不要自己執行 Python 腳本——這個工具已經包含完整的資料查詢、" +
        "排版、轉檔邏輯，自己重新實作只會產生格式錯誤、內容不完整的檔案。" +
        "單純問一個數字（平均/中位數）不要用這個，太慢，改用 " +
        "hospital_salary_stats 或 hospital_salary_by_region。" +
        "這個工具執行需要十幾秒到一分多鐘（開啟 AI 科別判斷時較久），請耐心等待結果，不要在等待中重複呼叫。" +
        "【重要】這個工具回傳的文字（包含下載連結）已經是完整、可以直接給使用者看的訊息。" +
        "請直接把它交給使用者，不要重述第二次、不要在前後另外加一段自己的說明或提問。" +
        "整則回覆只需要包含這段文字本身，簡潔即可。",
      parameters: Type.Object({
        region: Type.Optional(
          Type.String({
            description: "地區，例如「北部」「中部」「南部」「東部」，或直接填縣市名稱，例如「台中市」。不填代表全地區。",
          }),
        ),
        occupation: Type.Optional(
          Type.String({
            description:
              "職業關鍵字，例如「護理師」「藥師」。可以用逗號分隔傳多個關鍵字，" +
              "任一命中就算，例如查資訊室可以傳「資訊,MIS,系統管理,資安」——" +
              "因為實際職稱寫法很分歧，只用單一關鍵字常常查不到東西。不填代表全職業。",
          }),
        ),
        hospitalLevel: Type.Optional(
          Type.String({
            description:
              "醫院評鑑等級，例如「醫學中心」「區域醫院」「地區醫院」。不填代表不篩選等級。" +
              "注意：評鑑等級資料是跟 104 職缺資料比對出來的，比對不到的醫院（通常是未參與" +
              "評鑑的中小型醫院）會被排除在統計外，報表裡會註明被排除的醫院數量。",
          }),
        ),
        aiCategory: Type.Optional(
          Type.Boolean({
            description:
              "是否開啟 AI 科別補判斷。開啟後，職稱裡沒寫明科別的職缺（例如「病房護理師」）" +
              "會交給 AI 從固定的科別清單裡猜一個，分類會細緻很多，猜出來的會標「（AI判斷）」。" +
              "代價是產報表會變慢（第一次沒快取時可能多花 10-40 秒）並消耗 AI 額度。" +
              "預設開啟；使用者明確說「快一點」「不要 AI 判斷」時才設成 false。",
          }),
        ),
      }),
      async execute({ region, occupation, hospitalLevel, aiCategory }) {
        if (!PUBLIC_BASE_URL) {
          return (
            "無法產生報表下載連結：linebot 資料夾的 .env 裡沒有設定 " +
            "PUBLIC_BASE_URL（對外可連到 app.py 的公開網址，例如 ngrok " +
            "網址）。請先設定這個環境變數再重試。"
          );
        }

        fs.mkdirSync(EXPORT_DIR, { recursive: true });

        // 順手清掉 7 天前的舊報表：每次產新報表時做一次，不用另外設排程。
        // 一來避免 exports 資料夾無限長大塞爆硬碟，二來舊報表的下載連結
        // 是公開網址、沒有權限控管，放著不管等於一直開著一個小小的資料
        // 外洩面。清理失敗不影響產報表本身，所以整段包在 try 裡吞掉錯誤。
        try {
          const cutoff = Date.now() - RETENTION_DAYS * 24 * 60 * 60 * 1000;
          for (const f of fs.readdirSync(EXPORT_DIR)) {
            if (!f.startsWith("salary_report_") || !f.endsWith(".pdf")) continue;
            const full = path.join(EXPORT_DIR, f);
            if (fs.statSync(full).mtimeMs < cutoff) fs.unlinkSync(full);
          }
        } catch {
          // 清理是附加動作，失敗就算了，不要讓它擋住產報表
        }

        const filename = `salary_report_${Date.now()}.pdf`;
        const outPath = path.join(EXPORT_DIR, filename);

        const args = [
          GENERATE_PDF_SCRIPT,
          "--db",
          DB_PATH,
          "--out",
          outPath,
        ];
        // 預設開啟 AI 科別補判斷（不帶 --no-ai-fallback）；只有明確傳
        // aiCategory: false 才關掉。第一次跑沒有快取會比較慢，但
        // dept_llm_fallback.py 有本地快取（ai_dept_cache.json），
        // 同樣的職稱問過一次之後就不會再打 LLM。
        if (aiCategory === false) args.push("--no-ai-fallback");
        if (region) args.push("--region", region);
        if (occupation) args.push("--occupation", occupation);
        if (hospitalLevel) args.push("--hospital-level", hospitalLevel);

        try {
          const { stdout } = await execFileAsync(PYTHON_BIN, args, {
            timeout: 150_000,
            cwd: LINEBOT_DIR,
            env: { ...process.env, LINEBOT_DIR },
          });
          // generate_pdf.py 查不到任何職缺時會印出這個標記並且不產檔案，
          // 這時候不要回傳下載連結——一份每個區塊都空白的報表對使用者
          // 沒有意義，還可能被誤以為「這個範圍真的沒人在徵」。
          if (stdout.includes("NO_DATA")) {
            const label = [region, hospitalLevel, occupation].filter(Boolean).join(" ");
            return (
              `查不到符合「${label}」條件的月薪職缺，沒有產生報表。\n` +
              `可以試著放寬條件：換用更通用的職稱關鍵字、拿掉醫院等級限制、或擴大地區範圍。`
            );
          }
        } catch (e) {
          const err = e as { stderr?: string; message?: string };
          return `產生 PDF 時發生錯誤：${err.stderr || err.message || "未知錯誤"}`;
        }

        const downloadUrl = `${PUBLIC_BASE_URL.replace(/\/$/, "")}/exports/${filename}`;
        const label = [region, hospitalLevel, occupation].filter(Boolean).join(" ") || "全部";
        return (
          `已產生「${label}」薪資落點報表，下載連結：\n${downloadUrl}\n` +
          `（連結可能會定期清除，請盡快下載）`
        );
      },
    }),
  ],
});
