from playwright.sync_api import sync_playwright
import json, time, os

START_URL = 'https://openinfo.mohw.gov.tw/Web/C01?type=2'
OUTDIR = os.path.join(os.path.dirname(__file__), '..', 'logs')
os.makedirs(OUTDIR, exist_ok=True)
OUTPATH = os.path.join(OUTDIR, 'mohw_network_capture.jsonl')

captured = []

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        def handle_response(response):
            try:
                req = response.request
                url = response.url
                rtype = req.resource_type
                headers = response.headers
                content_type = headers.get('content-type','')
                if rtype in ('xhr','fetch') or 'application/json' in content_type or 'json' in content_type.lower():
                    try:
                        text = response.text()
                    except Exception:
                        text = ''
                    entry = {
                        'url': url,
                        'resource_type': rtype,
                        'status': response.status,
                        'content_type': content_type,
                        'text_preview': text[:2000]
                    }
                    print('Captured:', url)
                    captured.append(entry)
            except Exception as e:
                print('resp handler error', e)

        page.on('response', handle_response)
        page.goto(START_URL, timeout=60000)
        # wait to allow dynamic XHRs to fire
        time.sleep(5)
        # try interacting: if there is a search or list load, trigger possible actions
        # attempt clicking any buttons that look like pagination or query
        try:
            # click first few buttons
            buttons = page.query_selector_all('button')
            for i, b in enumerate(buttons[:5]):
                try:
                    b.click()
                    time.sleep(1)
                except Exception:
                    pass
        except Exception:
            pass

        # additional wait
        time.sleep(3)
        browser.close()

    # write captured to jsonl
    with open(OUTPATH, 'w', encoding='utf-8') as f:
        for c in captured:
            f.write(json.dumps(c, ensure_ascii=False) + '\n')
    print('Wrote capture to', OUTPATH)

if __name__ == '__main__':
    main()
