from __future__ import annotations
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from .store import ROOT, decode_version
from .kb.auth import can_read, principal
from .kb.connectors import current_hash
from .kb.service import Knowledge, Problem, audit, checksum, encoded, uid
from .executor import check_definition

EDITABLE = {'label','definition','owner','op','direction','left','right','unit'}

class Platform:
    def __init__(self, store):
        self.store=store
        self.knowledge=Knowledge(store)

    def scope(self, actor, edit=False):
        if 'team' not in actor['groups']:
            raise Problem('当前账号未获试点业务域授权。',403)
        if edit and actor['role'] not in {'admin','reviewer','agent'}:
            raise Problem('当前身份只允许查询。',403)

    def guard(self, refs, actor):
        self.scope(actor)
        for ref in refs:
            source=self.knowledge.source(ref['source_id'],actor)
            if not source['enabled']: raise Problem('依赖资料已停用，查询与发布已阻断。',409)
            obj=self.store.one('SELECT * FROM objects WHERE id=?',(ref['object_id'],))
            if not obj or obj['deleted'] or obj['active_revision']!=ref['revision_id']:
                raise Problem('依赖证据版本已失效，请重新确认映射和口径。',409)
            if current_hash(source,obj['source_key'])!=ref['sha256']:
                raise Problem('业务依据已变化，请先扫描并重新核验。',409)
        from semantic_platform.engine import verify_sources
        verify_sources()

    def metric(self, metric_id, actor, check=True):
        self.scope(actor)
        row=self.store.one('SELECT v.*,m.state FROM kp_metrics m JOIN kp_versions v ON v.id=m.current_version WHERE m.id=?',(metric_id,))
        if not row:raise Problem('指标不存在。',404)
        value=decode_version(row)
        if check:self.guard(value['evidence_refs'],actor)
        return value

    def metrics(self,actor):
        self.scope(actor)
        result=[]
        for row in self.store.rows('SELECT id FROM kp_metrics ORDER BY rowid'):
            try:
                m=self.metric(row['id'],actor)
                result.append(m|{'availability':'ready' if m['state']=='active' else 'withdrawn'})
            except Problem as e:
                if e.status in {403,404}:continue
                m=self.metric(row['id'],actor,False)
                result.append(m|{'availability':'blocked','blocker':str(e)})
        return result

    def definitions(self,actor):
        values=[self.metric(r['id'],actor) for r in self.store.rows('SELECT id FROM kp_metrics ORDER BY rowid')]
        return [m['definition'] for m in values],{m['metric_id']:m['id'] for m in values},values[0]['evidence_refs']

    def change(self, change_id, actor):
        self.scope(actor,True)
        row=self.store.one('SELECT * FROM kp_changes WHERE id=?',(change_id,))
        if not row:raise Problem('修订单不存在。',404)
        self.metric(row['metric_id'],actor)
        base=self.store.one('SELECT definition FROM kp_versions WHERE id=?',(row['base_version'],))
        return row|{'payload':json.loads(row['payload']),'base_definition':json.loads(base['definition']),
            'validation':json.loads(row['validation']) if row['validation'] else None}

    def active_dependencies(self, selected, definitions, actor):
        by_id={d['id']:d for d in definitions}
        visited=set()
        def visit(key,path):
            if key in path:raise Problem('指标依赖出现循环。',409)
            if key in visited:return
            if key not in by_id:raise Problem('未登记的指标。')
            if self.metric(key,actor)['state']!='active':raise Problem('指标或其依赖已撤回，查询及旧结果已阻断。',409)
            value=by_id[key]
            if value['op']=='difference':
                for dep in [value['left'],value['right']]:visit(dep,path|{key})
            visited.add(key)
        for key in selected:visit(key,set())

    def create_change(self, metric_id, changes, reason, actor):
        self.scope(actor,True)
        if not reason.strip():raise Problem('请说明修订原因。')
        original=self.metric(metric_id,actor)
        if set(changes)-EDITABLE:raise Problem('包含不可编辑字段。')
        definition=check_definition(original['definition']|changes)
        raw=encoded(definition); key=uid(); now=time.time()
        with self.store.transaction() as db:
            db.execute('INSERT INTO kp_changes(id,metric_id,base_version,payload,content_hash,reason,actor,created,updated) VALUES (?,?,?,?,?,?,?,?,?)',
                       (key,metric_id,original['id'],raw,checksum(raw),reason,actor['username'],now,now))
            audit(db,actor['username'],'metric.draft_created',key,{'metric_id':metric_id})
        return self.change(key,actor)

    def update_change(self,key,changes,expected_hash,actor):
        row=self.change(key,actor)
        if row['state'] in {'published','rejected'}:raise Problem('已结束的修订不可修改。',409)
        if set(changes)-EDITABLE:raise Problem('包含不可编辑字段。')
        raw=encoded(check_definition(row['payload']|changes))
        with self.store.transaction() as db:
            count=db.execute("UPDATE kp_changes SET payload=?,content_hash=?,state='draft',validation=NULL,validation_hash=NULL,approved_hash=NULL,approved_by=NULL,updated=? WHERE id=? AND content_hash=? AND state NOT IN ('published','rejected')",
                (raw,checksum(raw),time.time(),key,expected_hash)).rowcount
            if not count:raise Problem('修订已被更新，请刷新后重试。',409)
            audit(db,actor['username'],'metric.draft_updated',key)
        return self.change(key,actor)

    def enqueue(self, kind, request, actor, change_id=None):
        self.scope(actor,kind=='validation')
        definitions,versions,refs=self.definitions(actor)
        content_hash=None
        if change_id:
            row=self.change(change_id,actor)
            if row['state'] in {'published','rejected','approved','validating'}:raise Problem('当前状态不能启动对账。',409)
            if row['base_version']!=versions[row['metric_id']]:raise Problem('基线版本已变化，请创建新修订。',409)
            definitions=[row['payload'] if d['id']==row['metric_id'] else d for d in definitions]
            content_hash=row['content_hash']
        if kind=='query':
            selected=request.get('metrics') or []
            if not selected:raise Problem('请选择指标。')
            self.active_dependencies(selected,definitions,actor)
        payload={'kind':kind,'definitions':definitions,'versions':versions,'query':request}
        run_id=uid()
        with self.store.transaction() as db:
            if db.execute("SELECT COUNT(*) FROM kp_runs WHERE state IN ('queued','running')").fetchone()[0]>=10:
                raise Problem('运行队列已满，请稍后再试。',429)
            if change_id:
                n=db.execute("UPDATE kp_changes SET state='validating',validation=NULL,validation_hash=NULL,approved_hash=NULL,approved_by=NULL WHERE id=? AND content_hash=? AND state IN ('draft','validated','validation_failed')",
                    (change_id,content_hash)).rowcount
                if not n:raise Problem('修订状态已变化。',409)
            db.execute('INSERT INTO kp_runs(id,actor_id,kind,request,evidence_refs,change_id,content_hash,created) VALUES (?,?,?,?,?,?,?,?)',
                (run_id,actor['id'],kind,encoded(payload),encoded(refs),change_id,content_hash,time.time()))
        return {'id':run_id,'state':'queued'}

    def run(self,run_id,actor):
        self.scope(actor)
        row=self.store.one('SELECT * FROM kp_runs WHERE id=?',(run_id,))
        if not row:raise Problem('运行不存在。',404)
        if row['actor_id']!=actor['id'] and actor['role'] not in {'admin','reviewer'}:raise Problem('无权读取运行。',404)
        self.guard(json.loads(row['evidence_refs']),actor)
        req=json.loads(row['request'])
        self.active_dependencies(req['query'].get('metrics',[]),req['definitions'],actor)
        return {k:row[k] for k in ['id','kind','state','error','created','finished','attempts','change_id']} | {
            'result':json.loads(row['result']) if row['result'] else None,
            'versions':req['versions'],'query':req['query'],'evidence_refs':json.loads(row['evidence_refs'])}

    def cancel(self,key,actor):
        self.run(key,actor)
        with self.store.transaction() as db:
            row=db.execute('SELECT * FROM kp_runs WHERE id=?',(key,)).fetchone()
            db.execute("UPDATE kp_runs SET state='cancelled',finished=? WHERE id=? AND state IN ('queued','running')",(time.time(),key))
            if row['change_id']:
                db.execute("UPDATE kp_changes SET state='draft' WHERE id=? AND content_hash=? AND state='validating'",(row['change_id'],row['content_hash']))
        return {'ok':True}

    def decide(self,key,expected_hash,approve,actor):
        if actor['role'] not in {'admin','reviewer'}:raise Problem('只有审核人可以批准。',403)
        row=self.change(key,actor)
        with self.store.transaction() as db:
            current=db.execute('SELECT * FROM kp_changes WHERE id=?',(key,)).fetchone()
            metric=db.execute('SELECT current_version FROM kp_metrics WHERE id=?',(row['metric_id'],)).fetchone()
            if current['content_hash']!=expected_hash or metric['current_version']!=row['base_version']:
                raise Problem('内容或基线已变化，批准失效。',409)
            if approve and (current['state']!='validated' or current['validation_hash']!=expected_hash):
                raise Problem('必须先完成当前版本的独立对账。',409)
            if current['state'] in {'published','rejected','validating'}:raise Problem('当前状态不可审核。',409)
            db.execute('UPDATE kp_changes SET state=?,approved_hash=?,approved_by=?,updated=? WHERE id=?',
                       ('approved' if approve else 'rejected',expected_hash if approve else None,actor['username'],time.time(),key))
            audit(db,actor['username'],'metric.approved' if approve else 'metric.rejected',key)
        return self.change(key,actor)

    def publish(self,key,expected_hash,actor):
        if actor['role'] not in {'admin','reviewer'}:raise Problem('当前身份不能发布。',403)
        row=self.change(key,actor)
        current=self.metric(row['metric_id'],actor)
        _,versions,refs=self.definitions(actor)
        self.guard(refs,actor)
        with self.store.transaction() as db:
            live=db.execute('SELECT * FROM kp_changes WHERE id=?',(key,)).fetchone()
            all_versions={r['id']:r['current_version'] for r in db.execute('SELECT * FROM kp_metrics')}
            validation=json.loads(live['validation'] or '{}')
            if live['state']!='approved' or live['content_hash']!=expected_hash or live['approved_hash']!=expected_hash or live['validation_hash']!=expected_hash:
                raise Problem('修订或批准已失效。',409)
            if all_versions!=validation.get('versions') or all_versions[row['metric_id']]!=row['base_version']:
                raise Problem('基线或依赖版本已变化，需要重新对账和审核。',409)
            # Recheck permission and reference version inside the same SQLite write transaction.
            for ref in refs:
                src=db.execute('SELECT * FROM sources WHERE id=?',(ref['source_id'],)).fetchone()
                obj=db.execute('SELECT * FROM objects WHERE id=?',(ref['object_id'],)).fetchone()
                if not src['enabled'] or not can_read(actor,src) or obj['deleted'] or obj['active_revision']!=ref['revision_id']:
                    raise Problem('发布时证据或权限已变化。',409)
            version=uid(); number=current['number']+1
            db.execute('INSERT INTO kp_versions VALUES (?,?,?,?,?,?,?,?)',
                (version,row['metric_id'],number,live['payload'],expected_hash,encoded(refs),time.time(),actor['username']))
            db.execute("UPDATE kp_metrics SET current_version=?,state='active' WHERE id=?",(version,row['metric_id']))
            db.execute("UPDATE kp_changes SET state='published',updated=? WHERE id=?",(time.time(),key))
            audit(db,actor['username'],'metric.published',row['metric_id'],{'version':version,'number':number,'scope':'historical_replay'})
        return self.metric(row['metric_id'],actor)

