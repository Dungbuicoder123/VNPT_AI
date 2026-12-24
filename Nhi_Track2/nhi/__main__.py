import argparse,json
from pathlib import Path
from . import system_prompt
from .check import validate

a=argparse.ArgumentParser()
a.add_argument('action',choices=['prompt','validate'])
a.add_argument('instruction',type=Path)
a.add_argument('--output',default='/app/output')
a.add_argument('--source',default='/app/files')
a.add_argument('--family')
args=a.parse_args()
try:
    text=args.instruction.read_text(encoding='utf8')
    if args.action=='prompt':
        print(system_prompt(text,args.family))
    else:
        print(json.dumps(validate(text,args.output,args.source,args.family),ensure_ascii=False))
except Exception as exc:
    a.exit(1,f'{type(exc).__name__}: {exc}\n')
