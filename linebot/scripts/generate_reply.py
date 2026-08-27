from ai_parser import handle_query
r = handle_query('醫檢師薪水行情')
with open('last_reply.txt','w',encoding='utf-8') as f:
    f.write(r)
print('WROTE')
