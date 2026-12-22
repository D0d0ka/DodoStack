"""One disposable localhost stack, started only in an isolated source copy."""
import json
import sys
import threading
import time
import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
server.HOST_ROUTES = server.host_routes('', port=httpd.server_address[1], https=False)
identity = server.HOST_ROUTES['localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Local', last_name='Fixture', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ('owner', 'member')]
cookies = {}
for user in users:
    for audience in ('server', 'dodomail'):
        cookies[user['username'] + ':' + audience] = server.accounts.issue(dict(
            sub=user['id'], name=user['username'], aud=audience,
            ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
try:
    print('READY ' + json.dumps(dict(port=httpd.server_address[1], cookies=cookies)), flush=True)
    sys.stdin.readline()
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
