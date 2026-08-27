"""
104 醫院職缺爬蟲 (論件計酬與高時薪終極修復版)

------------------
針對「論件計酬被判成日薪」與「高時薪(>500元)被判成日薪」徹底修正：
1. 嚴格攔截論件計酬關鍵字 (按件、計件、每件、專案論件)
2. 將時薪區間上修至 0 ~ 1,500 元 (涵蓋高時薪兼職)
3. 將日薪區間調整至 1,500 ~ 8,000 元，且必須排除論件特徵
"""

import sqlite3
import requests
import time
import random

API_URL = "https://www.104.com.tw/jobs/search/api/jobs"
DB_PATH = "hospital_jobs.db"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.104.com.tw/jobs/search/",
}

def init_db():
    """建立資料表"""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DROP TABLE IF EXISTS hospital_jobs")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS hospital_jobs (
            job_no TEXT PRIMARY KEY,
            hospital_name TEXT,
            job_title TEXT,
            salary_type TEXT,
            salary_low INTEGER,
            salary_high INTEGER,
            location TEXT,
            job_url TEXT,
            appear_date TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()

def fetch_page(page: int, keyword: str = "醫院") -> dict:
    """打一次 API，拿一頁的結果"""
    params = {
        "jobsource": "joblist_search",
        "keyword": keyword,
        "order": 15,
        "pagesize": 20,
        "page": page,
    }
    
    resp = requests.get(API_URL, params=params, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    return resp.json()

def crawl_hospital_jobs(keyword: str = "醫院", max_pages: int = None):
    
    init_db()
    conn = sqlite3.connect(DB_PATH)
    
    first_page = fetch_page(1, keyword)
    total_pages = first_page["metadata"]["pagination"]["lastPage"]
    
    if max_pages:
        total_pages = min(total_pages, max_pages)
        
    print(f"總共 {total_pages} 頁，開始爬取...")
    
    saved_count = 0
    
    for page in range(1, total_pages + 1):
        
        print(f"正在抓第 {page}/{total_pages} 頁")
        data = fetch_page(page, keyword)
        
        for job in data.get("data", []):
            
            # 1. 產業過濾：務必用「等於」精確比對，不要用「包含」，
            #    否則會誤收「獸醫院」「醫美診所」「醫療器材製造業」這些不是醫院的產業別
            industry = job.get("coIndustryDesc", "")
            if industry != "醫院":
                continue
                
            job_no = job.get("jobNo")
            if not job_no:
                continue
                
            hospital_name = job.get("custName")
            job_title = job.get("jobName") or ""
            
            # 確保 low 與 high 轉為整數
            try:
                low = int(job.get("salaryLow", 0))
                high = int(job.get("salaryHigh", 0))
            except (ValueError, TypeError):
                low, high = 0, 0
                
            # 取得職缺網址
            link_dict = job.get("link", {})
            job_url = link_dict.get("job")
            
            if job_url and job_url.startswith("//"):
                job_url = "https:" + job_url
                
            # =========================
            # 精準薪資判定邏輯 (多重比對版)
            # =========================
            salary_desc = str(job.get("salaryDesc", ""))
            
            # 【第一關】絕對面議判斷
            if "面議" in salary_desc or (low == 0 and high == 0) or low == 9999999:
                salary_type = "面議"
            
            # 【第二關】純字串強關鍵字匹配 (salaryDesc 與 職缺名稱特徵)
            elif "論件" in salary_desc or "按件" in salary_desc or "計件" in salary_desc or "每件" in salary_desc:
                salary_type = "論件計酬"
            elif "時薪" in salary_desc or "兼職" in job_title and low <= 1500:
                salary_type = "時薪"
            elif "日薪" in salary_desc or "日領" in salary_desc:
                salary_type = "日薪"
            elif "年薪" in salary_desc:
                salary_type = "年薪"
            elif "月薪" in salary_desc:
                salary_type = "月薪"
                
            # 【第三關】當文字沒寫單位時，進行數字區間與特徵物理推導
            else:
                # 1. 論件計酬的職缺名稱特徵（如：按件計酬、專案、外包）
                if any(k in job_title for k in ["按件", "計件", "論件", "外包", "論案"]):
                    salary_type = "論件計酬"
                # 2. 時薪區間上修至 1500 元 (包含兼職醫師、高階護理、時薪制人員)
                elif 0 < low <= 1500:
                    salary_type = "時薪"
                # 3. 日薪區間調整為 1500 到 8000 元 (典型醫院代班日薪/日領)
                elif 1500 < low < 8000:
                    salary_type = "日薪"
                # 4. 月薪區間 8000 到 30 萬
                elif 8000 <= low < 300000:
                    salary_type = "月薪"
                elif low >= 300000:
                    salary_type = "年薪"
                else:
                    salary_type = "面議"
                
            # 薪資上限修復 (例如：時薪 200 元以上，上限無數字時設定為與 low 相同)
            if salary_type != "面議":
                if high == 0 or high == 9999999:
                    high = low
            
            location = job.get("jobAddrNoDesc")
            appear_date = job.get("appearDate")
            
            conn.execute("""
                INSERT OR REPLACE INTO hospital_jobs
                (job_no, hospital_name, job_title, salary_type, 
                 salary_low, salary_high, location, job_url, appear_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (job_no, hospital_name, job_title, salary_type,
                      low, high, location, job_url, appear_date))
            
            saved_count += 1
            
        conn.commit()
        
        # 隨機延遲防封鎖 (每次請求休息 1.5 ~ 2.5 秒)
        time.sleep(random.uniform(1.5, 2.5))
        
    conn.close()
    
    print(f"完成！共存入 {saved_count} 筆醫院職缺資料到 {DB_PATH}")

if __name__ == "__main__":
    crawl_hospital_jobs()
