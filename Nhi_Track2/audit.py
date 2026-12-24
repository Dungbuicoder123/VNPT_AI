"""Run locally on the team's Word compilation. Do not ship inside the harness."""
import re,sys,zipfile
from xml.etree import ElementTree as ET
from collections import Counter
from nhi import RULES,detect,system_prompt
from nhi.check import answer,SC,EXTRA

def sample(t):
    if isinstance(t,dict):
        return {k:sample(v) for k,v in t.items() if k!='*'}
    if isinstance(t,list):
        return []
    if isinstance(t,tuple):
        return t[0]
    return {'i':0,'n':0,'date':'2025-01-01','?':None}.get(t,'X')

def run(path):
    with zipfile.ZipFile(path) as z:
        doc=ET.fromstring(z.read('word/document.xml'))
    s='\n'.join(''.join(t.text or '' for t in p.findall('.//{*}t')) for p in doc.findall('.//{*}p'))
    pieces=re.split(r'(?m)^\d+\. (d\d\.[\w-]+)\.s\d+\s*$',s)[1:]
    count=Counter()
    for name,text in zip(pieces[::2],pieces[1::2],strict=True):
        assert detect(text)==name and system_prompt(text), name
        files=sorted(set(re.findall('/app/output/([a-z_.0-9]+)',text)))
        assert RULES[name]['files']==files,name
        count[name]+=1
        if 'answer.json' not in files:
            continue
        k=name.split('.')[1]
        if k=='tra-cuu-doanh-so':
            x=dict(q1='TEST',q2=0,q3=[],q4=0)
        elif k in ('huy-doi-don','ap-dung-ma-giam-gia'):
            x={i:sample(SC[k]['*']) for i in re.findall(r'YC-\d+',text)}
        else:
            x=sample(SC[k])
            x.update({f:sample(t) for f,t in EXTRA.items() if '"'+f+'"' in text})
        answer(k,x,text)
        try:
            answer(k,dict(x,unexpected=True),text)
        except ValueError:
            pass
        else:
            raise AssertionError(name)
    assert len(count)==len(RULES) and sum(count.values())==106
    for d in sorted({n[:2] for n in count}):
        keys=[n for n in count if n.startswith(d)]
        print(d,len(keys),sum(count[n] for n in keys),sum(count[n] for n in keys if 'answer.json' in RULES[n]['files']))
    print('OK')
if __name__=='__main__':
    run(sys.argv[1])
