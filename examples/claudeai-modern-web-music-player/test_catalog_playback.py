import unittest
from unittest.mock import Mock

from player_sources import _resolve_catalog_id


class CatalogPlaybackTests(unittest.TestCase):
    def test_resolves_one_recording_with_existing_metadata(self):
        client = Mock()
        client._parsewithofficialapiv1.return_value = Mock(with_valid_download_url=True, identifier=123)
        item = {'song_name': 'Song', 'singers': 'Artist', 'album': 'Album', 'duration': '03:17'}
        self.assertIsNotNone(_resolve_catalog_id(client, 'NeteaseMusicClient', '123', item))
        row = client._parsewithofficialapiv1.call_args.args[0]
        self.assertEqual((row['id'], row['name'], row['dt']), (123, 'Song', 197000))
        self.assertIsNotNone(_resolve_catalog_id(client, 'KuwoMusicClient', '123', item))
        row = client._parsewithofficialapiv1.call_args.args[0]
        self.assertEqual((row['musicrid'], row['artist'], row['duration']), ('123', 'Artist', 197))

    def test_invalid_mismatched_and_unplayable_tracks(self):
        client = Mock()
        self.assertIsNone(_resolve_catalog_id(client, 'KuwoMusicClient', '1/2', None))
        client._parsewithofficialapiv1.assert_not_called()
        client._parsewithofficialapiv1.return_value = Mock(with_valid_download_url=True, identifier='other')
        self.assertIsNone(_resolve_catalog_id(client, 'QQMusicClient', 'Ab3', {}))
        self.assertEqual(client._parsewithofficialapiv1.call_args.args[0], {'mid': 'Ab3'})
        client._parsewithofficialapiv1.return_value = Mock(with_valid_download_url=False, identifier='Ab3')
        self.assertIsNone(_resolve_catalog_id(client, 'QQMusicClient', 'Ab3', {}))
