import json
import threading
import unittest
from unittest.mock import MagicMock, patch

import requests

from player_netease import search_public_netease


def catalog(identifier, name='晴天', artist='演唱者', **fields):
    return dict(id=identifier, name=name, ar=[{'name': artist}], dt=210000,
                al={'name': '专辑', 'picUrl': 'http://p1.music.126.net/cover.jpg'}, **fields)


def media(identifier, **fields):
    row = {'id': identifier, 'code': 200, 'url': f'http://m8.music.126.net/{identifier}.mp3',
           'type': 'mp3', 'size': 12345, 'freeTrialInfo': None}
    return {**row, **fields}


class NetEasePublicSearchTests(unittest.TestCase):
    def setUp(self):
        patched = patch('player_netease.requests.Session')
        self.session = patched.start().return_value.__enter__.return_value
        self.addCleanup(patched.stop)

    def serve(self, catalog_rows, media_rows, probes=None):
        self.probes = []
        self.batch = []

        def get(url, **options):
            response = MagicMock()
            if url.endswith('/cloudsearch/pc'):
                response.json.return_value = {'code': 200, 'result': {'songs': catalog_rows}}
            elif url.endswith('/song/enhance/player/url'):
                self.batch = json.loads(options['params']['ids'])
                response.json.return_value = {'code': 200, 'data': media_rows}
            else:
                self.assertEqual(options['headers'], {'Range': 'bytes=0-15'})
                self.assertFalse(options['allow_redirects'])
                self.probes.append(url)
                status, ctype, prefix = (probes or {}).get(url, (206, 'audio/mpeg', b'ID3'))
                if isinstance(prefix, Exception):
                    raise prefix
                response.__enter__.return_value = response
                response.status_code = status
                response.headers = {'Content-Type': ctype}
                response.iter_content.return_value = iter([prefix])
            return response

        self.session.get.side_effect = get

    def test_joins_by_exact_id_and_keeps_restricted_results_after_playable_limit(self):
        self.serve([catalog(1, fee=1), catalog(2), catalog(3, artist='翻唱者'),
                    catalog(3), catalog(4, name='无关推荐'), catalog(5)],
                   [media(5, url=None, code=404), media(2, freeTrialInfo={'end': 30}),
                    media(42), media(3), media(1, url=None, code=-110)])
        recording, paid = search_public_netease('晴天', 1)
        self.assertEqual(self.batch, [1, 2, 3, 5])
        self.assertEqual(self.probes, ['https://m8.music.126.net/3.mp3'])
        self.assertTrue(recording.with_valid_download_url)
        self.assertEqual((recording.identifier, recording.singers, recording.duration), ('3', '翻唱者', '3:30'))
        self.assertEqual(recording.cover_url, 'https://p1.music.126.net/cover.jpg')
        self.assertEqual((paid.ext, paid.identifier, paid.download_url), ('catalog', '1', None))

    def test_trial_entries_have_no_stream_and_unknown_failures_are_omitted(self):
        self.serve([catalog(1), catalog(2), catalog(3, fee=4)],
                   [media(2, url=None), media(1, freeTrialInfo={}), media(3, url=None, fee=4)])
        results = list(search_public_netease('晴天', 5))
        self.assertEqual([(s.identifier, s.ext) for s in results], [('1', 'catalog'), ('3', 'catalog')])
        self.assertFalse(self.probes)

    def test_explicit_cover_search_prioritizes_matching_song_over_artist_names(self):
        self.serve([catalog(1, name='其他作品', artist='晴天', originCoverType=2),
                    catalog(2, originCoverType=1), catalog(3, name='晴天 (女声版)', originCoverType=2)],
                   [media(1), media(2), media(3)])
        found = list(search_public_netease('晴天 翻唱', 1))
        self.assertEqual([s.identifier for s in found], ['3'])
        self.assertEqual(self.batch, [1, 3])

    def test_rejects_invalid_audio_and_continues_when_one_probe_times_out(self):
        self.serve([catalog(i) for i in range(1, 7)],
                   [media(1, url='https://elsewhere.com/fake.mp3'), media(2), media(3), media(4),
                    media(5, url='https://music.126.net@localhost/ignore'), media(6)],
                   {'https://m8.music.126.net/2.mp3': (200, 'text/html', b'<html>'),
                    'https://m8.music.126.net/3.mp3': (200, 'audio/mpeg', b'not an mp3'),
                    'https://m8.music.126.net/4.mp3': (0, '', requests.Timeout())})
        self.assertEqual([s.identifier for s in search_public_netease('晴天', 4)], ['6'])
        self.assertEqual(len(self.probes), 4)

    def test_cancel_after_first_result_stops_remaining_probes(self):
        self.serve([catalog(1), catalog(2)], [media(2), media(1)])
        cancelled = threading.Event()
        songs = search_public_netease('晴天', 3, cancelled=cancelled)
        self.assertEqual(next(songs).identifier, '1')
        cancelled.set()
        self.assertEqual(list(songs), [])
        self.assertEqual(len(self.probes), 1)
