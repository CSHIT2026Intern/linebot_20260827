import os
import sys
import sqlite3
import shutil
import subprocess
import json
from datetime import datetime
from pathlib import Path

# 路徑改成不寫死：linebot 資料夾就是「這支檔案所在的資料夾」；
# workspace 預設抓使用者家目錄底下的 .openclaw\workspace。
# 兩個都可以用環境變數覆寫，方便換機器或 demo。
LINEBOT_DIR = Path(os.environ.get("LINEBOT_DIR", Path(__file__).resolve().parent))
WORKSPACE_DIR = Path(
    os.environ.get("OPENCLAW_WORKSPACE", Path.home() / ".openclaw" / "workspace")
)
DB_PATH = LINEBOT_DIR / "hospital_jobs.db"
OUTPUT_DIR = WORKSPACE_DIR / "levels_import_output"
EXPORTS_DIR = LINEBOT_DIR / "public" / "exports"

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(EXPORTS_DIR, exist_ok=True)

now = datetime.now()
TS = now.strftime("%Y%m%d_%H%M%S")

log_path = OUTPUT_DIR / f"pipeline_log_{TS}.txt"
error_path = OUTPUT_DIR / f"pipeline_error_{TS}.log"
summary_path = OUTPUT_DIR / f"pipeline_summary_{TS}.json"
backup_records = OUTPUT_DIR / "backup_records.txt"

errors = []
files_exported = []
push_status = "not_attempted"

def log(msg):
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(msg + "\n")

def run_cmd(cmd, cwd=None, timeout=1200):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, shell=False)
        out = p.stdout or ""
        err = p.stderr or ""
        combined = (f"$ {' '.join(cmd)}\n" + out + err).strip()
        log(combined)
        return p.returncode, out, err
    except subprocess.TimeoutExpired as e:
        msg = f"TIMEOUT: {' '.join(cmd)}\n"
        log(msg)
        return 124, "", msg
    except Exception as e:
        log(f"EXCEPTION running {' '.join(cmd)}: {e}")
        return 1, "", str(e)

# Helper to detect probable jobs table name
def detect_jobs_table(conn):
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [r[0] for r in cur.fetchall()]
    for cand in ['jobs', 'hospital_jobs', 'job', 'job_table']:
        if cand in tables:
            return cand
    # fallback: pick table name containing 'job' or 'jobs'
    for t in tables:
        if 'job' in t.lower():
            return t
    # last resort
    return tables[0] if tables else None

# count rows
def count_rows(db_path):
    if not db_path.exists():
        return 0, None
    try:
        conn = sqlite3.connect(str(db_path))
        table = detect_jobs_table(conn)
        if not table:
            return 0, None
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) FROM '{table}'")
        n = cur.fetchone()[0]
        conn.close()
        return n, table
    except Exception as e:
        errors.append(f"count_rows error: {e}")
        return 0, None

# Step 0: initial count before crawler
initial_count, table_name = count_rows(DB_PATH)
log(f"Initial count: {initial_count} (table: {table_name})")

# Step 1: run crawler to fetch incremental updates
try:
    crawler_cmd = [sys.executable, str(LINEBOT_DIR / 'scripts' / 'crawler.py')]
    rc, out, err = run_cmd(crawler_cmd, cwd=str(LINEBOT_DIR))
    if rc != 0:
        errors.append(f"Crawler exited with code {rc}. stderr: {err}")
except Exception as e:
    errors.append(f"Crawler run failed: {e}")

# Step 1b: count after crawler
after_count, table_name_after = count_rows(DB_PATH)
log(f"After crawler count: {after_count} (table: {table_name_after})")

new_rows_count = 0
if table_name and table_name_after and table_name == table_name_after:
    new_rows_count = max(0, after_count - initial_count)
else:
    # If table name changed or not detected, set new_rows_count as difference of reported counts
    new_rows_count = max(0, after_count - initial_count)

