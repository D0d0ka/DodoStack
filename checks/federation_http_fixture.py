"""Invoked exclusively inside the temporary workspace of test_federation."""
import http.client
from contextlib import closing
from http.cookies import SimpleCookie
import re
import threading
import time
from urllib.parse import urlencode
from unittest.mock import patch
import server
from dodo import federation as f

identity=server.HOST_ROUTES['a.example.org'][0]
users=[server.accounts.register(name,'fixture-password',name+'@example.com',birth_date='2000-01-01',first_name='Test',last_name='User',dmail_local=name,approved=True,terms_version=server.accounts.current_terms()['id']) for name in ('owner','member','other','manager')]
server.accounts.set_role(users[0]['id'],'manager','admin',['accounts','dodomail'])
sessions=[server.accounts.issue(dict(sub=u['id'],name=u['username'],aud='server',ver=server.accounts.session_version(u['id']),exp=int(time.time())+600)) for u in users]
httpd=server.DodoServer(('127.0.0.1',0),None)
thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
jars=[SimpleCookie() for _ in users]
tickets = {(i, audience): server.accounts.issue(dict(sub=u['id'], name=u['username'],
    aud=audience, ver=server.accounts.session_version(u['id']), exp=int(time.time())+600))
    for i, u in enumerate(users) for audience in ('server', 'dodomail')}

def call(path,who=None,data=None,headers=None,host='a.example.org'):
    h={'Host':host}
    if who is not None:
        audience='dodomail' if host.startswith('dodomail.') else 'server'
        u=users[who]
        ticket=tickets[(who, audience)]
        cookie_name=identity.service_session if audience=='dodomail' else identity.main_session
        h['Cookie']=cookie_name+'='+ticket+'; '+'; '.join(f'{k}={v.value}' for k,v in jars[who].items())
        h['Origin']='https://'+host
    if data is not None:h['Content-Type']='application/x-www-form-urlencoded'
    h.update(headers or {})
    client=http.client.HTTPConnection('127.0.0.1',httpd.server_address[1],timeout=15)
    try:
        client.request('POST' if data is not None else 'GET',path,urlencode(data).encode() if data is not None else None,h)
        r=client.getresponse();body=r.read();out=dict(r.getheaders())
        if who is not None:
            for k,v in r.getheaders():
                if k.lower()=='set-cookie':jars[who].load(v)
        return r.status,body,out
    finally:client.close()

