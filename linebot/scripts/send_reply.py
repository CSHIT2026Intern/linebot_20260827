import os, json, requests
# Read token from .env
env_path = os.path.join(os.path.dirname(__file__), '..', '.env')
access_token = None
with open(env_path, 'r', encoding='utf-8') as f:
    for line in f:
        if line.strip().startswith('LINE_CHANNEL_ACCESS_TOKEN='):
            access_token = line.strip().split('=',1)[1]
            break
if not access_token:
    print('ERROR: LINE_CHANNEL_ACCESS_TOKEN not found in .env')
    raise SystemExit(1)

# Read reply token and message
# We recorded the payload earlier in logs; extract the last replyToken
logp = os.path.join(os.path.dirname(__file__), '..', 'logs', 'webhook_payloads.log')
if not os.path.exists(logp):
    print('ERROR: webhook payload log not found', logp)
    raise SystemExit(1)

with open(logp, 'r', encoding='utf-8') as f:
    data = f.read().strip().split('---\n')
    last = data[-1].strip()
    # last contains timestamp and JSON; find the first '{' and parse
    jstart = last.find('{')
    if jstart>=0:
        js = last[jstart:]
    else:
        print('ERROR: could not find JSON in log')
        raise SystemExit(1)

payload = json.loads(js)
# assume events[0]
reply_token = payload['events'][0].get('replyToken')
if not reply_token:
    print('ERROR: replyToken not found')
    raise SystemExit(1)

# message text from previous generated reply file
reply_text_path = os.path.join(os.path.dirname(__file__), 'last_reply.txt')
with open(reply_text_path, 'r', encoding='utf-8') as f:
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
print('status', resp.status_code)
print('text', resp.text)