# Step 2: create timestamped backup before modifications
try:
    bak_name = f"hospital_jobs.db.bak.pipeline.{TS}"
    bak_path = LINEBOT_DIR / bak_name
    shutil.copy2(DB_PATH, bak_path)
    with open(backup_records, 'a', encoding='utf-8') as f:
        f.write(str(bak_path) + "\n")
    log(f"Created backup: {bak_path}")
except Exception as e:
    errors.append(f"Backup failed: {e}")

# Step 3: run merge/normalization pipeline scripts
merge_scripts = [WORKSPACE_DIR / 'import_and_merge_levels.py', WORKSPACE_DIR / 'apply_suggestions.py']
for script in merge_scripts:
    if script.exists():
        try:
            cmd = [sys.executable, str(script)]
            rc, out, err = run_cmd(cmd, cwd=str(WORKSPACE_DIR))
            if rc != 0:
                errors.append(f"Script {script} exited {rc}. stderr: {err}")
        except Exception as e:
            errors.append(f"Running {script} failed: {e}")
    else:
        log(f"Script not found (skipping): {script}")

# Step 4: Produce exports
export_files = []
try:
    # Export CSV (UTF-8 BOM) by querying the DB
    conn = sqlite3.connect(str(DB_PATH))
    table = table_name_after or table_name or detect_jobs_table(conn)
    if table:
        import csv
        csv_path = EXPORTS_DIR / f"jobs_export_{TS}.csv"
        with open(csv_path, 'w', encoding='utf-8-sig', newline='') as csvfile:
            cur = conn.cursor()
            cur.execute(f"PRAGMA table_info('{table}')")
            cols = [r[1] for r in cur.fetchall()]
            cur.execute(f"SELECT * FROM '{table}'")
            writer = csv.writer(csvfile)
            writer.writerow(cols)
            for row in cur:
                writer.writerow(row)
        export_files.append(str(csv_path))
        files_exported.append(str(csv_path))
        log(f"Exported CSV: {csv_path}")
    else:
        errors.append("No table detected to export CSV")
    conn.close()
except Exception as e:
    errors.append(f"CSV export failed: {e}")

# Try to run export_to_xlsx.py to produce XLSX copy (expected to write jobs_export_latest.xlsx)
xlsx_path = EXPORTS_DIR / "jobs_export_latest.xlsx"
try:
    exporter_script = WORKSPACE_DIR / 'export_to_xlsx.py'
    if exporter_script.exists():
        rc, out, err = run_cmd([sys.executable, str(exporter_script), str(xlsx_path)], cwd=str(WORKSPACE_DIR))
        if rc == 0 and xlsx_path.exists():
            export_files.append(str(xlsx_path))
            files_exported.append(str(xlsx_path))
            log(f"Exported XLSX: {xlsx_path}")
        else:
            # Some exporter scripts might write to cwd or another path; try to find likely xlsx
            # search EXPORTS_DIR for recent xlsx
            candidates = sorted(EXPORTS_DIR.glob('*.xlsx'), key=lambda p: p.stat().st_mtime, reverse=True)
            if candidates:
                found = candidates[0]
                export_files.append(str(found))
                files_exported.append(str(found))
                log(f"Found XLSX candidate: {found}")
            else:
                errors.append(f"export_to_xlsx.py did not produce XLSX at {xlsx_path}")
    else:
        log(f"export_to_xlsx.py not found at {exporter_script}")
except Exception as e:
    errors.append(f"XLSX export failed: {e}")

