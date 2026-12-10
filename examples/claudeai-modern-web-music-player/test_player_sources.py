"""Regression tests for bounded searches and replaying a saved embedded track."""

import hashlib
import multiprocessing
import os
import time
import unittest
from contextlib import ExitStack, closing
from unittest.mock import Mock, patch

import player_sources
from app import REGISTRY, app, resolve_saved_track
from musicdl.modules.utils.data import SongInfo


def stalled_worker(connection, source, keyword, identifier):
    connection.send(('track', os.getpid()))
    time.sleep(60)


class PlayerSourceTests(unittest.TestCase):
    def test_search_results_require_a_usable_audio_probe(self):
        playable = SongInfo(ext='mp3', download_url='https://audio.example/track.mp3',
                            download_url_status={'ok': True})
        failed = SongInfo(ext='mp3', download_url='https://audio.example/track.mp3',
                          download_url_status={'ok': False})
        unknown = SongInfo(ext='mp3', download_url='https://audio.example/track.mp3')
        self.assertTrue(player_sources.is_web_playable(playable))
        self.assertFalse(player_sources.is_web_playable(failed))
        self.assertFalse(player_sources.is_web_playable(unknown))
        playable.download_url_status.update(ctype='text/html; charset=UTF-8')
        self.assertFalse(player_sources.is_web_playable(playable))

    def test_kuwo_messages_are_filtered_in_search_and_catalog_playback(self):
        source = 'KuwoMusicClient'
        notice = b'provider message'.ljust(1024, b' ')
        song = SongInfo(source=source, ext='mp3', file_size_bytes=16009,
                        download_url='https://audio.example/test.mp3', download_url_status={'ok': True})
        client = Mock(default_download_headers={'Referer': 'https://www.kuwo.cn/'}, default_download_cookies={})
        client._constructsearchurls.return_value = ['https://search.example/']
        client._search.side_effect = lambda **kwargs: kwargs['song_infos'].append(song)
        with patch.object(player_sources, '_build_client', return_value=client), \
             patch.object(player_sources, '_resolve_catalog_id', return_value=song), \
             patch.object(player_sources, '_KUWO_NOTICE_HASHES', {hashlib.sha256(notice).hexdigest()}), \
             patch.object(player_sources.requests, 'get') as fetch:
            response = fetch.return_value.__enter__.return_value
            response.status_code = 206
            # The server can break a response into chunks smaller than 1 KiB.
            response.iter_content.side_effect = lambda **kwargs: iter([notice[:12], notice[12:]])
            for identifier in (None, '123'):
                connection = Mock()
                player_sources._search_source(connection, source, 'Song', identifier)
                connection.send.assert_called_once_with(('done', None))
            self.assertEqual(fetch.call_count, 2)
            for args in fetch.call_args_list:
                self.assertEqual(args.kwargs['headers'], {'Referer': 'https://www.kuwo.cn/', 'Range': 'bytes=0-1023'})
            response.iter_content.side_effect = lambda **kwargs: iter([b'x' * 1024])
            self.assertTrue(player_sources.is_web_playable(song))
            song.file_size_bytes = 4000000
            self.assertTrue(player_sources.is_web_playable(song))
            self.assertEqual(fetch.call_count, 3)

    def test_embed_search_skips_audio_validation(self):
        song = SongInfo(identifier='123', song_name='Track', ext='embed')
        connection = Mock()
        with patch('player_embeds.search_embedded', return_value=[song]), \
             patch.object(player_sources.requests, 'get') as fetch:
            player_sources._search_source(connection, 'AppleMusicClient', 'Track', None)
            fetch.assert_not_called()
        self.assertEqual([c.args[0] for c in connection.send.call_args_list], [('track', song), ('done', None)])

    def test_search_order_starts_with_domestic_catalogs(self):
        self.assertEqual(
            player_sources.SEARCH_SOURCE_ORDER[:5],
            ['KuwoMusicClient', 'MiguMusicClient', 'QQMusicClient',
             'NeteaseMusicClient', 'KugouMusicClient'],
        )
        domestic = set(player_sources.DOMESTIC_SEARCH_ORDER)
        first_foreign = next(source for source in player_sources.SEARCH_SOURCE_ORDER
                             if source not in domestic)
        self.assertTrue(first_foreign in {'AppleMusicClient', 'YouTubeMusicClient'})

    def test_ximalaya_uses_audio_from_public_search_results(self):
        client = player_sources._build_client('XimalayaMusicClient')
        public_url = 'https://audio.example.test/free.mp3'
        track = {'id': '42', 'title': 'Story', 'play_path_64': public_url, 'is_paid': False}
        docs = [dict(track, id='1', is_paid=True), dict(track, id='2', isNoCopyright=True),
                dict(track, id='3', play_path_64=''), track]
        audio = dict(ok=True, ext='mp3', download_url=public_url, file_size_bytes=1024, file_size='1 KB')
        with patch.object(client, 'get') as fetch, patch.object(client.audio_link_tester, 'test', return_value=audio) as probe:
            songs = client._parsebytrack({'docs': docs}, [], {}, player_sources._QuietProgress())
            self.assertEqual([(s.identifier, s.song_name) for s in songs], [('42', 'Story')])
            fetch.assert_not_called()
            probe.assert_called_once_with(url=public_url, request_overrides={}, renew_session=True)

    def test_deadline_and_early_close_reap_sources(self):
        with patch.object(player_sources, '_search_source', stalled_worker):
            for early_close in (True, False):
                with self.subTest(early_close=early_close):
                    # Use a fresh deadline for the timeout case including interpreter startup.
                    with patch.object(player_sources, 'PER_SOURCE_TIMEOUT', 5):
                        songs = player_sources.source_results('MiguMusicClient', '夜曲')
                        pid = next(songs)
                        if early_close:
                            songs.close()
                        else:
                            with self.assertRaises(TimeoutError):
                                next(songs)
                        self.assertNotIn(pid, [p.pid for p in multiprocessing.active_children()])
                        self.assertTrue(player_sources._slots.acquire(blocking=False))
                        player_sources._slots.release()

    def test_searches_leave_capacity_for_a_playback_request(self):
        with patch.object(player_sources, '_search_source', stalled_worker), ExitStack() as stack:
            for _ in range(player_sources.MAX_SEARCH_SOURCES):
                search = stack.enter_context(closing(player_sources.source_results('KuwoMusicClient', 'samples')))
                self.assertGreater(next(search), 0)
            self.assertFalse(player_sources._search_slots.acquire(blocking=False))
            play = stack.enter_context(closing(player_sources.source_results('KuwoMusicClient', 'play', foreground=True)))
            self.assertGreater(next(play), 0)
            self.assertFalse(player_sources._slots.acquire(blocking=False))

    def test_embedded_tracks_use_only_the_provider_player(self):
        song = SongInfo(identifier='123', song_name='Track', ext='embed')
        token = REGISTRY.add(song, 'AppleMusicClient')
        with app.test_client() as client, patch('app.threading.Thread') as background, patch('app.requests.get') as fetch:
            self.assertEqual(client.get(f'/api/stream/{token}').status_code, 409)
            self.assertEqual(client.post('/api/download', json={'token': token}).status_code, 409)
            background.assert_not_called()
            fetch.assert_not_called()

    def test_legacy_favorite_with_no_id_uses_foreground_slot(self):
        saved = dict(source_id='KuwoMusicClient', identifier='', song_name='Song', singers='Artist', album='Album')
        song = SongInfo(song_name='Song', singers='Artist', album='Album')
        with patch('app.source_results', return_value=(x for x in [song])) as source:
            self.assertIs(resolve_saved_track(saved), song)
            source.assert_called_once_with('KuwoMusicClient', 'Song Artist', identifier='', foreground=True)

    def test_favorite_embed_keeps_metadata(self):
        saved = dict(source_id='YouTubeMusicClient', identifier='ABCDEFGHIJK',
                     song_name='Song', singers='Artist', album='Album', duration='3:01')
        with patch('app.source_results') as workers:
            restored = resolve_saved_track(saved)
            workers.assert_not_called()
        self.assertEqual((restored.song_name, restored.singers, restored.album, restored.duration),
                         ('Song', 'Artist', 'Album', '3:01'))
