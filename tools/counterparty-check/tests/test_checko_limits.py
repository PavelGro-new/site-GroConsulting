"""Offline tests: multiple processes, restarts/crashes, cache and actual HTTP handler."""
import concurrent.futures
from datetime import datetime
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import multiprocessing
from pathlib import Path
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checko_limits as limits
import server as app

NOW = datetime.fromisoformat('2026-12-16T12:00:00+03:00').timestamp()


def fixture(inn, entity='company'):
    return {'data': {'ИНН': inn, 'НаимСокр': 'ТЕСТ OFFLINE', 'ФИО': 'ТЕСТ OFFLINE'}, 'meta': {'status': 'ok'}}


def parallel_worker(directory, start, calls, same):
    gate = limits.CheckoGate(directory, clock=lambda: NOW)
    def fetch(inn, entity):
        with calls.get_lock():calls.value += 1
        time.sleep(0.03)
        return fixture(inn)
    results = []
    for index in range(8):
        try:
            gate.lookup('1234567890' if same else str(start+index).zfill(10), 'company', fetch)
            results.append('ok')
        except limits.LimitReached:results.append('limited')
    return results


def crash_worker(directory):
    limits.CheckoGate(directory, clock=lambda: NOW).lookup('1234567890', 'company', lambda *_: os._exit(9))


class GateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.now = NOW
        limits.initialize(self.directory, initial_day=limits.day_at(NOW), initial_used=0)
        self.gate = limits.CheckoGate(self.directory, clock=lambda: self.now)

    def tearDown(self):self.temp.cleanup()

    def test_exact_fifteen_and_cached_results_after_exhaustion(self):
        calls = []
        def fetch(inn, entity):calls.append(inn);return fixture(inn)
        for n in range(15):self.gate.lookup(str(n).zfill(10), 'company', fetch)
        with self.assertRaises(limits.LimitReached):self.gate.lookup('9999999999', 'company', fetch)
        self.assertEqual(self.gate.lookup('0000000000', 'company', fetch)['data']['ИНН'], '0000000000')
        self.assertEqual(len(calls), 15)
        self.assertEqual(self.gate.status()['used'], 15)

    def test_restart_retains_counter_and_cache_and_init_cannot_reset(self):
        self.gate.lookup('1234567890', 'company', fixture)
        restarted = limits.CheckoGate(self.directory, clock=lambda: NOW)
        with patch.object(app, '_request_checko_once', side_effect=AssertionError('No network')):
            restarted.lookup('1234567890', 'company', lambda *_: self.fail('Duplicate call'))
        self.assertEqual(restarted.status()['used'], 1)
        with self.assertRaises(FileExistsError):limits.initialize(self.directory, initial_day='2026-12-16', initial_used=0)
        self.assertEqual(restarted.status()['used'], 1)

    def test_multi_process_distinct_requests_never_exceed_fifteen(self):
        ctx = multiprocessing.get_context('fork')
        calls = ctx.Value('i', 0)
        queue = ctx.Queue()
        def worker(n):queue.put(parallel_worker(str(self.directory), n*100, calls, False))
        workers = [ctx.Process(target=worker, args=(n,)) for n in range(8)]
        for p in workers:p.start()
        results = [queue.get(timeout=15) for _ in workers]
        for p in workers:p.join(15);self.assertEqual(p.exitcode, 0)
        self.assertEqual(calls.value, 15)
        self.assertEqual(sum(r.count('ok') for r in results), 15)
        self.assertEqual(self.gate.status()['used'], 15)

    def test_multi_process_same_inn_has_one_provider_request(self):
        ctx = multiprocessing.get_context('fork')
        calls = ctx.Value('i', 0)
        workers = [ctx.Process(target=parallel_worker, args=(str(self.directory), 0, calls, True)) for _ in range(8)]
        for p in workers:p.start()
        for p in workers:p.join(15);self.assertEqual(p.exitcode, 0)
        self.assertEqual(calls.value, 1)
        self.assertEqual(self.gate.status()['used'], 1)

    def test_crash_does_not_refund_reserved_attempt(self):
        p = multiprocessing.get_context('fork').Process(target=crash_worker, args=(str(self.directory),))
        p.start();p.join(10)
        self.assertEqual(p.exitcode, 9)
        self.assertEqual(limits.CheckoGate(self.directory, clock=lambda: NOW).status()['used'], 1)

    def test_moscow_midnight_reset_and_cache_survives_day_boundary(self):
        self.now = datetime.fromisoformat('2026-12-16T23:59:59+03:00').timestamp()
        self.gate.lookup('1234567890', 'company', fixture)
        self.now += 2
        self.assertEqual(self.gate.status()['used'], 0)
        self.gate.lookup('1234567890', 'company', lambda *_: self.fail('Fresh cache must survive midnight'))
        self.assertEqual(self.gate.status()['used'], 0)
        self.gate.lookup('9999999999', 'company', fixture)
        self.assertEqual(self.gate.status()['used'], 1)

    def test_success_and_negative_cache_expire_at_defined_ttl(self):
        calls = []
        def fetch(inn, entity):calls.append(inn);return fixture(inn)
        self.gate.lookup('1234567890', 'company', fetch)
        self.now += limits.CACHE_SECONDS-1
        self.gate.lookup('1234567890', 'company', fetch)
        self.assertEqual(len(calls), 1)
        self.now += 2
        self.gate.lookup('1234567890', 'company', fetch)
        self.assertEqual(len(calls), 2)
        negative = lambda *_: {'data': {}, 'meta': {'status': 'ok'}}
        self.gate.lookup('0000000000', 'company', negative)
        self.gate.lookup('0000000000', 'company', lambda *_: self.fail('Negative cache'))

    def test_provider_failure_consumes_one_and_short_cache_suppresses_retry(self):
        calls = []
        def failed(*_):calls.append(True);raise TimeoutError()
        for _ in range(2):
            with self.assertRaises(limits.ProviderUnavailable):self.gate.lookup('1234567890', 'company', failed)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.gate.status()['used'], 1)
        self.now += 61
        with self.assertRaises(limits.ProviderUnavailable):self.gate.lookup('1234567890', 'company', failed)
        self.assertEqual(self.gate.status()['used'], 2)

    def test_missing_corrupt_or_unwritable_storage_blocks_before_fetch(self):
        path = self.directory/'checko.sqlite3'
        path.unlink()
        with self.assertRaises(limits.StorageUnavailable):self.gate.lookup('1234567890','company',lambda *_:self.fail('No quota storage'))
        path.write_bytes(b'not a database')
        with self.assertRaises(limits.StorageUnavailable):self.gate.lookup('1234567890','company',lambda *_:self.fail('Corrupt storage'))

    def test_readonly_ledger_fails_closed_before_provider(self):
        path=self.directory/'checko.sqlite3'
        path.chmod(0o400)
        try:
            with self.assertRaises(limits.StorageUnavailable):self.gate.lookup('1234567890','company',lambda *_:self.fail('Readonly ledger'))
        finally:path.chmod(0o600)

    def test_http_redirect_does_not_create_second_upstream_request(self):
        hits = []
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(handler):
                hits.append(handler.path)
                handler.send_response(302);handler.send_header('Location','/second');handler.end_headers()
            def log_message(*_):pass
        server = ThreadingHTTPServer(('127.0.0.1',0),Redirect)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),app.NoRedirect())
            with self.assertRaises(urllib.error.HTTPError):opener.open('http://127.0.0.1:'+str(server.server_port)+'/first')
            self.assertEqual(hits,['/first'])
        finally:server.shutdown();server.server_close();thread.join()