# Step 5: build summary JSON
try:
    total_rows = after_count
    rows_with_level = None
    # Attempt to compute rows with non-null level column if present
    try:
        conn = sqlite3.connect(str(DB_PATH))
        cur = conn.cursor()
        # detect a column named 'level' or 'hospital_level'
        cur.execute(f"PRAGMA table_info('{table}')")
        cols = [r[1] for r in cur.fetchall()]
        level_col = None
        for c in ['level', 'hospital_level', 'lvl']:
            if c in cols:
                level_col = c
                break
        if level_col:
            cur.execute(f"SELECT COUNT(*) FROM '{table}' WHERE " + level_col + " IS NOT NULL AND TRIM(" + level_col + ")!=''")
            rows_with_level = cur.fetchone()[0]
        conn.close()
    except Exception as e:
        log(f"rows_with_level check failed: {e}")

    summary = {
        'timestamp': now.strftime('%Y-%m-%dT%H:%M:%S'),
        'backup_path': str(bak_path) if 'bak_path' in locals() else None,
        'new_rows_count': new_rows_count,
        'total_rows': total_rows,
        'rows_with_level': rows_with_level,
        'files_exported': files_exported,
        'errors': errors,
    }
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    log(f"Wrote summary: {summary_path}")
except Exception as e:
    errors.append(f"Writing summary failed: {e}")

# Step 6: Push LINE notification using existing helper scripts
# Try common helpers in workspace
line_token = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN')
# fallback to .env in WORKSPACE_DIR
if not line_token:
    env_path = WORKSPACE_DIR / '.env'
    if env_path.exists():
        try:
            with open(env_path, 'r', encoding='utf-8') as f:
                for line in f:
                    if line.strip().startswith('LINE_CHANNEL_ACCESS_TOKEN'):
                        parts = line.strip().split('=',1)
                        if len(parts) == 2:
                            line_token = parts[1].strip().strip('"').strip("'")
        except Exception as e:
            log(f"Failed reading .env: {e}")

push_scripts = [WORKSPACE_DIR / 'push_xlsx_link.py', WORKSPACE_DIR / 'auto_push_ngrok.py']
posted = False
push_errors = []
for script in push_scripts:
    if script.exists():
        try:
            cmd = [sys.executable, str(script), str(summary_path)]
            # many push scripts read env token; ensure it's in environment
            env = os.environ.copy()
            if line_token:
                env['LINE_CHANNEL_ACCESS_TOKEN'] = line_token
            p = subprocess.run(cmd, cwd=str(WORKSPACE_DIR), capture_output=True, text=True, env=env)
            log(p.stdout)
            log(p.stderr)
            if p.returncode == 0:
                posted = True
                push_status = f"pushed_via_{script.name}"
                break
            else:
                push_errors.append(f"{script.name} exited {p.returncode}: {p.stderr}")
        except Exception as e:
            push_errors.append(f"running {script.name} failed: {e}")
    else:
        log(f"Push script not found (skipping): {script}")

if not posted:
    # fallback: try a minimal push via a small built-in notifier if token present
    if line_token:
        try:
            import requests
            msg = f"Jobs pipeline {now.strftime('%Y-%m-%d %H:%M:%S')} - {len(files_exported)} files exported. XLSX: " + (files_exported[-1] if files_exported else 'none')
            headers = {'Authorization': f'Bearer {line_token}'}
            payload = {'message': msg}
            r = requests.post('https://api.line.me/v2/bot/message/push', headers=headers, json={'to':'', 'messages':[{'type':'text','text':msg}]})
            # Note: sending to specific user requires userId; this is best-effort and may fail
            if r.status_code in (200,201):
                posted = True
                push_status = 'pushed_via_requests'
            else:
                push_errors.append(f'LINE push failed status {r.status_code}: {r.text}')
        except Exception as e:
            push_errors.append(f'fallback LINE push failed: {e}')
    else:
        push_errors.append('No LINE token available; skipping direct push')

if push_errors:
    for pe in push_errors:
        errors.append(pe)

# Step 7: On any step failure, write error file
if errors:
    with open(error_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(errors))
    log(f"Wrote error log: {error_path}")

# Final output: print summary path and push status
print(json.dumps({'summary_path': str(summary_path), 'push_status': push_status, 'errors': errors}, ensure_ascii=False))
