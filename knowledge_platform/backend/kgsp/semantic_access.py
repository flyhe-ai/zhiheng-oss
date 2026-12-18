"""Revocable, hashed integration credentials with preview and separately approved read-only execution."""
import re
import secrets
import time
import json
from datetime import date
from .kb.auth import digest,principal
from .kb.service import Problem,audit,uid


class SemanticAccess:
    def __init__(self,store):
        self.store=store
        with store.connect() as db:db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_tokens(
            id TEXT PRIMARY KEY,user_id TEXT NOT NULL,name TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,
            expires REAL NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL)''')
        with store.connect() as db:
            names={r['name'] for r in db.execute('PRAGMA table_info(kp_semantic_tokens)')}
            if 'scopes' not in names:db.execute("ALTER TABLE kp_semantic_tokens ADD COLUMN scopes TEXT NOT NULL DEFAULT '[\"semantic:read\"]'")
            if 'policy' not in names:db.execute('ALTER TABLE kp_semantic_tokens ADD COLUMN policy TEXT')

    @staticmethod
    def allowed(method,path,actor=None):
        if path=='/mcp':return True
        root='/api/semantic/v1'
        if actor and set(actor.get('scopes',[])) & {'metrics:preview','metrics:query'}:
            if method=='GET' and (path==root+'/metrics' or re.fullmatch(root+r'/metrics/runs/mq_[a-f0-9]{32}',path)):return True
            if method=='POST' and path in {root+'/metrics/preview',root+'/metrics/runs'}:return True
        return (method=='POST' and path in {root+'/retrieve',root+'/ask'} or
                method=='GET' and (path in {root+'/status',root+'/releases',root+'/graph'} or
                re.fullmatch(root+r'/releases/sem_[a-f0-9]{32}',path) is not None))

    def authenticate(self,token):
        if not token or not token.startswith('zhro_'):return None
        row=self.store.one('SELECT * FROM kp_semantic_tokens WHERE token_hash=? AND revoked=0 AND expires>?',(digest(token),time.time()))
        if not row:return None
        user=self.store.one('SELECT * FROM users WHERE id=?',(row['user_id'],))
        if not user:return None
        actor=principal(user)
        if 'team' not in actor['groups']:return None
        return actor|{'credential_kind':'integration','scopes':json.loads(row['scopes']),
            'policy':json.loads(row['policy']) if row['policy'] else None,'token_id':row['id']}

    def actor_for_token(self,token_id):
        row=self.store.one('SELECT * FROM kp_semantic_tokens WHERE id=? AND revoked=0 AND expires>?',(token_id,time.time()))
        if not row:raise Problem('集成凭据已撤销或到期。',401)
        user=self.store.one('SELECT * FROM users WHERE id=?',(row['user_id'],))
        if not user:raise Problem('集成身份已失效。',401)
        actor=principal(user)
        if 'team' not in actor['groups']:raise Problem('集成身份未获业务域授权。',403)
        return actor|{'credential_kind':'integration','scopes':json.loads(row['scopes']),
            'policy':json.loads(row['policy']) if row['policy'] else None,'token_id':row['id']}

    def authorize(self,actor):
        if actor['role']!='admin' or actor.get('credential_kind') in {'integration','api_key'}:
            raise Problem('仅管理员会话可管理集成访问。',403)

    def issue(self,actor,name,days,policy=None):
        self.authorize(actor)
        scopes=['semantic:read']+(['metrics:preview'] if policy else [])
        token='zhro_'+secrets.token_urlsafe(40);key='tok_'+uid();now=time.time();expires=now+days*86400
        with self.store.transaction() as db:
            db.execute('INSERT INTO kp_semantic_tokens(id,user_id,name,token_hash,expires,created,scopes,policy) VALUES (?,?,?,?,?,?,?,?)',
                (key,actor['id'],name,digest(token),expires,now,json.dumps(scopes),json.dumps(policy) if policy else None))
            audit(db,actor['username'],'semantic.token_created',key,{'scopes':scopes,'expires':expires,'policy':policy})
        return {'id':key,'name':name,'token':token,'expires':expires,'scopes':scopes,'policy':policy,
                'notice':'明文仅返回这一次；令牌本身仅预览，指标执行还需登录审核人签发的一次性批准，不能修改语义或生产数据。'}

    def check_preview(self,actor,plan):
        if actor.get('credential_kind')!='integration':return
        row=self.store.one('SELECT * FROM kp_semantic_tokens WHERE id=? AND revoked=0 AND expires>?',(actor.get('token_id'),time.time()))
        if not row:raise Problem('指标查询凭据已撤销或到期。',401)
        policy=json.loads(row['policy']) if row['policy'] else None
        if not set(json.loads(row['scopes'])) & {'metrics:preview','metrics:query'} or not policy:raise Problem('令牌没有指标预览授权。',403)
        request=plan['request']
        if (plan['binding']['release_id']!=policy['release_id'] or plan['binding']['generation']!=policy['generation']
            or not set(request['metric_ids'])<=set(policy['metric_ids'])
            or not set(request['dimension_ids'])<=set(policy['dimension_ids'])
            or not policy['start']<=request['start']<=request['end']<=policy['end']
            or request['partition']!=policy['partition']):raise Problem('查询超出令牌授权版本、指标、维度、日期或快照。',403)
        return policy

    def list(self,actor):
        self.authorize(actor)
        rows=self.store.rows('SELECT id,name,expires,revoked,created,scopes,policy FROM kp_semantic_tokens WHERE user_id=? ORDER BY created DESC',(actor['id'],))
        return {'items':[r|{'scopes':json.loads(r['scopes']),'policy':json.loads(r['policy']) if r['policy'] else None} for r in rows]}

    def revoke(self,key,actor):
        self.authorize(actor)
        with self.store.transaction() as db:
            changed=db.execute('UPDATE kp_semantic_tokens SET revoked=1 WHERE id=? AND user_id=?',(key,actor['id']))
            if not changed.rowcount:raise Problem('访问令牌不存在。',404)
            audit(db,actor['username'],'semantic.token_revoked',key)
        return {'id':key,'revoked':True}
