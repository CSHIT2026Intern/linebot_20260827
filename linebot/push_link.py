import os
import sys
import requests

user_id = os.environ.get('TARGET_USER_ID') or '626796645610946819'
ngrok_url = 'https://citadel-neurosis-hatless.ngrok-free.dev/reports/report_now.pdf'

print('Checking URL reachability:', ngrok_url)
try:
    r = requests.head(ngrok_url, timeout=10)
    print('HEAD status:', r.status_code)
except Exception as e:
    print('HEAD request failed:', e)

# Push via LINE SDK
try:
    from linebot.v3.messaging import Configuration, ApiClient, MessagingApi, PushMessageRequest, TextMessage
except Exception as e:
    print('LINE SDK import failed:', e)
    sys.exit(2)

token = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN') or os.environ.get('CHANNEL_ACCESS_TOKEN')
if not token:
    print('No LINE token found in environment (LINE_CHANNEL_ACCESS_TOKEN). Cannot push.')
    sys.exit(3)

configuration = Configuration(access_token=token)
message_text = f'你的報表已完成：{ngrok_url}'
print('Pushing message to user_id=', user_id)
try:
    with ApiClient(configuration) as api_client:
        api = MessagingApi(api_client)
        resp = api.push_message(PushMessageRequest(to=user_id, messages=[TextMessage(text=message_text)]))
        print('Push response:', resp)
    print('Push succeeded')
except Exception as e:
    print('Push failed:', e)
    sys.exit(4)
