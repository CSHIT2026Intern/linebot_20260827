import os, json, requests
# load access token from .env
env_path = os.path.join(os.path.dirname(__file__), '..', '.env')
access_token = None
with open(env_path, 'r', encoding='utf-8') as f:
    for line in f:
        if line.strip().startswith('LINE_CHANNEL_ACCESS_TOKEN='):
            access_token = line.strip().split('=',1)[1]
            break
if not access_token:
    print('ERROR: LINE_CHANNEL_ACCESS_TOKEN not found')
    raise SystemExit(1)

# read last webhook payload
logp = os.path.join(os.path.dirname(__file__), '..', 'logs', 'webhook_payloads.log')
with open(logp, 'r', encoding='utf-8') as f:
    data = f.read().strip().split('---\n')
    # skip empty items
    items = [d for d in data if d.strip()]
    if not items:
        print('ERROR: no payloads')
        raise SystemExit(1)
    last = items[-1]
    jstart = last.find('{')
    js = last[jstart:]
    payload = json.loads(js)

reply_token = payload['events'][0].get('replyToken')
if not reply_token:
    print('ERROR: replyToken missing')
    raise SystemExit(1)

# read reply text
reply_path = os.path.join(os.path.dirname(__file__), 'last_reply.txt')
with open(reply_path, 'r', encoding='utf-8') as f:
    reply_text = f.read()

url = 'https://api.line.me/v2/bot/message/reply'
headers = {
    'Authorization': 'Bearer ' + access_token,
    'Content-Type': 'application/json'
}
body = {
    'replyToken': reply_token,
    'messages': [
        {'type': 'text', 'text': reply_text}
    ]
}
resp = requests.post(url, headers=headers, data=json.dumps(body, ensure_ascii=False).encode('utf-8'))
print(resp.status_code)
print(resp.text)
