"""Consistent local backups, isolated restore and persistent operational findings."""
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path,PurePosixPath
from contextlib import closing
from fastapi import Request
from .kb.service import Problem,encoded,uid


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def backup(home,destination):
    home,destination=Path(home).resolve(),Path(destination).absolute()
    if destination.exists() or destination.is_relative_to(home):raise ValueError('备份目标必须是不存在且位于数据目录之外的路径。')
    destination.mkdir(mode=0o700,parents=False)
    try:
        with closing(sqlite3.connect(home/'knowledge.sqlite3')) as src,closing(sqlite3.connect(destination/'knowledge.sqlite3')) as dst:src.backup(dst)
        # All referenced blobs/snapshots are immutable. Database first, files second;
        # new unreferenced files during copy are harmless, missing references fail.
        for name in ['objects','uploads','ingestion','semantic-exchange']:
            folder=home/name
            if not folder.exists():continue
            for path in folder.rglob('*'):
                if path.is_symlink():raise ValueError('备份拒绝符号链接。')
                if path.is_file():
                    target=destination/path.relative_to(home);target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                    shutil.copyfile(path,target);target.chmod(0o600)
        with closing(sqlite3.connect(destination/'knowledge.sqlite3')) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('备份数据库完整性失败。')
            for (blob,) in db.execute('SELECT DISTINCT content_hash FROM revisions'):
                if not (destination/'objects'/blob).is_file() or sha(destination/'objects'/blob)!=blob:raise ValueError('备份缺少知识原件。')
        files={p.relative_to(destination).as_posix():sha(p) for p in destination.rglob('*') if p.is_file()}
        manifest={'contract':'zhiheng-backup-v1','created':time.time(),'original_home':str(home),'files':files,
            'credentials':'钥匙串不导出；恢复后需重新绑定凭据','external_sources':'外部Git/SQL/文件需另行保全并核对原摘要'}
        (destination/'manifest.json').write_text(encoded(manifest));(destination/'manifest.json').chmod(0o600)
        return {'state':'succeeded','destination':str(destination),'files':len(files),'integrity':'ok'}
    except Exception:
        shutil.rmtree(destination);raise


def restore(backup_path,destination):
    backup_path,destination=Path(backup_path).resolve(),Path(destination).absolute()
    if destination.exists():raise ValueError('恢复目标必须是不存在的隔离目录，禁止覆盖运行中的数据。')
    manifest=json.loads((backup_path/'manifest.json').read_text())
    if manifest.get('contract')!='zhiheng-backup-v1' or not isinstance(manifest.get('files'),dict):raise ValueError('备份契约无效。')
    for raw,expected in manifest['files'].items():
        relative=PurePosixPath(raw);path=backup_path/raw
        if relative.is_absolute() or '..' in relative.parts or path.is_symlink() or not path.resolve().is_relative_to(backup_path) or not path.is_file() or sha(path)!=expected:
            raise ValueError('备份文件摘要或路径校验失败，未创建恢复目录。')
    if 'knowledge.sqlite3' not in manifest['files']:raise ValueError('备份缺少数据库。')
    destination.mkdir(mode=0o700)
    try:
        for raw in manifest['files']:
            target=destination/raw;target.parent.mkdir(parents=True,exist_ok=True,mode=0o700);shutil.copyfile(backup_path/raw,target);target.chmod(0o600)
        with closing(sqlite3.connect(destination/'knowledge.sqlite3')) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('恢复数据库完整性检查失败。')
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            db.execute('DELETE FROM sessions')
            db.execute('UPDATE users SET api_hash=NULL')
            db.execute('UPDATE sources SET enabled=0')
            if 'kp_semantic_tokens' in tables:db.execute('UPDATE kp_semantic_tokens SET revoked=1')
            original=manifest['original_home']
            for table,column in [('sources','root'),('kp_ingestion_object_versions','blob_path')]:
                if table in tables:
                    rows=db.execute('SELECT rowid,'+column+' FROM '+table).fetchall()
                    for rowid,path in rows:
                        if path and Path(path).is_relative_to(original):
                            db.execute('UPDATE '+table+' SET '+column+'=? WHERE rowid=?',(str(destination/Path(path).relative_to(original)),rowid))
            if 'kp_ingestion_configs' in tables:db.execute('UPDATE kp_ingestion_configs SET schedule_enabled=0')
            if 'kp_document_ontology_sources' in tables:db.execute('DELETE FROM kp_document_ontology_sources')
            if 'kp_semantic_active' in tables:db.execute('UPDATE kp_semantic_active SET release_id=NULL,generation=generation+1,projection_id=NULL,digest=NULL')
            for table in ['kp_metric_runs','kp_ec_runs','kp_runs','kp_ingestion_runs','kp_document_ontology_runs','kp_business_instances','kp_bi_reconciliations','jobs']:
                if table in tables:db.execute("UPDATE "+table+" SET state='interrupted' WHERE state IN ('queued','running','cancel_requested')")
            db.commit()
        return {'state':'succeeded','destination':str(destination),'integrity':'ok','isolated':True,
            'notice':'会话/集成令牌已撤销；周期采集/自动解析/激活指针关闭。外部来源和凭据需核验后重新发布。'}
    except Exception:
        shutil.rmtree(destination);raise