try:
    assert call('/admin/connections')[0]==303
    assert call('/admin/connections',1)[0]==403
    assert call('/admin/connections',3)[0]==403
    status,body,headers=call('/admin/connections',0)
    assert status==200,(status,body)
    assert headers['Cache-Control']=='no-store'
    csrf=re.search(rb'name="csrf" value="([^"]+)"',body)[1].decode()
    assert call('/admin/connections',0,{'remote':'b.example.org','action':'pair'})[0]==403
    assert call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'pair'},headers={'Origin':'https://evil.example.org'})[0]==403
    status,body,_=call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'pair'})
    assert status==200
    key=re.search(rb'once: ([A-Za-z0-9_-]{43})',body)[1].decode()
    assert key.encode() not in call('/admin/connections',0)[1]
    status,body,_=call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'enable','outgoing':'x'*43})
    assert status==200
    assert call(f.PATH)[0]==405
    assert call(f.PATH,data={})[0]==401
    payload=dict(id='a'*32,created=str(int(time.time())),sender='bob@b.example.org',recipient='member@a.example.org',subject='Remote subject',body='Remote body')
    auth={'Authorization':'Bearer '+key}
    assert call(f.PATH,data=payload,headers=auth)[0]==200
    host='dodomail.a.example.org'
    assert call('/contacts',host=host)[0]==303
    assert call('/contacts',1,data={},host=host)[0]==405
    status,body,_=call('/contacts',1,host=host)
    assert status==200,(status,body)
    assert b'Allow contact' not in body
    assert call(f.PATH,data=payload,headers=auth)[0]==200
    assert call(f.PATH,data=payload,headers=auth)[0]==200
    status,body,_=call('/',1,host=host)
    assert status==200 and b'Remote subject' in body and b'bob@b.example.org' in body,(status,body)
    assert b'Remote subject' not in call('/',2,host=host)[1]
    with closing(server.accounts.connect()) as db:
        msg=db.execute("SELECT id FROM user_mail WHERE external_id=?",(payload['id'],)).fetchone()[0]
    assert call('/mail/'+str(msg),2,host=host)[0]==404
    status,body,_=call('/mail/'+str(msg),1,host=host)
    assert status==200 and b'Remote body' in body
    payload['id']='b'*32
    assert call(f.PATH,data=payload,headers=auth)[0]==200
    payload['id']='c'*32
    # Sending needs only the owner-enabled connection.
    _,body,_=call('/compose',1,host=host)
    compose_csrf=re.search(rb'name="csrf_token" value="([^"]+)"',body)[1].decode()
    captured=[]
    with patch.object(f,'transmit',side_effect=lambda peer,data:captured.append(data) or True):
        status,body,_=call('/compose',1,dict(csrf_token=compose_csrf,recipient='bob@b.example.org',subject='Outbound',body='Reply text'),host=host)
    assert status==303,(status,body)
    assert captured[0]['sender']=='member@a.example.org'
    status,body,_=call('/?folder=sent',1,host=host)
    assert status==200 and b'Outbound' in body and b'sent' in body,(status,body)
    status,body,_=call('/admin/dodomail/support',3)
    assert status==200 and b'Outbound' not in body and b'Reply text' not in body,(status,body)
    # Mixed recipients are deduplicated and receive private, individually owned copies.
    with patch.object(f,'transmit',return_value=True) as transport:
        status,body,_=call('/compose',1,dict(csrf_token=compose_csrf,
            recipient='OTHER@dmail; owner@dmail bob@b.example.org, other@dmail',
            subject='Batch delivery',body='Shared batch body'),host=host)
    assert status==303,(status,body)
    assert transport.call_count==1
    with closing(server.accounts.connect()) as db:
        batch=db.execute("SELECT id,recipient_id FROM user_mail WHERE subject='Batch delivery'").fetchall()
        assert len(batch)==3
        other_id=next(row['id'] for row in batch if row['recipient_id']==users[2]['id'])
    status,body,_=call('/mail/'+str(other_id),2,host=host)
    assert status==200 and b'Shared batch body' in body
    assert b'bob@b.example.org' not in body and b'owner@dmail' not in body
    assert call('/mail/'+str(other_id),3,host=host)[0]==404
    for addresses in ('other@dmail, missing@dmail', 'other@dmail, x@unconnected.example.org',
                      'a@b.example.org,b@b.example.org,c@b.example.org,d@b.example.org,e@b.example.org,f@b.example.org'):
        with patch.object(f,'transmit') as transport:
            status,body,_=call('/compose',1,dict(csrf_token=compose_csrf,recipient=addresses,
                subject='Invalid batch',body='No delivery'),host=host)
        assert status==400,(status,body)
        transport.assert_not_called()
    with closing(server.accounts.connect()) as db:
        assert not db.execute("SELECT 1 FROM user_mail WHERE subject='Invalid batch'").fetchone()
    original_send=f.send
    def limited_send(accounts,account_id,recipient,*args,**kwargs):
        if recipient=='blocked@b.example.org':
            raise f.FederationError('Mail limit reached. Try again later.')
        return original_send(accounts,account_id,recipient,*args,**kwargs)
    with patch.object(f,'transmit',return_value=True), patch.object(f,'send',side_effect=limited_send):
        status,body,_=call('/compose',1,dict(csrf_token=compose_csrf,
            recipient='other@dmail,bob@b.example.org,blocked@b.example.org',
            subject='Partial batch',body='Keep successful deliveries'),host=host)
    assert status==400,(status,body)
    assert re.search(rb'name="recipient" value="([^"]*)"',body)[1]==b'blocked@b.example.org'
    with closing(server.accounts.connect()) as db:
        assert db.execute("SELECT count(*) FROM user_mail WHERE subject='Partial batch'").fetchone()[0]==2
    assert call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'disable'})[0]==200
    assert call(f.PATH,data=payload,headers=auth)[0]==403
    assert call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'enable','outgoing':''})[0]==200
    assert call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'disable'})[0]==200
    status,body,_=call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'rotate'})
    replacement=re.search(rb'once\): ([A-Za-z0-9_-]{43})',body)[1].decode()
    assert replacement!=key
    assert call('/admin/connections',0,{'csrf':csrf,'remote':'b.example.org','action':'enable','outgoing':'x'*43})[0]==200
    assert call(f.PATH,data=payload,headers=auth)[0]==403
    assert call(f.PATH,data=payload,headers={'Authorization':'Bearer '+replacement})[0]==200
    print('HTTP owner, CSRF, pairing, automatic contacts, mail isolation, compose, revocation and key rotation checks passed')
finally:
    httpd.shutdown();httpd.server_close();thread.join()
