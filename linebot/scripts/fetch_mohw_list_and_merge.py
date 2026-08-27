from playwright.sync_api import sync_playwright
import sqlite3, csv, time, os, json, shutil

START_API = 'https://openinfo.mohw.gov.tw/C01/GetPageData'
DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'hospital_jobs.db')
EXPORT_DIR = os.path.join(os.path.dirname(__file__), '..', 'public', 'exports')
os.makedirs(EXPORT_DIR, exist_ok=True)

BACKUP_PATH = DB_PATH + '.bak.' + time.strftime('%Y%m%d-%H%M%S')
# backup DB
if os.path.exists(DB_PATH):
    shutil.copy2(DB_PATH, BACKUP_PATH)
    print('DB backed up to', BACKUP_PATH)
else:
    print('No DB found at', DB_PATH)

results = []

with sync_playwright() as p:
    req_ctx = p.request.new_context()
    # observed API requires a JSON body where 'data' is a stringified JSON with TYPE and currentPage
    # build a helper to post a page
    def post_page(page_no, page_size=50):
        inner = {
            'TYPE': '2',
            'ZONE_AREA_CODE': '',
            'BAS_NAME': '',
            'BAS_AGENCY_ID': '',
            'KIND': '',
            'depList': '',
            'searchmoreList': '',
            'HA': '',
            'LIC': '',
            'ASSESS': '',
            'currentPage': page_no,
            'pageSize': str(page_size)
        }
        payload = {
            'data': json.dumps(inner, ensure_ascii=False),
            'device': 'Windows',
            'browser': 'Chrome',
            'token': ''
        }
        headers = {'content-type': 'application/json', 'x-requested-with': 'XMLHttpRequest'}
        return req_ctx.post(START_API, data=json.dumps(payload, ensure_ascii=False), headers=headers)

    # first call to get pagination info
    r0 = post_page(1, page_size=5)
    print('first call status', r0.status)
    try:
        j = r0.json()
    except Exception as e:
        print('failed parse json', e)
        j = None

    if not j or 'totalPage' not in j:
        print('Could not obtain pagination info from API; abort')
    else:
        total_page = int(j.get('totalPage', 1))
        total_record = int(j.get('totalRecord', 0))
        print('total_page', total_page, 'total_record', total_record)
        # iterate pages with a reasonable page size
        page_size = 50
        for pnum in range(1, total_page+1):
            print('fetch page', pnum)
            try:
                r = post_page(pnum, page_size=page_size)
                if r.status != 200:
                    print('page', pnum, 'status', r.status)
                    continue
                data = r.json()
                for item in data.get('list', []):
                    results.append(item)
            except Exception as e:
                print('page', pnum, 'error', e)

    req_ctx.dispose()

print('collected', len(results), 'items')
# normalize and write sample CSV
rows = []
for it in results:
    rows.append({
        'bas_agency_id': it.get('BAS_AGENCY_ID'),
        'bas_name': it.get('BAS_NAME'),
        'area_name': it.get('AREA_NAME'),
        'zone_name': it.get('ZONE_NAME'),
        'zone_code': it.get('ZONE_CODE')
    })

ts = time.strftime('%Y%m%d-%H%M%S')
csvname = f'hospitals_list_{ts}.csv'
csvpath = os.path.join(EXPORT_DIR, csvname)
with open(csvpath, 'w', newline='', encoding='utf-8') as f:
    writer = csv.DictWriter(f, fieldnames=['bas_agency_id','bas_name','area_name','zone_name','zone_code'])
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
print('Wrote list CSV', csvpath)

# write to DB: create hospitals_eval table (without grades yet) and insert unique bas_agency_id entries
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()
cur.execute('''
CREATE TABLE IF NOT EXISTS hospitals_eval (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bas_agency_id TEXT UNIQUE,
    hospital_name TEXT,
    eval_grade TEXT,
    eval_date TEXT,
    eval_detail_url TEXT,
    raw_summary TEXT,
    source_scraped_at TEXT
)
''')
conn.commit()

inserted = 0
for r in rows:
    try:
        cur.execute('INSERT OR IGNORE INTO hospitals_eval (bas_agency_id,hospital_name,source_scraped_at) VALUES (?,?,?)',
                    (r['bas_agency_id'], r['bas_name'], time.strftime('%Y-%m-%d %H:%M:%S')))
        if cur.rowcount:
            inserted += 1
    except Exception as e:
        print('db insert error', e)
conn.commit()
print('Inserted', inserted, 'new hospitals into hospitals_eval')

# optionally, attempt fuzzy matching to hospital_jobs
from difflib import get_close_matches
cur.execute('PRAGMA table_info(hospital_jobs)')
cols = cur.fetchall()
# check if hospital_jobs has hospital_name column
has_hospital_name = any('hospital_name' in c for c in [col[1] for col in cols])
if has_hospital_name:
    # build mapping of job id to hospital_name
    cur.execute('SELECT rowid, hospital_name FROM hospital_jobs')
    jobs = cur.fetchall()
    job_names = [j[1] for j in jobs]
    # for each hospital in hospitals_eval, find best match
    cur.execute('SELECT id, bas_agency_id, hospital_name FROM hospitals_eval')
    he_vals = cur.fetchall()
    updates = []
    for hid, basid, hname in he_vals:
        if not hname:
            continue
        candidates = get_close_matches(hname, job_names, n=1, cutoff=0.8)
        if candidates:
            matched = candidates[0]
            # find job rowid
            for jr, jn in jobs:
                if jn == matched:
                    updates.append((hid, jr, matched))
                    break
    print('Found', len(updates), 'matches to job rows (preview)')
    # store matches into a helper table for manual review
    cur.execute('''CREATE TABLE IF NOT EXISTS hospitals_eval_matches (
        eval_id INTEGER,
        job_rowid INTEGER,
        matched_name TEXT,
        matched_at TEXT
    )''')
    for hid, jr, matched in updates:
        cur.execute('INSERT INTO hospitals_eval_matches (eval_id,job_rowid,matched_name,matched_at) VALUES (?,?,?,?)', (hid,jr,matched,time.strftime('%Y-%m-%d %H:%M:%S')))
    conn.commit()
    print('Wrote matches table with', len(updates), 'entries')
else:
    print('hospital_jobs table does not have hospital_name column; skipping matching')

conn.close()
print('Done')
