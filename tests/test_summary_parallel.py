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
