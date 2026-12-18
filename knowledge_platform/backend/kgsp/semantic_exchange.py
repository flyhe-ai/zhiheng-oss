"""Run the pinned interchange converter using the candidate Python environment."""
import json
import os
import hashlib
import subprocess
from .store import APP_ROOT
from .kb.service import Problem, encoded
from .semantic_registry import digest


def export_release(payload,home):
    import sys
    interpreter=sys.executable
    script=APP_ROOT/'integrations/ossie/exchange.py'
    try:
        result=subprocess.run([str(interpreter),str(script)],input=encoded(payload),capture_output=True,encoding="utf-8",env=os.environ | {"PYTHONUTF8":"1"},timeout=40)
        if result.returncode:raise ValueError()
        documents=json.loads(result.stdout)
        report=documents['loss_report']
        if not report['native_roundtrip'] or not report['governance_roundtrip'] or report['critical_losses'] or report['content_hash']!=digest(payload):raise ValueError()
        folder=home/'semantic-exchange'/digest(payload);folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        for name in ['semantic_model.yaml','ontology.yaml','mapping.yaml']:
            path=folder/name;path.write_text(documents[name]);path.chmod(0o600)
        report['files']={name:hashlib.sha256((folder/name).read_bytes()).hexdigest()
                         for name in ['semantic_model.yaml','ontology.yaml','mapping.yaml']}
        (folder/'loss-report.json').write_text(encoded(report))
        return report
    except Exception:raise Problem('Ossie 官方转换或完整治理往返校验未通过，不能投影激活。',409) from None


def verify_files(report,home):
    folder=home/'semantic-exchange'/report['content_hash']
    for name in ['semantic_model.yaml','ontology.yaml','mapping.yaml']:
        try:valid=hashlib.sha256((folder/name).read_bytes()).hexdigest()==report['files'][name]
        except (OSError,KeyError):valid=False
        if not valid:raise Problem('已验证的 Ossie 交换文件已改变或缺失，禁止激活。',409)
