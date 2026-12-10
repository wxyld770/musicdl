import unittest
from unittest.mock import patch

from discovery_apple import CHART_FEED, STOREFRONT_ID, fetch_apple, fetch_apple_tracks


class AppleChartTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('discovery_apple._cached_tracks', []))
        self.enterContext(patch('discovery_apple._expires_at', 0))

    @patch('discovery_apple.requests.get')
    def test_chart_keeps_official_song_ids_and_rank_order(self, get):
        rows = [
            {'kind': 'songs', 'id': '22', 'name': 'First', 'artistName': 'Singer',
             'artworkUrl100': 'https://is1-ssl.mzstatic.com/image/thumb/cover.jpg'},
            {'kind': 'albums', 'id': '11', 'name': 'Album'},
            {'kind': 'songs', 'id': '3', 'name': 'Second'},
        ]
        get.return_value.json.return_value = {'feed': {'results': rows}}
        card, = fetch_apple()
        self.assertEqual((card['id'], card['cover']), (STOREFRONT_ID, rows[0]['artworkUrl100']))
        songs = fetch_apple_tracks(card['id'])
        get.assert_called_once_with(CHART_FEED, timeout=(3, 12))
        self.assertEqual([song['id'] for song in songs], ['22', '3'])
        self.assertEqual(songs[0]['singers'], 'Singer')

    @patch('discovery_apple.requests.get')
    def test_expired_chart_refreshes_for_card_and_detail(self, get):
        def rows(name):
            return {'feed': {'results': [{'kind': 'songs', 'id': '22', 'name': name}]}}
        get.return_value.json.side_effect = [rows('Earlier'), rows('Updated')]
        with patch('discovery_apple.monotonic', return_value=1):
            fetch_apple()
        with patch('discovery_apple.monotonic', return_value=901):
            self.assertEqual(fetch_apple_tracks(STOREFRONT_ID)[0]['song_name'], 'Updated')
            fetch_apple()
        self.assertEqual(get.call_count, 2)

    @patch('discovery_apple.requests.get')
    def test_missing_chart_and_empty_feed(self, get):
        self.assertEqual(fetch_apple_tracks('999'), [])
        get.assert_not_called()
        get.return_value.json.return_value = {'feed': {'results': []}}
        with self.assertRaises(ValueError):
            fetch_apple()
