import json
import unittest
from unittest.mock import patch

from app import app, TrackRegistry, resolve_playlist_track
from discovery import FETCHERS
from player_embeds import search_embedded


class PlayerIntegrationTests(unittest.TestCase):
    def test_sources_default_to_all_and_only_fetchable_home_feeds_are_advertised(self):
        sources = app.test_client().get('/api/sources').get_json()
        self.assertGreaterEqual(len(sources), 20)
        self.assertTrue(all(s['default'] for s in sources))
        self.assertEqual({s['id'] for s in sources if s['discovery']}, set(FETCHERS))

    def test_streetvoice_playlist_resolves_exact_track_and_rejects_non_numeric_ids(self):
        source = 'StreetVoiceMusicClient'
        song = next(search_embedded(source, 'Indiepop', '578803', 1))
        with patch('app.resolve_saved_track', return_value=song):
            payload = resolve_playlist_track(source, {'id': '578803'})
        self.assertEqual(payload['embed_url'], 'https://streetvoice.com/music/embed/?id=578803&s=s')
        self.assertEqual(list(search_embedded(source, '', '/bad', 1)), [])

    @patch('player_embeds.requests.get')
    def test_youtube_search_reads_public_video_metadata(self, fetch):
        video = {'videoId': 'yKNxeF4KMsY', 'title': {'runs': [{'text': 'Yellow'}]},
                 'ownerText': {'runs': [{'text': 'Coldplay'}]}}
        section = {'itemSectionRenderer': {'contents': [{'videoRenderer': video}]}}
        primary = {'sectionListRenderer': {'contents': [section]}}
        initial = {'contents': {'twoColumnSearchResultsRenderer': {'primaryContents': primary}}}
        fetch.return_value.content = ('<script>var ytInitialData = ' + json.dumps(initial) + ';</script>').encode()
        found = list(search_embedded('YouTubeMusicClient', 'Coldplay Yellow', None, 2))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].raw_data['embed_url'], 'https://www.youtube-nocookie.com/embed/yKNxeF4KMsY')
        self.assertEqual(found[0].singers, 'Coldplay')

    def test_playback_cache_keeps_recently_used_tokens(self):
        registry = TrackRegistry(limit=2)
        source = 'StreetVoiceMusicClient'
        songs = [next(search_embedded(source, 'Song', identifier, 1)) for identifier in ('42', '43', '44')]
        recent, old = registry.add(songs[0], source), registry.add(songs[1], source)
        registry.get(recent)
        registry.add(songs[2], source)
        self.assertIsNotNone(registry.get(recent))
        self.assertIsNone(registry.get(old))
