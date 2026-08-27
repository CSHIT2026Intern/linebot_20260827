from playwright.sync_api import sync_playwright
import sqlite3, csv, time, os, re

START_URL = 'https://openinfo.mohw.gov.tw/Web/C01?type=2'
WORKDIR = os.path.dirname(__file__)
EXPORT_DIR = os.path.join(WORKDIR, '..', 'public', 'exports')
os.makedirs(EXPORT_DIR, exist_ok=True)
DB_PATH = os.path.join(WORKDIR, '..', 'hospital_jobs.db')

KEYWORDS_GRADE = ['甲等','乙等','丙等','不合格','優等','合格']

def guess_grade(text):
    for kw in KEYWORDS_GRADE:
        if kw in text:
            return kw
    # try regex like '評鑑結果.*?(甲等|乙等|丙等|不合格|優等|合格)'
    m = re.search(r'評鑑結果[^\n\r:：\s，,]*?(甲等|乙等|丙等|不合格|優等|合格)', text)
    if m:
        return m.group(1)
    return None


def main(limit=50):
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(START_URL, timeout=60000)
        page.wait_for_load_state('networkidle', timeout=60000)

        # collect candidate links with 'C01' detail pattern
        anchors = page.query_selector_all('a')
        hrefs = []
        for a in anchors:
            href = a.get_attribute('href')
            text = (a.inner_text() or '').strip()
            if not href:
                continue
            if 'C01' in href and href not in hrefs:
                hrefs.append(href)
            # also add ones containing '評鑑' in text
            elif '評鑑' in text and href not in hrefs:
                hrefs.append(href)
        # normalize to absolute
        abs_links = []
        for h in hrefs:
            if h.startswith('http'):
                abs_links.append(h)
            else:
                abs_links.append(page.url.rstrip('/') + '/' + h.lstrip('/'))

        # dedupe
        seen = set()
        abs_links = [x for x in abs_links if not (x in seen or seen.add(x))]

        # limit
        abs_links = abs_links[:limit]

        for idx, link in enumerate(abs_links, 1):
            print(f'[{idx}/{len(abs_links)}] Visiting', link)
            try:
                page.goto(link, timeout=60000)
                page.wait_for_load_state('networkidle', timeout=30000)
                text = page.inner_text('body')
                title = page.title() or ''
                # try to extract hospital name from title or h1
                hospital = None
                if title:
                    hospital = title.split('-')[0].strip()
                try:
                    h1 = page.query_selector('h1')
                    if h1:
                        t = (h1.inner_text() or '').strip()
                        if t:
                            hospital = t
                except Exception:
                    pass

                grade = guess_grade(text)
                # try to find date
                mdate = None
                m = re.search(r'(\d{4}/\d{1,2}/\d{1,2})', text)
                if m:
                    mdate = m.group(1)

                results.append({
                    'hospital_name': hospital or '',
                    'eval_grade': grade or '',
                    'eval_date': mdate or '',
                    'eval_detail_url': link,
                    'raw_summary': text[:200].replace('\n',' '),
                    'scraped_at': time.strftime('%Y-%m-%d %H:%M:%S')
                })
            except Exception as e:
                print('visit failed', link, e)

        browser.close()

    # write CSV sample
    ts = time.strftime('%Y%m%d-%H%M%S')
    csvname = f'hospitals_eval_sample_{ts}.csv'
    csvpath = os.path.join(EXPORT_DIR, csvname)
    with open(csvpath, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['hospital_name','eval_grade','eval_date','eval_detail_url','raw_summary','scraped_at'])
        writer.writeheader()
        for r in results:
            writer.writerow(r)
    print('Wrote sample CSV', csvpath)

    # write to DB: create hospitals_eval table and insert rows
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
    CREATE TABLE IF NOT EXISTS hospitals_eval (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        hospital_name TEXT,
        eval_grade TEXT,
        eval_date TEXT,
        eval_detail_url TEXT,
        raw_summary TEXT,
        source_scraped_at TEXT
    )
    ''')
    conn.commit()

    for r in results:
        cur.execute('''INSERT INTO hospitals_eval (hospital_name,eval_grade,eval_date,eval_detail_url,raw_summary,source_scraped_at)
                       VALUES (?,?,?,?,?,?)''', (r['hospital_name'], r['eval_grade'], r['eval_date'], r['eval_detail_url'], r['raw_summary'], r['scraped_at']))
    conn.commit()
    print('Inserted', len(results), 'rows into hospitals_eval')
    conn.close()

    return csvpath, len(results)

if __name__ == '__main__':
    path, count = main(limit=20)
    print('Done', path, count)
