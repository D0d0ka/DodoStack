"""Federation tests use isolated account stores and loopback HTTP only."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import socket
import shutil
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from dodo.auth import AccountStore
from dodo import federation as f


class FederationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.a = AccountStore(Path(self.temp.name)/'a.db','fixture-a')
        self.b = AccountStore(Path(self.temp.name)/'b.db','fixture-b')
        self.alice = self.register(self.a,'alice')
        self.bob = self.register(self.b,'bob')
        self.other = self.register(self.b,'other')
        self.keya = self.pair(self.a,'b.example.org','a.example.org')
        self.keyb = self.pair(self.b,'a.example.org','b.example.org')
        for store, remote, token in ((self.a,'b.example.org',self.keyb),(self.b,'a.example.org',self.keya)):
            with closing(store.connect()) as db, db:
                db.execute('UPDATE federation_peers SET outgoing_token=?,enabled=1 WHERE authority=?',(token,remote))
        self.allow(self.a,self.alice,'bob@b.example.org')
        self.allow(self.b,self.bob,'alice@a.example.org')

    def register(self, store, name):
        return store.register(name,'fixture-password',name+'@example.com',birth_date='2000-01-01',
            first_name='Test',last_name='User',dmail_local=name,approved=True,terms_version=store.current_terms()['id'])['id']

    def pair(self,store,remote,local):
        with closing(store.connect()) as db,db:
            return f.pair(db,remote,local)

    def allow(self,store,who,addr,allow=True):
        with closing(store.connect()) as db,db:
            f.contact(db,who,addr,allow)

    def payload(self,**kwargs):
        return dict(id='a'*32,sender='alice@a.example.org',recipient='bob@b.example.org',subject='Hello',body='Private text',created=str(int(time.time()))) | kwargs

    def receive(self,data=None,key=None):
        return f.receive(self.b,{k:[v] for k,v in (data or self.payload()).items()},'Bearer '+(key or self.keyb),'b.example.org')

    def test_delivery_retry_and_replay_are_one_message(self):
        def bridge(peer,data):
            self.assertEqual(peer['outgoing_token'],self.keyb)
            self.assertEqual(self.receive(data),200)
            return False  # remote committed, but acknowledgement was lost
        with patch.object(f,'transmit',side_effect=bridge):
            self.assertFalse(f.send(self.a,self.alice,'bob@b.example.org','Hello','Private text'))
        with closing(self.a.connect()) as db:
            row = db.execute("SELECT * FROM user_mail WHERE sender_id=?",(self.alice,)).fetchone()
        with patch.object(f,'transmit',side_effect=lambda peer,data:self.receive(data)==200):
            self.assertTrue(f.send(self.a,self.alice,retry_id=row['id']))
        with closing(self.b.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM user_mail').fetchone()[0],1)
            msg=db.execute('SELECT * FROM user_mail').fetchone()
            self.assertEqual(msg['recipient_id'],self.bob)
            self.assertIsNone(msg['sender_id'])
            self.assertEqual(msg['external_sender'],'alice@a.example.org')
        with self.assertRaises(f.FederationError):
            f.send(self.a,self.alice,retry_id=row['id'])

    def test_identity_consent_revocation_and_destination(self):
        self.assertEqual(self.receive(key='x'*43),403)
        self.assertEqual(self.receive(self.payload(sender='owner@evil.example.org')),403)
        self.assertEqual(self.receive(self.payload(recipient='bob@evil.example.org')),403)
        self.assertEqual(self.receive(self.payload(recipient='other@b.example.org')),403)
        self.assertEqual(self.receive(self.payload(recipient='support@b.example.org')),429)
        self.allow(self.b,self.bob,'alice@a.example.org',False)
        self.assertEqual(self.receive(),403)
        self.allow(self.b,self.bob,'alice@a.example.org')
        with closing(self.b.connect()) as db,db:
            db.execute('UPDATE federation_peers SET enabled=0')
        self.assertEqual(self.receive(),403)

    def test_size_timestamp_and_duplicate_fields(self):
        self.assertEqual(self.receive(self.payload(body='x'*12001)),429)
        self.assertEqual(self.receive(self.payload(created=str(int(time.time())-604801))),400)
        self.assertEqual(self.receive(self.payload(created=str(int(time.time())+61))),400)
        data={k:[v] for k,v in self.payload().items()};data['sender'].append('other@a.example.org')
        self.assertEqual(f.receive(self.b,data,'Bearer '+self.keyb,'b.example.org'),400)

    def test_persistent_rate_limits_and_storage(self):
        for i in range(5):
            self.assertEqual(self.receive(self.payload(id=f'{i:032x}')),200)
        self.assertEqual(self.receive(self.payload(id='f'*32)),429)
        self.assertEqual(self.receive(self.payload(id=f'{0:032x}')),200)
        with closing(self.b.connect()) as db,db:
            self.assertTrue(db.execute('SELECT count(*) FROM federation_limits').fetchone()[0])
            for i in range(995):
                db.execute("INSERT INTO user_mail(recipient_id,subject,body,external_peer,external_id) VALUES (?,'s','b','x',?)",(self.bob,str(i)))
            with self.assertRaisesRegex(f.FederationError,'storage'):
                f.storage(db,self.bob)
            db.execute("UPDATE user_mail SET delivery_status='discarded',body='' WHERE id=1")
            f.storage(db,self.bob)

    def test_contacts_and_sender_isolation(self):
        with self.assertRaises(f.FederationError):
            f.send(self.a,self.alice,'unknown@b.example.org','hi','body')
        with closing(self.b.connect()) as db:
            self.assertFalse(db.execute('SELECT 1 FROM federation_contacts WHERE account_id=?',(self.other,)).fetchone())
        with closing(self.a.connect()) as db,db:
            db.execute('UPDATE users SET approved=0 WHERE id=?',(self.alice,))
        with self.assertRaises(f.FederationError):
            f.send(self.a,self.alice,'bob@b.example.org','hi','body')

    def test_reject_private_dns_before_connect_and_validate_addresses(self):
        for value in ('localhost','127.0.0.1','a.example.org/path','a.example.org:0','a.example.org:65536','a..org','a.example.org@evil.org'):
            with self.subTest(value=value), self.assertRaises(f.FederationError):f.authority(value)
        self.assertEqual(f.authority('A.Example.org:443'),'a.example.org')
        for ip in ('127.0.0.1','10.0.0.1','169.254.169.254','::1','::ffff:127.0.0.1'):
            with patch.object(socket,'getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]), patch.object(socket,'socket') as sock:
                with self.assertRaises(f.FederationError):f.PublicHTTPS('a.example.org').connect()
                sock.assert_not_called()

    def test_real_tls_validates_certificate_hostname_and_never_redirects(self):
        openssl=shutil.which('openssl')
        if not openssl:
            self.skipTest('Disposable TLS certificates require OpenSSL')
        cert=Path(self.temp.name)/'fixture.crt';key=Path(self.temp.name)/'fixture.key'
        subprocess.run([openssl,'req','-x509','-newkey','rsa:2048','-nodes','-days','1',
            '-subj','/CN=b.example.org','-keyout',str(key),'-out',str(cert)],
            check=True,capture_output=True,timeout=20)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
        captured=[]
        class Handler(BaseHTTPRequestHandler):
            status=200
            def do_POST(self):
                captured.append((self.path,self.headers.get('Authorization'),self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(self.status)
                if self.status==302:self.send_header('Location','https://unrelated.example.org/')
                self.send_header('Content-Length','0');self.end_headers()
            def log_message(self,*args):pass
        httpd=HTTPServer(('127.0.0.1',0),Handler)
        httpd.socket=context.wrap_socket(httpd.socket,server_side=True)
        thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
        original_resolver=socket.getaddrinfo
        def resolve(host,port,**kwargs):
            self.assertIn(host,{'b.example.org','wrong.example.org'})
            return original_resolver('127.0.0.1',port,**kwargs)
        original_ip_parser=f.ipaddress.ip_address
        def fixture_ip(value):
            return SimpleNamespace(is_global=True) if value=='127.0.0.1' else original_ip_parser(value)
        trusted=ssl.create_default_context(cafile=str(cert))
        peer=dict(authority='b.example.org:'+str(httpd.server_port),outgoing_token='x'*43)
        try:
            # Permit loopback only inside this TLS fixture. Private-address rejection has its own test.
            with patch.object(f.socket,'getaddrinfo',side_effect=resolve), patch.object(f.ipaddress,'ip_address',side_effect=fixture_ip):
                self.assertFalse(f.transmit(peer,self.payload()))  # untrusted CA
                with patch.object(f.ssl,'create_default_context',return_value=trusted):
                    self.assertTrue(f.transmit(peer,self.payload()))
                    self.assertFalse(f.transmit(peer | dict(authority='wrong.example.org:'+str(httpd.server_port)),self.payload()))
                    Handler.status=302
                    self.assertFalse(f.transmit(peer,self.payload()))
            self.assertEqual(len(captured),2)
            self.assertEqual(captured[0][0],f.PATH)
            self.assertEqual(captured[0][1],'Bearer '+'x'*43)
            self.assertIn(b'body=Private+text',captured[0][2])
        finally:
            httpd.shutdown();httpd.server_close();thread.join()

    def test_concurrent_replays_only_consume_one_delivery(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(lambda _: self.receive(),range(16))),[200]*16)
        with closing(self.b.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM user_mail').fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count FROM federation_limits WHERE scope='in:global'").fetchone()[0],1)

    def test_discarded_receipt_blocks_redelivery_and_stale_sends_retry(self):
        self.assertEqual(self.receive(),200)
        with closing(self.b.connect()) as db,db:
            db.execute("UPDATE user_mail SET body='',delivery_status='discarded'")
        self.assertEqual(self.receive(),200)
        with closing(self.b.connect()) as db:
            self.assertEqual(db.execute('SELECT body FROM user_mail').fetchone()[0],'')
        with patch.object(f,'transmit',return_value=False):
            f.send(self.a,self.alice,'bob@b.example.org','Hi','Retry body')
        with closing(self.a.connect()) as db,db:
            row=db.execute('SELECT * FROM user_mail').fetchone()
            db.execute("UPDATE user_mail SET delivery_status='sending',external_attempted=?",(str(int(time.time())-31),))
        with patch.object(f,'transmit',return_value=True):
            self.assertTrue(f.send(self.a,self.alice,retry_id=row['id']))
        with closing(self.a.connect()) as db:
            self.assertEqual(db.execute('SELECT external_id FROM user_mail').fetchone()[0],row['external_id'])

    def test_isolated_http_routes(self):
        from checks.workspace_fixture import copy_workspace
        root=Path(self.temp.name)/'workspace';root.mkdir()
        repo=Path(__file__).resolve().parents[1]
        copy_workspace(repo,root)
        env={k:v for k,v in os.environ.items() if not k.startswith('DODO_') and k not in {'DATABASE_URL','UPLOAD_FOLDER','PYTHONPATH'}}
        env.update(DODO_WORKSPACE_HOSTS='https://a.example.org',DODO_SECRET_KEY='isolated-federation')
        script=(repo/'checks/federation_http_fixture.py').read_text()
        result=subprocess.run([sys.executable,'-c',script],cwd=root,env=env,capture_output=True,text=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