class Operations:
    def __init__(self,registry):
        self.registry,self.store=registry,registry.store
        self.stop=threading.Event();self.thread=threading.Thread(target=self.loop,daemon=True)
        with self.store.connect() as db:db.execute('''CREATE TABLE IF NOT EXISTS kp_operational_alerts(
            fingerprint TEXT PRIMARY KEY,kind TEXT NOT NULL,target TEXT NOT NULL,state TEXT NOT NULL,
            first_seen REAL NOT NULL,last_seen REAL NOT NULL,resolved REAL)''')

    def status(self,actor=None):
        if actor:self.registry.authorize(actor,True)
        with self.store.connect() as db:integrity=db.execute('PRAGMA quick_check').fetchone()[0]
        queue={}
        for name,table in [('metric','kp_metric_runs'),('ingestion','kp_ingestion_runs'),('knowledge','jobs')]:
            rows=self.store.rows('SELECT state,count(*) AS n FROM '+table+' GROUP BY state')
            queue[name]={'queued':0,'running':0,**{r['state']:r['n'] for r in rows}}
        return {'database_integrity':integrity,'ready':integrity=='ok','queue':queue,
            'active_release':self.store.one('SELECT release_id FROM kp_semantic_active WHERE singleton=1')['release_id'],
            'alerts':self.store.rows('SELECT * FROM kp_operational_alerts ORDER BY last_seen DESC LIMIT 100'),
            'checked_at':time.time(),'model_credentials':'system_keychain_or_process_memory',
            'backup_tool':'knowledge_platform/ops/maintenance.py','network_hosts':os.environ.get('ZHOSS_ALLOWED_HOSTS','localhost,127.0.0.1')}

    def check(self,actor=None):
        value=self.status(actor);findings=[];now=time.time()
        if value['database_integrity']!='ok':findings.append(('database_integrity','local'))
        for r in self.store.rows("SELECT id,state,created FROM kp_metric_runs WHERE state IN ('queued','running','failed','outcome_unknown')"):
            if r['state'] in {'failed','outcome_unknown'} or now-r['created']>120:findings.append(('metric_'+r['state'],r['id']))
        for c in self.store.rows('SELECT c.*,s.enabled FROM kp_ingestion_configs c JOIN sources s ON s.id=c.source_id'):
            if not c['enabled'] or not c['schedule_enabled']:continue
            row=self.store.one("SELECT created FROM kp_ingestion_runs WHERE source_id=? AND state='succeeded' ORDER BY created DESC LIMIT 1",(c['source_id'],))
            if not row or now-row['created']>max(300,c['interval_seconds']*2):findings.append(('source_stale',c['source_id']))
        with self.store.transaction() as db:
            active=set()
            for kind,target in findings:
                key=kind+':'+target;active.add(key)
                db.execute("INSERT INTO kp_operational_alerts VALUES (?,?,?,'open',?,?,NULL) ON CONFLICT(fingerprint) DO UPDATE SET state='open',last_seen=excluded.last_seen,resolved=NULL",(key,kind,target,now,now))
            for row in db.execute("SELECT fingerprint FROM kp_operational_alerts WHERE state='open'").fetchall():
                if row['fingerprint'] not in active:db.execute("UPDATE kp_operational_alerts SET state='resolved',resolved=? WHERE fingerprint=?",(now,row['fingerprint']))
        return self.status(actor)

    def loop(self):
        while not self.stop.wait(30):
            try:self.check()
            except Exception:pass


def install_operations(app,registry,user):
    service=Operations(registry);app.state.operations=service
    @app.get('/api/semantic/v1/operations')
    def status(request:Request):return service.status(user(request,{'admin','reviewer'}))
    @app.post('/api/semantic/v1/operations/check')
    def check(request:Request):return service.check(user(request,{'admin','reviewer'}))
    return service
