"""Local entry point; this module never installs dependencies or opens remote services."""
import argparse
import os
import sys
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE/'backend'),str(BASE.parent)]

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8627)
    parser.add_argument('--mode',choices=('demo','spark'),default='demo')
    parser.add_argument('--home')
    parser.add_argument('--instance',default='foreground')
    args=parser.parse_args()
    if not (BASE/'frontend/dist/index.html').is_file():
        raise SystemExit('请先在 knowledge_platform/frontend 中执行 npm ci && npm run build。')
    os.environ['ZHOSS_MODE']=args.mode
    os.environ['ZHOSS_HOME']=args.home or str(BASE/'.local'/args.mode)
    os.environ['ZHOSS_INSTANCE']=args.instance
    import uvicorn
    uvicorn.run('kgsp.app:create_app',factory=True,host='127.0.0.1',port=args.port,log_level='info',access_log=False)
