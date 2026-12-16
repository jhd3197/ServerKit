"""Opt in with SERVERKIT_TRAFFIC_DOCKER=1. No mounts, networking or host ports."""
import os
import subprocess

import pytest

from app.services.nginx.traffic import signal, validate
from app.services.nginx_service import NginxService


@pytest.mark.skipif(os.getenv('SERVERKIT_TRAFFIC_DOCKER') != '1', reason='Isolated Docker trial')
def test_real_nginx_decisions():
    def site(name, mode, listen, backend, **limits):
        rendered = NginxService.render_site_config(
            name, 'docker', [f'{name}.test'], port=backend,
            traffic_protection=dict(mode=mode, rate=1, burst=1, **limits))
        assert rendered['success']
        return rendered['config'].replace('listen 80;', f'listen {listen};').replace(
            'listen [::]:80;', f'listen [::]:{listen};')

    path, signature = signal('trial', validate(dict(mode='observe', rate=1, burst=1)))
    config = ('events {}\nhttp {\n'
              'server { listen 9090; location / { return 200 "ok"; } }\n'
              + site('trial', 'observe', 8101, 9090)
              + site('limited', 'enforce', 8102, 9090, prefix='/store')
              + site('slow', 'enforce', 8103, 9091, concurrency=1)
              + '}\n')
    script = """set -eu
cat >/tmp/test.conf <<'END'
""" + config + """END
nginx -t -c /tmp/test.conf
nginx -c /tmp/test.conf
check() {
    code=$1
    shift
    wget -S -T 3 -O /dev/null "$@" 2>/tmp/response || true
    grep -q "HTTP/1.1 $code" /tmp/response || { cat /tmp/response; exit 1; }
}
check 204 http://127.0.0.1:8101PROBE_PATH
grep -qi 'X-ServerKit-Traffic: EXPECTED_SIGNAL' /tmp/response
for i in 1 2 3 4; do check 200 http://127.0.0.1:8101/store; done
grep -q 'REJECTED_DRY_RUN.*tg=public' /var/log/nginx/trial.access.log
check 200 http://127.0.0.1:8102/store
check 200 http://127.0.0.1:8102/store/books
check 429 http://127.0.0.1:8102/store/books
check 200 http://127.0.0.1:8102/store/checkout
check 200 http://127.0.0.1:8102/store/api/data
check 200 http://127.0.0.1:8102/storehouse
check 200 'http://127.0.0.1:8102/store?item=1'
check 200 --header="Cookie: session=ok" http://127.0.0.1:8102/store
check 200 --header="Authorization: Bearer test" http://127.0.0.1:8102/store
check 200 --header="Accept: text/event-stream" http://127.0.0.1:8102/store
check 200 --header="Upgrade: websocket" http://127.0.0.1:8102/store
check 200 --post-data=example http://127.0.0.1:8102/store
grep -q 'REJECTED.*tg=public' /var/log/nginx/limited.access.log
test "$(grep -c 'tg=excluded' /var/log/nginx/limited.access.log)" -eq 9
# Keep one upstream busy long enough for a second connection to be refused.
(sleep 2; printf 'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok') | nc -l -p 9091 >/dev/null &
sleep 0.1
wget -q -T 4 -O /dev/null http://127.0.0.1:8103/page &
first=$!
sleep 0.25
check 503 http://127.0.0.1:8103/page
wait "$first"
grep -q 'lc=REJECTED tg=public' /var/log/nginx/slow.access.log
"""
    script = script.replace('PROBE_PATH', path).replace('EXPECTED_SIGNAL', signature)
    subprocess.run(['docker', 'run', '--rm', '--pull=never', '-i', '--network', 'none',
                    '--entrypoint', 'sh', 'nginx:1.28.0-alpine', '-s'],
                   input=script.encode(), check=True, timeout=30)
