"""Local login persistence keeps a session token, never a plaintext password."""
import sqlite3
import time

from fastapi.testclient import TestClient
from kgsp.app import create_app


def test_remembered_login_survives_app_restart_without_storing_password(tmp_path):
    home=tmp_path/'workspace'
    with TestClient(create_app(home,run_workers=False),headers={'Origin':'http://testserver'}) as first:
        assert first.post('/api/setup',json={'username':'admin','password':'temporary-test-password','remember':True}).status_code==200
        assert first.get('/api/status').json()['user']['username']=='admin'
        token=first.cookies.get('zhoss_session')
        assert token
    db=sqlite3.connect(home/'knowledge.sqlite3')
    expires=db.execute('SELECT expires FROM sessions').fetchone()[0]
    assert expires-time.time()>29*24*3600
    raw=(home/'knowledge.sqlite3').read_bytes()
    assert b'temporary-test-password' not in raw
    with TestClient(create_app(home,run_workers=False),headers={'Origin':'http://testserver', 'Cookie':f'zhoss_session={token}'}) as restarted:
        assert restarted.get('/api/status').json()['user']['username']=='admin'
        assert restarted.post('/api/logout').status_code==200
        assert restarted.get('/api/status').json()['user'] is None


def test_short_login_session_can_be_requested_without_changing_password(tmp_path):
    home=tmp_path/'workspace'
    with TestClient(create_app(home,run_workers=False),headers={'Origin':'http://testserver'}) as client:
        client.post('/api/setup',json={'username':'admin','password':'temporary-test-password','remember':False})
        expires=sqlite3.connect(home/'knowledge.sqlite3').execute('SELECT expires FROM sessions').fetchone()[0]
        assert expires-time.time()<9*3600


def test_authenticated_session_can_be_remembered_without_password_and_rotates_old_cookie(tmp_path):
    home=tmp_path/'workspace'
    with TestClient(create_app(home,run_workers=False),headers={'Origin':'http://testserver'}) as client:
        assert client.post('/api/session/remember').status_code==401
        client.post('/api/setup',json={'username':'admin','password':'temporary-test-password','remember':False})
        old=client.cookies.get('zhoss_session')
        assert client.post('/api/session/remember',headers={'Origin':'https://other.example'}).status_code==403
        response=client.post('/api/session/remember')
        assert response.status_code==200,response.text
        assert response.json()['remember_days']==30
        token=client.cookies.get('zhoss_session')
        assert token and token!=old
        cookie=response.headers['set-cookie'].lower()
        assert 'httponly' in cookie and 'samesite=strict' in cookie and 'max-age=2592000' in cookie
        with sqlite3.connect(home/'knowledge.sqlite3') as db:
            rows=db.execute('SELECT token_hash,expires FROM sessions').fetchall()
        assert len(rows)==1 and rows[0][0]!=token and rows[0][1]-time.time()>29*24*3600
        with TestClient(create_app(home,run_workers=False),headers={'Origin':'http://testserver'}) as restarted:
            assert restarted.get('/api/status',headers={'Cookie':f'zhoss_session={old}'}).json()['user'] is None
            assert restarted.get('/api/status',headers={'Cookie':f'zhoss_session={token}'}).json()['user']['username']=='admin'
        with sqlite3.connect(home/'knowledge.sqlite3') as db:
            db.execute('UPDATE sessions SET expires=?',(time.time()-1,))
        assert client.post('/api/session/remember').status_code==401
