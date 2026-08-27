import json, sqlite3, time, os, csv
from playwright.sync_api import sync_playwright

DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'hospital_jobs.db')
EXPORT_DIR = os.path.join(os.path.dirname(__file__), '..', 'public', 'exports')
os.makedirs(EXPORT_DIR, exist_ok=True)

candidate_paths = [
    '/C01/GetDetail', '/C01/GetAssess', '/C01/GetByBAS', '/C01/GetInfo', '/C01/GetById',
    '/C01/GetHospitalDetail', '/C01/GetAssessList', '/C01/GetAssessData', '/C01/GetEvaluate',
    '/C01/GetPageData'
]

found = []

conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()
cur.execute("SELECT bas_agency_id, hospital_name FROM hospitals_eval LIMIT 60")
rows = cur.fetchall()
conn.close()

with sync_playwright() as p:
    req_ctx = p.request.new_context()
    base = 'https://openinfo.mohw.gov.tw'
    for bas, name in rows:
        if not bas:
            continue
        for path in candidate_paths:
            url = base + path
            inner = {
                'TYPE': '2',
                'ZONE_AREA_CODE': '',
                'BAS_NAME': '',
                'BAS_AGENCY_ID': bas,
                'KIND': '',
                'depList': '',
                'searchmoreList': '',
                'HA': '',
                'LIC': '',
                'ASSESS': '',
                'currentPage': 1,
                'pageSize': '5'
            }
            payload = {
                'data': json.dumps(inner, ensure_ascii=False),
                'device': 'Windows',
                'browser': 'Chrome',
                'token': ''
            }
            headers = {'content-type': 'application/json', 'x-requested-with': 'XMLHttpRequest', 'referer': 'https://openinfo.mohw.gov.tw/Web/C01?type=2'}
            try:
                r = req_ctx.post(url, data=json.dumps(payload, ensure_ascii=False), headers=headers, timeout=30000)
                status = r.status
                txt = r.text()[:4000]
                ok = False
                info = None
                try:
                    j = r.json()
                    # search for grade-like keys or assess
                    txtfull = json.dumps(j, ensure_ascii=False)
                    if any(k in txtfull for k in ['RESULT_CODE','ASSESS','assess','評鑑','評']) or ('success' in j and isinstance(j['success'], bool)):
                        ok = True
                        info = j
                except Exception:
                    # fallback check raw text
                    if any(k in txt for k in ['評鑑','甲等','乙等','丙等','不合格','優等','合格']):
                        ok = True
                        info = txt
                if ok:
                    print('Found detail for', bas, name, 'via', path, 'status', status)
                    found.append({'bas': bas, 'name': name, 'path': path, 'status': status, 'resp': info})
                    # once found for this bas, break candidate paths
                    break
            except Exception as e:
                # ignore
                pass
    req_ctx.dispose()

# write sample CSV of found
ts = time.strftime('%Y%m%d-%H%M%S')
csvpath = os.path.join(EXPORT_DIR, f'hospitals_eval_details_found_{ts}.csv')
with open(csvpath, 'w', newline='', encoding='utf-8') as f:
    w = csv.writer(f)
    w.writerow(['bas_agency_id','hospital_name','path','status','summary'])
    for fnd in found:
        summary = ''
        if isinstance(fnd['resp'], dict):
            summary = json.dumps(fnd['resp'] if len(json.dumps(fnd['resp']))<800 else str(list(fnd['resp'].keys())), ensure_ascii=False)
        else:
            summary = (fnd['resp'][:400]).replace('\n',' ')
        w.writerow([fnd['bas'], fnd['name'], fnd['path'], fnd['status'], summary])

print('Wrote', csvpath, 'found', len(found))
