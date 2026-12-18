import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.kb.service import Problem


def test_history_validates_origin_rotates_and_revalidates(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app, headers={'Origin':'http://testserver'}) as c:
        assert c.get('/api/chat/history').status_code == 401
        c.post('/api/setup', json={'username':'owner','password':'owner-test-password'})
        class Answers:
            def get(self, key, actor):
                if key != 'ans_1': raise Problem('missing', 404)
                return {'id':key,'question':'原问题','answer':'可信回答','facts':[],'citations':[]}
        app.state.semantic_answers = Answers()
        assert c.get('/api/chat/history').json() == {'conversation_id':None,'messages':[]}
        body={'conversation_id':'conversation1','request_id':'request001','question':'原问题','answer_id':'ans_1'}
        assert c.post('/api/chat/history/turn',json=body|{'question':'伪造'}).status_code == 409
        assert c.post('/api/chat/history/turn',json=body).status_code == 200
        assert c.post('/api/chat/history/turn',json=body).status_code == 200
        history=c.get('/api/chat/history').json()
        assert history['conversation_id']=='conversation1' and len(history['messages'])==1
        assert history['messages'][0]['response']['answer']=='可信回答'
        class Revoked:
            def get(self,key,actor):raise Problem('revoked',403)
        app.state.semantic_answers=Revoked()
        lost=c.get('/api/chat/history').json()['messages'][0]
        assert 'response' not in lost and lost['error'] and lost['question']=='原问题'
        app.state.semantic_answers=Answers()
        rotated=c.delete('/api/chat/history').json()['conversation_id']
        assert rotated != 'conversation1'
        assert c.post('/api/chat/history/turn',json=body).status_code==409
        assert c.get('/api/chat/history').json()=={'conversation_id':rotated,'messages':[]}


def test_history_is_account_scoped_and_stale_tab_cannot_clear_new_conversation(tmp_path):
    app = create_app(tmp_path / 'home', run_workers=False)
    with TestClient(app, headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup', json={'username':'owner','password':'owner-test-password'})
        class Answers:
            def get(self, key, actor):
                if key != 'ans_1' or actor['username'] != 'owner': raise Problem('missing', 404)
                return {'id':key,'question':'原问题','answer':'可信回答','facts':[],'citations':[]}
        app.state.semantic_answers = Answers()
        body={'conversation_id':'conversation1','request_id':'request001','question':'原问题','answer_id':'ans_1'}
        c.post('/api/chat/history/turn',json=body)
        assert c.post('/api/users',json={'username':'reader','password':'reader-test-password','role':'reader','groups':['team']}).status_code==200
        c.post('/api/logout')
        c.post('/api/login',json={'username':'reader','password':'reader-test-password'})
        assert c.get('/api/chat/history').json()=={'conversation_id':None,'messages':[]}
        reader_history=c.delete('/api/chat/history?conversation_id=conversation1')
        assert reader_history.status_code==200
        c.post('/api/logout')
        c.post('/api/login',json={'username':'owner','password':'owner-test-password'})
        assert c.get('/api/chat/history').json()['messages'][0]['question']=='原问题'
        new_id=c.delete('/api/chat/history?conversation_id=conversation1').json()['conversation_id']
        assert c.post('/api/chat/history/turn',json=body|{'conversation_id':new_id}).status_code==200
        stale=c.delete('/api/chat/history?conversation_id=conversation1')
        assert stale.status_code==409
        assert c.get('/api/chat/history').json()['messages'][0]['question']=='原问题'
