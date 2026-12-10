import unittest
from unittest.mock import Mock, patch

from flask import Flask

import discovery


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        self.resolve = Mock(return_value={'token': 'play-token'})
        app.register_blueprint(discovery.create_discovery(self.resolve))
        self.client = app.test_client()
        self.source = 'MiguMusicClient'
        self.url = '/api/discovery/' + self.source
        self.items = [{'title': 'Test playlist', 'url': 'https://example.org/playlist/1',
                       'cover': 'https://example.org/cover.jpg'}]
        self.fetch = Mock(return_value=self.items)
        self.cache = discovery.FeedCache()
        self.enter_patch('FETCHERS', {self.source: self.fetch})
        self.enter_patch('feeds', {self.source: self.cache})
        discovery._playlist_cache.cache_clear()
        self.addCleanup(discovery._playlist_cache.cache_clear)

    def enter_patch(self, attr, values):
        replacement = patch.dict(getattr(discovery, attr), values)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_guest_fetches_then_reuses_feed(self):
        expected = {'items': self.items, 'stale': False}
        self.assertEqual(self.client.get(self.url).json, expected)
        self.assertEqual(self.client.get(self.url).json, expected)
        self.fetch.assert_called_once()

    def test_partial_outage_uses_last_success_then_recovers(self):
        self.client.get(self.url)
        self.cache.updated -= discovery.FRESH_SECONDS + 1
        self.fetch.return_value = []
        with self.assertLogs(level='WARNING'):
            response = self.client.get(self.url)
        self.assertEqual(response.json, {'items': self.items, 'stale': True})
        self.cache.updated -= discovery.STALE_SECONDS
        self.assertEqual(self.client.get(self.url).status_code, 503)
        self.cache.retry_after = 0
        self.fetch.return_value = self.items
        self.assertFalse(self.client.get(self.url).json['stale'])

    def test_unknown_source(self):
        self.assertEqual(self.client.get('/api/discovery/unknown').status_code, 404)
        self.fetch.assert_not_called()

    def test_open_and_play_a_playlist(self):
        tracks = [{'id': '9', 'song_name': 'First'}, {'id': '2', 'song_name': 'Second'}]
        loader = Mock(return_value=tracks)
        self.enter_patch('TRACK_FETCHERS', {self.source: loader})
        url = self.url + '/42/tracks'
        self.assertEqual(self.client.get(url).json, {'items': tracks})
        self.resolve.assert_not_called()
        self.assertEqual(self.client.post(url + '/99/resolve').status_code, 404)
        self.resolve.assert_not_called()
        self.assertEqual(self.client.post(url + '/2/resolve').json, {'track': {'token': 'play-token'}})
        self.resolve.assert_called_once_with(self.source, tracks[1])
        loader.assert_called_once_with('42')

    def test_unavailable_track_and_empty_playlist(self):
        loader = Mock(return_value=[])
        self.enter_patch('TRACK_FETCHERS', {self.source: loader})
        self.assertEqual(self.client.get(self.url + '/42/tracks').json, {'items': []})
        loader.return_value = [{'id': '1'}, {'id': '2', 'web_playable': False}]
        self.assertEqual(self.client.post(self.url + '/43/tracks/2/resolve').status_code, 403)
        self.resolve.assert_not_called()
        self.resolve.return_value = None
        failed = self.client.post(self.url + '/43/tracks/1/resolve')
        self.assertEqual(failed.status_code, 502)
        self.assertIn('未获取到咪咕的可用播放地址', failed.json['error'])
