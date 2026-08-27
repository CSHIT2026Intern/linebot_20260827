import os, csv, time
from db_query import search_jobs

EXPORT_DIR = os.path.join(os.path.dirname(__file__), 'public', 'exports')
os.makedirs(EXPORT_DIR, exist_ok=True)


def export_jobs_to_csv(keyword=None, hospital=None, location=None, region=None, hospital_type=None):
    # fetch all matching jobs (large limit)
    rows = search_jobs(hospital=hospital, keyword=keyword, location=location, region=region, hospital_type=hospital_type, limit=100000)
    ts = time.strftime('%Y%m%d-%H%M%S')
    filename = f'jobs_export_{ts}.csv'
    outpath = os.path.join(EXPORT_DIR, filename)
    # Use UTF-8 with BOM so Excel on Windows can detect UTF-8 correctly and avoid garbled characters.
    # Also include hospital_level in the export to make the CSV more useful.
    with open(outpath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['job_no','hospital_name','job_title','salary_type','salary_low','salary_high','location','hospital_level','job_url','appear_date','updated_at'])
        for r in rows:
            writer.writerow([
                r.get('job_no'), r.get('hospital_name'), r.get('job_title'), r.get('salary_type'),
                r.get('salary_low'), r.get('salary_high'), r.get('location'), r.get('hospital_level'), r.get('job_url'), r.get('appear_date'), r.get('updated_at')
            ])
    return filename, outpath