class RunWorker:
    def __init__(self,platform):
        self.platform=platform;self.store=platform.store
        self.stop=threading.Event();self.thread=threading.Thread(target=self.loop,daemon=True)

    def step(self):
        with self.store.transaction() as db:
            exhausted=db.execute("SELECT change_id,content_hash FROM kp_runs WHERE state='running' AND lease_until<? AND attempts>=3",(time.time(),)).fetchall()
            for item in exhausted:
                if item['change_id']:
                    db.execute("UPDATE kp_changes SET state='validation_failed' WHERE id=? AND content_hash=? AND state='validating'",(item['change_id'],item['content_hash']))
            db.execute("UPDATE kp_runs SET state='failed',error='重试次数耗尽',finished=? WHERE state='running' AND lease_until<? AND attempts>=3",(time.time(),time.time()))
            row=db.execute("SELECT * FROM kp_runs WHERE (state='queued' OR (state='running' AND lease_until<?)) AND attempts<3 ORDER BY created LIMIT 1",(time.time(),)).fetchone()
            if not row:return False
            row=dict(row);token=uid()
            db.execute("UPDATE kp_runs SET state='running',lease_token=?,lease_until=?,attempts=attempts+1 WHERE id=?",(token,time.time()+90,row['id']))
        child=None
        try:
            actor=principal(self.store.one('SELECT * FROM users WHERE id=?',(row['actor_id'],)))
            self.platform.guard(json.loads(row['evidence_refs']),actor)
            request=json.loads(row['request'])
            self.platform.active_dependencies(request['query'].get('metrics',[]),request['definitions'],actor)
            env=os.environ.copy();env['PYTHONPATH']=str(ROOT/'knowledge_platform/backend')+os.pathsep+str(ROOT)
            child=subprocess.Popen([sys.executable,'-m','kgsp.executor'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,cwd=ROOT,env=env)
            child.stdin.write(json.dumps(request));child.stdin.close();child.stdin=None
            deadline=time.monotonic()+60
            while True:
                live=self.store.one('SELECT state,lease_token FROM kp_runs WHERE id=?',(row['id'],))
                if self.stop.is_set() or live['state']!='running' or live['lease_token']!=token:
                    child.kill();child.communicate()
                    with self.store.transaction() as db:
                        db.execute("UPDATE kp_runs SET state='queued',lease_until=0 WHERE id=? AND state='running' AND lease_token=?",(row['id'],token))
                    return True
                if time.monotonic()>deadline:raise TimeoutError('查询超过 60 秒，执行进程已终止。')
                try:
                    stdout,stderr=child.communicate(timeout=.3);break
                except subprocess.TimeoutExpired:
                    with self.store.transaction() as db:
                        db.execute('UPDATE kp_runs SET lease_until=? WHERE id=? AND lease_token=?',(time.time()+90,row['id'],token))
            result=json.loads(stdout)
            if not result.get('ok'):raise ValueError(result.get('error','执行失败'))
            actor=principal(self.store.one('SELECT * FROM users WHERE id=?',(row['actor_id'],)))
            self.platform.guard(json.loads(row['evidence_refs']),actor)
            self.platform.active_dependencies(request['query'].get('metrics',[]),request['definitions'],actor)
            result=result['result']|{'versions':request['versions'],'executed_at':time.time()}
            with self.store.transaction() as db:
                n=db.execute("UPDATE kp_runs SET state='succeeded',result=?,finished=?,lease_until=0 WHERE id=? AND state='running' AND lease_token=?",
                    (json.dumps(result,ensure_ascii=False),time.time(),row['id'],token)).rowcount
                if n and row['change_id']:
                    db.execute("UPDATE kp_changes SET state=?,validation=?,validation_hash=?,updated=? WHERE id=? AND content_hash=? AND state='validating'",
                        ('validated' if result['passed'] else 'validation_failed',json.dumps(result,ensure_ascii=False),row['content_hash'] if result['passed'] else None,time.time(),row['change_id'],row['content_hash']))
        except Exception as exc:
            if child and child.poll() is None:child.kill();child.communicate()
            with self.store.transaction() as db:
                db.execute("UPDATE kp_runs SET state='failed',error=?,finished=?,lease_until=0 WHERE id=? AND state='running' AND lease_token=?",(str(exc)[:600],time.time(),row['id'],token))
                if row['change_id']:
                    db.execute("UPDATE kp_changes SET state='validation_failed' WHERE id=? AND content_hash=? AND state='validating'",(row['change_id'],row['content_hash']))
        return True

    def loop(self):
        while not self.stop.is_set():
            try:
                if self.step():continue
            except Exception:
                pass
            self.stop.wait(.4)
