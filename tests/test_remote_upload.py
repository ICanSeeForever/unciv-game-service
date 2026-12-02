"""Upload deadlines exercise cancellation/fallback without any real network PUT."""
import asyncio
import json
import time

import httpx
import pytest

from app.game import remote


@pytest.fixture
def fake_egress(monkeypatch):
    monkeypatch.setattr(remote, '_UPLOAD_PROXIES', ['http://proxy-one', 'http://proxy-two'])
    monkeypatch.setattr(remote, '_PUT_TOTAL_TIMEOUT', 0.3)
    real_client = httpx.AsyncClient
    calls, closed = [], []

    def install(handler):
        def client(**kwargs):
            proxy = kwargs.pop('proxy')
            assert kwargs['timeout'].connect == 3.0
            assert kwargs['timeout'].write == 10.0
            assert kwargs['timeout'].read == 10.0

            async def dispatch(request):
                calls.append((proxy, request))
                try:
                    return await handler(proxy, request)
                finally:
                    closed.append(proxy)
            return real_client(transport=httpx.MockTransport(dispatch), **kwargs)
        monkeypatch.setattr(remote.httpx, 'AsyncClient', client)
        return calls, closed
    return install


def test_hung_proxies_are_cancelled_before_direct_upload(fake_egress):
    async def handler(proxy, request):
        if proxy:
            await asyncio.Event().wait()
        assert request.content == b'raw-save'
        return httpx.Response(200)

    calls, closed = fake_egress(handler)
    started = time.monotonic()
    assert asyncio.run(remote.put_file('https://example.invalid', 'game', 'raw-save')) == remote.FALLBACK_UID
    assert time.monotonic() - started < 0.5
    assert [proxy for proxy, _ in calls] == ['http://proxy-one', 'http://proxy-two', None]
    assert closed == ['http://proxy-one', 'http://proxy-two', None]


def test_total_deadline_cancels_active_upload_and_leaves_no_task(fake_egress):
    async def handler(proxy, request):
        # A slow/drip-fed response need never trigger an HTTPX phase timeout.
        while True:
            await asyncio.sleep(0.005)

    calls, closed = fake_egress(handler)

    async def run():
        started = time.monotonic()
        with pytest.raises(httpx.TimeoutException):
            await remote.put_file('https://example.invalid', 'game_Preview', '{}')
        assert 0.25 <= time.monotonic() - started < 0.5
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(run())
    assert len(calls) == 3
    assert len(closed) == 3


@pytest.mark.parametrize('version', [4, 5])
@pytest.mark.parametrize('success_at', [0, 1, 2, None])
def test_auth_fallback_and_origin_rejection(fake_egress, version, success_at):
    raw = json.dumps({'version': {'number': version}, 'civilizations': [
        {'civName': 'Spectator', 'playerId': 'spectator-id'}]})
    auths = [('caller-id', 'secret'), ('spectator-id', ''), (remote.FALLBACK_UID, '')]
    attempt = 0

    async def handler(proxy, request):
        nonlocal attempt
        assert proxy == 'http://proxy-one'
        assert request.content == raw.encode()
        expected = httpx.Request('PUT', str(request.url))
        expected = next(httpx.BasicAuth(*auths[attempt]).auth_flow(expected))
        assert request.headers['Authorization'] == expected.headers['Authorization']
        status = 200 if attempt == success_at else 401
        attempt += 1
        return httpx.Response(status)

    calls, _ = fake_egress(handler)
    if success_at is None:
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(remote.put_file('https://example.invalid', 'game', raw, uid='caller-id', password='secret'))
        assert len(calls) == 3
    else:
        assert asyncio.run(remote.put_file('https://example.invalid', 'game', raw, uid='caller-id', password='secret')) == auths[success_at][0]
        assert len(calls) == success_at + 1


def test_outer_deadline_bounds_whole_operation(monkeypatch):
    monkeypatch.setattr(remote, '_PUT_TOTAL_TIMEOUT', 0.05)
    cancelled = []

    async def stalled(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    monkeypatch.setattr(remote, '_put_file', stalled)
    with pytest.raises(httpx.TimeoutException, match='total upload deadline'):
        asyncio.run(remote.put_file('https://example.invalid', 'game', '{}'))
    assert cancelled == [True]


def test_auth_retries_share_deadline(fake_egress, monkeypatch):
    monkeypatch.setattr(remote, '_UPLOAD_PROXIES', [])
    monkeypatch.setattr(remote, '_PUT_TOTAL_TIMEOUT', 0.1)

    async def handler(proxy, request):
        await asyncio.sleep(0.06)
        return httpx.Response(401)

    calls, closed = fake_egress(handler)
    raw = json.dumps({'civilizations': [{'civName': 'Spectator', 'playerId': 'spectator'}]})
    with pytest.raises(httpx.TimeoutException):
        asyncio.run(remote.put_file('https://example.invalid', 'game', raw, uid='caller'))
    assert len(calls) == 2  # third credential must not receive a fresh budget
    assert len(closed) == 2


def test_success_log_never_exposes_proxy_credentials(fake_egress, monkeypatch, caplog):
    monkeypatch.setattr(remote, '_UPLOAD_PROXIES', ['http://secret-user:secret-password@proxy-one'])
    async def handler(proxy, request):
        return httpx.Response(200)
    fake_egress(handler)
    with caplog.at_level('INFO', logger=remote.__name__):
        asyncio.run(remote.put_file('https://example.invalid', 'game', '{}'))
    assert 'via proxy #1' in caplog.text
    assert 'secret-user' not in caplog.text
    assert 'secret-password' not in caplog.text