class QuietHandler(app.Handler):
    def log_message(*_):pass


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        limits.initialize(self.temp.name,initial_day=limits.day_at(NOW),initial_used=0)
        self.gate=limits.CheckoGate(self.temp.name,clock=lambda:NOW)
        self.patches=[patch.object(app,'GATE',self.gate),patch.object(app,'ALLOW_PAID',True),patch.object(app,'CHECKO_API_KEY','fake-offline-key'),patch.object(app,'_request_checko_once',side_effect=fixture)]
        for p in self.patches:p.start()
        self.provider=app._request_checko_once
        self.server=ThreadingHTTPServer(('127.0.0.1',0),QuietHandler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()

    def request(self,payload=None,*,raw=None,referer='',method='POST',path='/api/company'):
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
        connection.request(method,path,raw if raw is not None else json.dumps(payload),{'Content-Type':'application/json','Referer':referer})
        response=connection.getresponse();result=response.status,json.loads(response.read()),dict(response.getheaders())
        connection.close();return result

    def test_api_limit_message_is_displayable_and_cache_still_works(self):
        for n in range(15):self.assertEqual(self.request({'inn':str(n).zfill(10)})[0],200)
        status,body,headers=self.request({'inn':'9999999999','force':True,'refresh':True})
        self.assertEqual(status,429);self.assertEqual(body['code'],'daily_checko_limit')
        self.assertIn('00:00 МСК',body['error']);self.assertGreater(int(headers['Retry-After']),0)
        self.assertEqual(self.request({'inn':'0000000000'})[0],200)
        status,body,_=self.request({'inn':'9999999999'},referer='https://checking.gro-consult.ru/zh/')
        self.assertEqual(status,429);self.assertIn('00:00',body['error']);self.assertNotIn('Дневной',body['error'])
        self.assertEqual(self.provider.call_count,15)

    def test_invalid_requests_never_consume_budget(self):
        for payload in ({'inn':'123'},[],{'inn':None}):self.assertEqual(self.request(payload)[0],400)
        self.assertEqual(self.request(raw='{bad')[0],400)
        self.assertEqual(self.request(raw='x'*2049)[0],413)
        self.assertEqual(self.gate.status()['used'],0);self.provider.assert_not_called()

    def test_company_and_entrepreneur_keep_existing_normalized_contract(self):
        for inn,entity in [('1234567890','company'),('123456789012','entrepreneur')]:
            status,body,_=self.request({'inn':inn})
            self.assertEqual(status,200);self.assertEqual(body['company']['inn'],inn)
            self.assertEqual(body['entityType'],entity);self.assertIn('risks',body)
            self.assertEqual(self.request({'inn':inn})[0],200)
        self.assertEqual(self.provider.call_count,2)

    def test_empty_provider_result_is_cached_404(self):
        self.provider.side_effect=lambda *_:{'data':{},'meta':{'status':'ok'}}
        for _ in range(2):self.assertEqual(self.request({'inn':'0000000000'})[0],404)
        self.provider.assert_called_once()

    def test_fail_closed_health_and_response_without_storage(self):
        Path(self.temp.name,'checko.sqlite3').unlink()
        self.assertEqual(self.request({'inn':'1234567890'})[0],503)
        self.assertEqual(self.request(method='GET',path='/health')[0],503)
        self.provider.assert_not_called()

    def test_staging_and_missing_key_never_consume_budget(self):
        with patch.object(app,'ALLOW_PAID',False):self.assertEqual(self.request({'inn':'1234567890'})[0],503)
        with patch.object(app,'CHECKO_API_KEY',''):self.assertEqual(self.request({'inn':'1234567890'})[0],503)
        self.assertEqual(self.gate.status()['used'],0);self.provider.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
