import json
import queue
import threading
import unittest
from collections import Counter
from unittest.mock import patch

import app
from musicdl.modules.utils.data import SongInfo
from playback_registry import TrackRegistry
from search_jobs import SearchPool


def collect(out):
    events = []
    while True:
        event = out.get(timeout=3)
        events.append(event)
        if event[0] in ('source_done', 'source_error'):
            return events


class SearchPoolTests(unittest.TestCase):
    def test_multiple_browsers_share_live_results_and_last_disconnect_cancels(self):
        proceed = threading.Event()
        stopped = threading.Event()
        cancellation = []

        def load(source, keyword, cancelled):
            cancellation.append(cancelled)
            yield 'result', {'token': 'first'}
            proceed.wait(3)
            if not cancelled.is_set():
                yield 'result', {'token': 'second'}
            stopped.set()

        pool = SearchPool(['A'], 1, load, lambda _: True)
        first, second = queue.Queue(), queue.Queue()
        pool.subscribe('A', 'word', first)
        partial = first.get(timeout=3)
        pool.subscribe('A', 'word', second)
        self.assertEqual(second.get(timeout=3), partial)
        pool.unsubscribe(first)
        self.assertFalse(cancellation[0].is_set())
        pool.unsubscribe(second)
        self.assertTrue(cancellation[0].is_set())
        pool.subscribe('A', 'word', second)
        proceed.set()
        self.assertEqual([event for event, _ in collect(second)], ['result', 'result', 'source_done'])
        self.assertTrue(stopped.is_set())
        self.assertEqual(len(cancellation), 2)

    def test_failure_partial_timeout_and_empty_result_can_be_retried(self):
        calls = Counter()

        def load(source, keyword, cancelled):
            calls[keyword] += 1
            if keyword != 'empty':
                yield 'result', {'token': 'published'}
            if keyword == 'timeout':
                raise TimeoutError
            if keyword == 'error':
                raise RuntimeError('upstream')

        pool = SearchPool(['A'], 1, load, lambda _: True)
        for keyword in ['timeout', 'error', 'empty'] * 2:
            out = queue.Queue()
            pool.subscribe('A', keyword, out)
            events = collect(out)
            if keyword == 'error':
                self.assertEqual(events[-1], ('source_error', {'source': 'A', 'message': 'upstream'}))
            else:
                self.assertEqual(events[-1][1]['timed_out'], keyword == 'timeout')
                self.assertEqual(events[-1][1]['count'], int(keyword == 'timeout'))
        self.assertEqual(calls, {'timeout': 2, 'error': 2, 'empty': 2})

    def test_cache_obeys_token_expiration_ttl_and_lru(self):
        calls = Counter()
        now, invalid = [100], set()

        def load(source, keyword, cancelled):
            calls[keyword] += 1
            yield 'result', {'token': keyword + str(calls[keyword])}

        pool = SearchPool(['A'], 1, load, lambda t: t not in invalid, clock=lambda: now[0], ttl=5, limit=2)

        def search(keyword):
            out = queue.Queue()
            pool.subscribe('A', keyword, out)
            return collect(out)[0][1]['token']

        self.assertEqual([search(q) for q in ['a', 'b', 'a', 'c', 'b']], ['a1', 'b1', 'a1', 'c1', 'b2'])
        invalid.add('b2')
        self.assertEqual(search('b'), 'b3')
        now[0] += 5
        self.assertEqual(search('b'), 'b4')

    def test_late_domestic_search_precedes_queued_slow_source(self):
        gate = threading.Event()
        calls = []

        def load(source, keyword, cancelled):
            calls.append((source, keyword))
            if len(calls) == 1:
                gate.wait(3)
            yield 'result', {'token': keyword}

        pool = SearchPool(['domestic', 'other'], 1, load, lambda _: True)
        outputs = [queue.Queue() for _ in range(3)]
        pool.subscribe('domestic', 'first', outputs[0])
        pool.subscribe('other', 'first', outputs[1])
        pool.subscribe('domestic', 'second', outputs[2])
        gate.set()
        for out in outputs:
            collect(out)
        self.assertEqual(calls, [('domestic', 'first'), ('domestic', 'second'), ('other', 'first')])


