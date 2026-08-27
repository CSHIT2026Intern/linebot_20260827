from playwright.sync_api import sync_playwright
import json, time, os

START_URL = 'https://openinfo.mohw.gov.tw/Web/C01?type=2'
OUTDIR = os.path.join(os.path.dirname(__file__), '..', 'logs')
os.makedirs(OUTDIR, exist_ok=True)
OUTPATH = os.path.join(OUTDIR, 'mohw_requests_full.jsonl')

captured = []

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        def handle_response(response):
            try:
                req = response.request
                url = response.url
                if 'GetPageData' in url or 'GetAreaList' in url:
                    entry = {
                        'url': url,
                        'method': req.method,
                        'headers': dict(req.headers),
                        'post_data': req.post_data or None,
                        'status': response.status,
                        'resp_text': None
                    }
                    try:
                        entry['resp_text'] = response.text()[:10000]
                    except Exception:
                        entry['resp_text'] = None
                    print('Captured request for', url)
                    captured.append(entry)
            except Exception as e:
                print('resp handler error', e)

        page.on('response', handle_response)
        page.goto(START_URL, timeout=60000)
        time.sleep(5)
        # try clicking potential controls to trigger more calls
        try:
            for btn in page.query_selector_all('a')[:10]:
                try:
                    btn.click()
                    time.sleep(0.5)
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(2)
        browser.close()

    with open(OUTPATH, 'w', encoding='utf-8') as f:
        for c in captured:
            f.write(json.dumps(c, ensure_ascii=False) + '\n')
    print('Wrote', OUTPATH)

if __name__ == '__main__':
    main()
