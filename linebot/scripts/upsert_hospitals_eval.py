import sqlite3, csv, os, time, glob, json

WORKDIR = os.path.dirname(__file__)
DB_PATH = os.path.join(WORKDIR, '..', 'hospital_jobs.db')
EXPORT_DIR = os.path.join(WORKDIR, '..', 'public', 'exports')
LOGS = os.path.join(WORKDIR, '..', 'logs', 'mohw_requests_full.jsonl')

# find latest hospitals_list csv
lists = sorted(glob.glob(os.path.join(EXPORT_DIR, 'hospitals_list_*.csv')))
if not lists:
    print('No hospitals_list CSV found in', EXPORT_DIR)
    raise SystemExit(1)
csvpath = lists[-1]
print('Using list CSV:', csvpath)

conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()
# ensure columns exist
existing = [c[1] for c in cur.execute("PRAGMA table_info(hospitals_eval)").fetchall()]
print('existing columns:', existing)
needed = ['bas_agency_id','hospital_name','eval_grade','eval_date','eval_detail_url','raw_summary','source_scraped_at']
for col in needed:
    if col not in existing:
        if col in ('eval_grade','eval_date','eval_detail_url','raw_summary','source_scraped_at'):
            cur.execute(f"ALTER TABLE hospitals_eval ADD COLUMN {col} TEXT")
            print('Added column', col)
        elif col=='bas_agency_id':
            cur.execute(f"ALTER TABLE hospitals_eval ADD COLUMN {col} TEXT")
            print('Added column', col)
conn.commit()

# load CSV and upsert
inserted = 0
updated = 0
with open(csvpath, 'r', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    for r in reader:
        bas = r.get('bas_agency_id')
        name = r.get('bas_name')
        area = r.get('area_name')
        zone = r.get('zone_name')
        # try to find by bas_agency_id
        row = None
        if bas:
            cur.execute('SELECT id FROM hospitals_eval WHERE bas_agency_id=?', (bas,))
            row = cur.fetchone()
        if not row and name:
            cur.execute('SELECT id FROM hospitals_eval WHERE hospital_name=?', (name,))
            row = cur.fetchone()
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        if row:
            cur.execute('UPDATE hospitals_eval SET bas_agency_id=?, hospital_name=?, source_scraped_at=? WHERE id=?', (bas, name, now, row[0]))
            updated += 1
        else:
            cur.execute('INSERT INTO hospitals_eval (bas_agency_id,hospital_name,source_scraped_at) VALUES (?,?,?)', (bas, name, now))
            inserted += 1
conn.commit()
print('Inserted', inserted, 'Updated', updated)

# produce sample CSV (first 10 rows)
cur.execute('SELECT bas_agency_id,hospital_name,eval_grade,eval_date,eval_detail_url,raw_summary,source_scraped_at FROM hospitals_eval LIMIT 10')
sample = cur.fetchall()
if sample:
    ts = time.strftime('%Y%m%d-%H%M%S')
    sample_name = f'hospitals_eval_sample_{ts}.csv'
    sample_path = os.path.join(EXPORT_DIR, sample_name)
    with open(sample_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['bas_agency_id','hospital_name','eval_grade','eval_date','eval_detail_url','raw_summary','source_scraped_at'])
        for row in sample:
            writer.writerow(row)
    print('Wrote sample CSV', sample_path)
else:
    print('No rows in hospitals_eval to sample')

# scan logs for potential detail endpoints
detail_urls = set()
if os.path.exists(LOGS):
    with open(LOGS, 'r', encoding='utf-8') as f:
        for line in f:
            try:
                j = json.loads(line)
                url = j.get('url')
                if not url: continue
                if 'GetPageData' in url or 'GetAreaList' in url:
                    continue
                if 'Get' in url and 'C01' in url:
                    detail_urls.add(url)
                # also catch endpoints with 'Detail' or 'Get' patterns
                if any(k in url for k in ['Detail','GetDetail','GetBy','GetInfo','GetAssess']):
                    detail_urls.add(url)
            except Exception:
                pass
print('Potential detail endpoints found:')
for u in sorted(detail_urls):
    print(' ', u)

conn.close()
print('Done')
