import http.client
import socket

import pytest

from antenna.clock import SystemClock
from antenna.config import Config
from antenna.home import HomeServer
from antenna.web import WebFrontEnd


@pytest.mark.parametrize('home', [False, True], ids=['sitting', 'home'])
def test_loopback_startup_needs_no_dns(home, dd, monkeypatch):
    def unexpected_dns(*args):
        pytest.fail('numeric loopback bind must not wait for reverse DNS')

    monkeypatch.setattr(socket, 'getfqdn', unexpected_dns)
    frontend = HomeServer(dd, Config(), SystemClock()) if home else WebFrontEnd()
    frontend.start()
    try:
        assert frontend.server.server_name == '127.0.0.1'
        assert frontend.server.server_port == frontend.port
        conn = http.client.HTTPConnection('127.0.0.1', frontend.port, timeout=5)
        try:
            conn.request('GET', '/')
            response = conn.getresponse()
            assert response.status == 200 and b'antenna' in response.read()
        finally:
            conn.close()
    finally:
        if home:
            frontend.request_shutdown()
            frontend.worker.shutdown()
        frontend.close()
