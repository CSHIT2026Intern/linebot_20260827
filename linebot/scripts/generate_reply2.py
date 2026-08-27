import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from ai_parser import handle_query
r = handle_query('醫檢師薪水行情')
out = os.path.join(os.path.dirname(__file__), 'last_reply.txt')
with open(out,'w',encoding='utf-8') as f:
    f.write(r)
print('WROTE', out)
