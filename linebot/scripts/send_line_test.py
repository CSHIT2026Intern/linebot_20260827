import os, hmac, hashlib, base64, json, requests
# Read .env for channel secret
env_path = os.path.join(os.path.dirname(__file__), '..', '.env')
secret = None
with open(env_path, 'r', encoding='utf-8') as f:
    for line in f:
        if line.strip().startswith('LINE_CHANNEL_SECRET='):
            secret = line.strip().split('=',1)[1]
            break
if not secret:
    raise SystemExit('LINE_CHANNEL_SECRET not found in .env')

url = 'https://citadel-neurosis-hatless.ngrok-free.dev/callback'
body = {
    "events": [
        {
            "type": "message",
            "replyToken": "00000000000000000000000000000000",
            "source": {"userId": "U1234567890", "type": "user"},
            "timestamp": 1670000000000,
            "message": {"type": "text", "id": "1", "text": "測試：醫檢師薪水行情"}
        }
    ],
    "destination": "U1234567890"
}
body_raw = json.dumps(body, ensure_ascii=False).encode('utf-8')

sig = base64.b64encode(hmac.new(secret.encode('utf-8'), body_raw, hashlib.sha256).digest()).decode('utf-8')
headers = {'X-Line-Signature': sig, 'Content-Type': 'application/json'}
print('POST', url)
print('Signature:', sig)
resp = requests.post(url, headers=headers, data=body_raw, timeout=10)
print('Status:', resp.status_code)
print('Response:', resp.text)
