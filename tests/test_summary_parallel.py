import asyncio
import unittest
from unittest.mock import patch
from app.routers import internal as m

class SummaryParallelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        m._external_cache.clear()
        m._external_pending.clear()
        m._external_slots = asyncio.Semaphore(6)

    async def test_reads_overlap_and_keep_order(self):
        started=[]
        ready=asyncio.Event()
        async def read(name,status,host=None):
            if not host:return None
            started.append(name)
            if len(started)==3:ready.set()
            await asyncio.wait_for(ready.wait(),1)
            return {'name':name}
        with patch.object(m,'_session_statuses',return_value={'a':'game','b':'game','c':'game'}), patch.object(m,'_external_host',return_value='https://example.test'), patch.object(m,'_summarize_game',side_effect=read):
            result=await m.active_summary()
        self.assertEqual([g['name'] for g in result['games']],['a','b','c'])

    async def test_simultaneous_viewers_share_refresh(self):
        calls=[]
        async def read(*args):
            calls.append(args)
            await asyncio.sleep(0)
            return {'name':'a'}
        with patch.object(m,'_summarize_game',side_effect=read):
            values=await asyncio.gather(*(m._summarize_external('a','game','https://example.test') for _ in range(8)))
            again=await m._summarize_external('a','game','https://example.test')
        self.assertEqual(len(calls),1)
        self.assertTrue(all(v==again for v in values))
        self.assertFalse(m._external_pending)

    async def test_external_fetches_are_bounded_to_six(self):
        running = 0
        peak = 0
        full = asyncio.Event()
        release = asyncio.Event()
        async def read(name, *args):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            if running == 6:
                full.set()
            await release.wait()
            running -= 1
            return {'name': name}
        with patch.object(m, '_summarize_game', side_effect=read):
            tasks = [asyncio.create_task(m._summarize_external(str(i), 'game', 'https://example.test')) for i in range(10)]
            try:
                await asyncio.wait_for(full.wait(), 1)
                self.assertEqual(peak, 6)
            finally:
                release.set()
                await asyncio.gather(*tasks)
        self.assertEqual(peak, 6)
        self.assertFalse(m._external_pending)

    async def test_cancelled_viewer_does_not_cancel_shared_refresh(self):
        started = asyncio.Event()
        release = asyncio.Event()
        async def read(*args):
            started.set()
            await release.wait()
            return {'name': 'a'}
        with patch.object(m, '_summarize_game', side_effect=read) as mock:
            viewer = asyncio.create_task(m._summarize_external('a', 'game', 'https://example.test'))
            await asyncio.wait_for(started.wait(), 1)
            viewer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await viewer
            release.set()
            self.assertEqual(await m._summarize_external('a', 'game', 'https://example.test'), {'name': 'a'})
            self.assertEqual(mock.call_count, 1)
        self.assertFalse(m._external_pending)

    async def asyncTearDown(self):
        tasks = list(m._external_pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        m._external_cache.clear()

    async def test_stale_returns_before_hung_refresh_and_updates_later(self):
        key = ('a', 'game', 'https://example.test')
        old = {'name': 'a', 'turn': 1}
        m._external_cache[key] = (m.time.monotonic() - 121, old)
        release = asyncio.Event()
        async def read(*args):
            await release.wait()
            return {'name': 'a', 'turn': 2}
        with patch.object(m, '_summarize_game', side_effect=read) as mock:
            for _ in range(3):
                self.assertEqual(await asyncio.wait_for(m._summarize_external(*key), .1), old)
            task = m._external_pending[key]
            self.assertFalse(task.done())
            release.set()
            await task
            self.assertEqual(await m._summarize_external(*key), {'name': 'a', 'turn': 2})
            self.assertEqual(mock.call_count, 1)

    async def test_failed_refresh_preserves_success_and_timestamp(self):
        from app.services.replay_artifacts import Busy
        key = ('a', 'game', 'https://example.test')
        cached = (m.time.monotonic() - 121, {'name': 'a'})
        for failure in (None, ValueError('bad save'), Busy('full')):
            with self.subTest(failure=failure):
                m._external_cache[key] = cached
                async def read(*args):
                    if isinstance(failure, Exception):
                        raise failure
                    return failure
                with patch.object(m, '_summarize_game', side_effect=read):
                    self.assertEqual(await m._summarize_external(*key), cached[1])
                    await m._external_pending[key]
                self.assertEqual(m._external_cache[key], cached)
                self.assertFalse(m._external_pending)

    async def test_cold_total_budget_partial_results_and_background_warming(self):
        release = asyncio.Event()
        async def read(name, status, host=None):
            if name.startswith('slow'):
                await release.wait()
            return {'name': name}
        # Put fast before the queued slow games so semaphore saturation is explicit.
        statuses = {'local': 'game', 'fast': 'game', **{f'slow{i}': 'game' for i in range(12)}}
        with patch.object(m, '_session_statuses', return_value=statuses), patch.object(m, '_external_host', side_effect=lambda n: None if n == 'local' else 'host'), patch.object(m, '_summarize_game', side_effect=read), patch.object(m, '_ACTIVE_SUMMARY_WAIT', .05):
            start = m.time.monotonic()
            result = await asyncio.wait_for(m.active_summary(), .5)
            self.assertLess(m.time.monotonic() - start, .3)
            self.assertEqual(result, {'games': [{'name': 'local'}, {'name': 'fast'}]})
            self.assertEqual(len(m._external_pending), 12)
            release.set()
            await asyncio.gather(*list(m._external_pending.values()))
            self.assertEqual(len((await m.active_summary())['games']), 14)

    async def test_hung_refresh_times_out_and_releases_slot(self):
        key = ('a', 'game', 'host')
        async def read(*args):
            await asyncio.Event().wait()
        with patch.object(m, '_summarize_game', side_effect=read), patch.object(m, '_EXTERNAL_REFRESH_TIMEOUT', .02):
            self.assertIsNone(await asyncio.wait_for(m._summarize_external(*key), .5))
        self.assertFalse(m._external_pending)
        self.assertNotIn(key, m._external_cache)
        self.assertEqual(m._external_slots._value, 6)

    async def test_per_game_errors_do_not_remove_healthy_games(self):
        from app.services.replay_artifacts import Busy
        async def read(name, *args):
            if name != 'healthy':
                raise Busy('full') if name == 'busy' else ValueError('bad save')
            return {'name': name}
        for host in (None, 'host'):
            with self.subTest(host=host), patch.object(m, '_session_statuses', return_value={'busy': 'game', 'bad': 'game', 'healthy': 'game'}), patch.object(m, '_external_host', return_value=host), patch.object(m, '_summarize_game', side_effect=read):
                self.assertEqual(await m.active_summary(), {'games': [{'name': 'healthy'}]})

    async def test_host_and_status_changes_do_not_reuse_cache(self):
        async def read(name, status, host):
            return {'name': name, 'status': status, 'source': host}
        with patch.object(m, '_summarize_game', side_effect=read) as mock:
            for status, host in [('game', 'old'), ('game', 'new'), ('paused', 'new')]:
                result = await m._summarize_external('a', status, host)
                self.assertEqual(result, {'name': 'a', 'status': status, 'source': host})
            self.assertEqual(mock.call_count, 3)

    async def test_source_selected_before_decode_and_sync_stays_local(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, params in {'remote': {'HOST': 'https://other/', 'EXTERNAL': True}, 'sync': {'HOST': 'https://other', 'SYNC': True}, 'local': {'HOST': m._INTERNAL_HOST}}.items():
                (root / name).mkdir()
                (root / name / 'game_params.json').write_text(json.dumps(params))
            async def read(name, status, host=None):
                return {'name': name}
            with patch.object(m, '_CORE_DATA', root), patch.object(m, '_session_statuses', return_value={'remote': 'game', 'sync': 'game', 'local': 'game'}), patch.object(m, '_summarize_game', side_effect=read) as mock:
                self.assertEqual(len((await m.active_summary())['games']), 3)
                calls = [(c.args[0], c.args[2] if len(c.args) > 2 else None) for c in mock.call_args_list]
                self.assertCountEqual(calls, [('remote', 'https://other'), ('sync', None), ('local', None)])

    async def test_cancelled_active_request_keeps_refresh_alive(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def read(*args):
            started.set()
            await release.wait()
            return {'name': 'a'}
        with patch.object(m, '_session_statuses', return_value={'a': 'game'}), patch.object(m, '_external_host', return_value='host'), patch.object(m, '_summarize_game', side_effect=read):
            viewer = asyncio.create_task(m.active_summary())
            await asyncio.wait_for(started.wait(), 1)
            viewer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await viewer
            task = m._external_pending[('a', 'game', 'host')]
            self.assertFalse(task.cancelled())
            release.set()
            await task
            self.assertEqual(await m.active_summary(), {'games': [{'name': 'a'}]})

    async def test_old_inflight_source_cannot_overwrite_new_source(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def read(name, status, host):
            if host == 'old':
                started.set()
                await release.wait()
            return {'name': name, 'source': host}
        with patch.object(m, '_summarize_game', side_effect=read):
            old = asyncio.create_task(m._summarize_external('a', 'game', 'old'))
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual(await m._summarize_external('a', 'game', 'new'), {'name': 'a', 'source': 'new'})
            release.set()
            await old
            self.assertEqual(await m._summarize_external('a', 'game', 'new'), {'name': 'a', 'source': 'new'})
