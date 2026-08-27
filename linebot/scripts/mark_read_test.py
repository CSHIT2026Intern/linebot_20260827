import os, json
from linebot.v3.messaging import Configuration, ApiClient, MessagingApi

# load token from environment or .env
token = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN')
if not token:
    envp = os.path.join(os.path.dirname(__file__), '..', '.env')
    if os.path.exists(envp):
        with open(envp, 'r', encoding='utf-8') as f:
            for line in f:
                if line.strip().startswith('LINE_CHANNEL_ACCESS_TOKEN='):
                    token = line.strip().split('=',1)[1]
                    break
if not token:
    raise SystemExit('No channel token')

# read last webhook payload
logp = os.path.join(os.path.dirname(__file__), '..', 'logs', 'webhook_payloads.log')
with open(logp, 'r', encoding='utf-8') as f:
    parts = f.read().strip().split('---\n')
    items = [p for p in parts if p.strip()]
    last = items[-1]
    jstart = last.find('{')
    payload = json.loads(last[jstart:])

# extract markAsReadToken(s)
tokens = []
for ev in payload.get('events',[]):
    m = ev.get('message') or {}
    t = m.get('markAsReadToken')
    if t:
        tokens.append(t)

print('found tokens:', len(tokens))
if not tokens:
    raise SystemExit('no tokens')

conf = Configuration(access_token=token)
with ApiClient(conf) as client:
    api = MessagingApi(client)
    for t in tokens:
        try:
            resp = api.mark_messages_as_read_by_token({'markAsReadToken': t})
            print('resp:', resp)
        except Exception as e:
            print('error calling mark_messages_as_read_by_token:', e)