class StreamTests(unittest.TestCase):
    def test_stream_iterator_releases_connection_even_without_response_close(self):
        def open_search():
            with app.app.test_request_context('/api/search?q=test&sources=NeteaseMusicClient'):
                return app.api_search()

        with patch.object(app, 'SEARCH_CONNECTIONS', threading.BoundedSemaphore(3)), \
                patch.object(app, 'search_stream', side_effect=lambda *_: iter(['event: done\n\n'])):
            for _ in range(5):
                response = open_search()
                next(response.response)
                response.response.close()
                self.assertEqual(list(open_search().response), ['retry: 10000\n\n', 'event: done\n\n'])
                response.close()  # A late WSGI close must not release a second permit.
            pending = [open_search() for _ in range(3)]
            self.assertEqual(open_search()[1], 429)
            for response in pending:
                response.close()
            self.assertEqual(list(open_search().response), ['retry: 10000\n\n', 'event: done\n\n'])

    def test_selected_source_streams_playable_and_catalog_events_and_replays_both(self):
        source = 'NeteaseMusicClient'
        songs = [SongInfo(source=source, identifier=id_, ext=ext, song_name='Song', singers='Singer')
                 for id_, ext in [('10', 'catalog'), ('10', 'catalog'), ('invalid/', 'catalog'),
                                  ('11', 'mp3'), ('11', 'mp3')]]
        with patch.object(app, 'REGISTRY', TrackRegistry()), patch.object(app, 'fast_source_results') as fast, \
                patch.object(app, 'source_results') as slow:
            fast.side_effect = lambda *a, **kw: (song for song in songs)
            pool = SearchPool([source], 1, app._search_events, app._token_valid)
            with patch.object(app, 'FAST_SEARCH_POOL', pool):
                def search():
                    messages = []
                    for line in app.search_stream('single-source', [source]):
                        if line.startswith('event:'):
                            event, data = line.strip().splitlines()
                            messages.append((event.removeprefix('event: '), json.loads(data.removeprefix('data: '))))
                    return messages

                first = search()
                self.assertEqual([event for event, _ in first],
                                 ['source_start', 'catalog', 'result', 'source_done', 'done'])
                self.assertEqual(first[1][1], {'identifier': '10', 'source_id': source,
                                              'song_name': 'Song', 'singers': 'Singer'})
                self.assertEqual(first[3][1]['count'], 1)
                self.assertEqual(first[4][1]['count'], 1)
                self.assertEqual(search(), first)
                fast.assert_called_once()
                slow.assert_not_called()
                app.REGISTRY.invalidate(first[2][1]['token'])
                self.assertNotEqual(search()[2][1]['token'], first[2][1]['token'])
                self.assertEqual(fast.call_count, 2)

    def test_slow_sources_cannot_block_fast_pool(self):
        gate = threading.Event()
        started = threading.Event()
        def slow_load(*args):
            started.set()
            gate.wait(3)
            yield 'result', {'token': 'slow'}

        def fast_load(*args):
            started.wait(3)
            yield 'result', {'token': 'fast'}

        fast_source, slow_source = 'NeteaseMusicClient', 'KuwoMusicClient'
        with patch.object(app, 'FAST_SEARCH_POOL', SearchPool([fast_source], 1, fast_load, lambda _: True)), \
                patch.object(app, 'SEARCH_POOL', SearchPool([slow_source], 1, slow_load, lambda _: True)):
            try:
                messages = app.search_stream('parallel', [slow_source, fast_source])
                first = next(msg for msg in messages if msg.startswith('event: result'))
                self.assertIn('fast', first)
            finally:
                gate.set()
                messages.close()
