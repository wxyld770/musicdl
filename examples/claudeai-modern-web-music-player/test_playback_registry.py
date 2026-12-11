import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from unittest.mock import Mock, patch

import requests

from musicdl.modules.utils.data import SongInfo

import app as player
import player_sources
from playback_registry import TrackRegistry


def recording(identifier='123', title='Song'):
    return SongInfo(source='KuwoMusicClient', identifier=identifier, song_name=title,
                    singers='Artist', album='Album', ext='mp3', download_url='https://media.example/track.mp3')


class PlaybackRegistryTests(unittest.TestCase):
    def test_apple_saved_id_prefers_official_preview_and_keeps_catalog_link(self):
        item = dict(source_id='AppleMusicClient', identifier='695721392', song_name='Yellow',
                    singers='Coldplay', album='Parachutes', duration='4:29', cover_url='https://img.example/yellow.jpg')
        preview = SongInfo(source='AppleMusicClient', identifier='695721392', song_name='Yellow',
                           singers='Coldplay', album='Parachutes', duration='4:29', ext='m4a',
                           download_url='https://audio-ssl.itunes.apple.com/preview.m4a',
                           download_url_status={'ok': True, 'ctype': 'audio/x-m4p'},
                           raw_data={'catalog_url': 'https://music.apple.com/hk/album/yellow/695721212?i=695721392',
                                     'preview': True})
        with patch.object(player, 'search_embedded', return_value=(s for s in [preview])) as lookup:
            song = player.resolve_saved_track(item)
        lookup.assert_called_once_with('AppleMusicClient', 'Yellow Coldplay', '695721392', 1)
        self.assertEqual((song.ext, song.download_url, song.duration), ('m4a', preview.download_url, '4:29'))
        self.assertEqual(song.raw_data['catalog_url'], preview.raw_data['catalog_url'])

    def test_apple_catalog_fallback_stays_playable_when_lookup_has_no_preview(self):
        item = dict(source_id='AppleMusicClient', identifier='695721392', song_name='Yellow',
                    singers='Coldplay', album='Parachutes', duration='4:29')
        def empty_lookup(*args):
            return
            yield

        for failure in (empty_lookup, requests.RequestException('offline')):
            with self.subTest(failure=failure), \
                    patch.object(player, 'search_embedded', side_effect=failure), \
                    patch.object(player, 'REGISTRY', TrackRegistry()), player.app.test_client() as client:
                response = client.post('/api/playback/resolve', json={**item, 'failed_token': '0' * 16})
                self.assertEqual(response.status_code, 200)
                track = response.get_json()['track']
                self.assertEqual((track['ext'], track['catalog_url']), ('embed', 'https://music.apple.com/hk/song/695721392'))
                self.assertNotIn('embed_url', track)
                self.assertNotIn('preview', track)

    def test_unknown_search_token_keeps_verified_catalog_metadata(self):
        item = dict(source_id='AppleMusicClient', identifier='695721392', song_name='Client label',
                    singers='Client artist', album='Client album')
        song = SongInfo(source='AppleMusicClient', identifier='695721392', song_name='Yellow', singers='Coldplay', ext='m4a',
                        download_url='https://audio-ssl.itunes.apple.com/preview.m4a',
                        download_url_status={'ok': True, 'ctype': 'audio/x-m4p'})
        with patch.object(player, 'search_embedded', return_value=(s for s in [song])) as workers:
            self.assertEqual(player.resolve_saved_track(item, trusted_metadata=False).song_name, 'Yellow')
            workers.assert_called_once_with('AppleMusicClient', 'Client label Client artist', '695721392', 1)

    def test_exact_keys_expire_and_evict_consistently(self):
        clock = Mock(return_value=100)
        registry = TrackRegistry(limit=2, reuse_ttl=3, token_ttl=10, clock=clock)
        one = registry.add(recording(), 'a')
        self.assertEqual(registry.add(recording(), 'a'), one)
        other = registry.add(recording(), 'b')
        self.assertNotEqual(other, one)
        self.assertEqual(registry.resolve('a', '123', self.fail)[0], one)
        clock.return_value = 104
        refreshed = registry.resolve('a', '123', recording)[0]
        self.assertNotEqual(refreshed, one)
        self.assertIsNone(registry.get(other))
        self.assertIsNotNone(registry.get(one))
        registry.invalidate(one)
        self.assertEqual(registry.resolve('a', '123', self.fail, failed_token=one)[0], refreshed)
        clock.return_value = 115
        self.assertIsNone(registry.get(refreshed))
        self.assertNotEqual(registry.resolve('a', '123', recording)[0], refreshed)

    def test_failing_resolve_can_be_retried(self):
        registry = TrackRegistry()
        self.assertIsNone(registry.resolve('a', '123', lambda: None))
        with self.assertRaises(RuntimeError):
            registry.resolve('a', '123', Mock(side_effect=RuntimeError))
        self.assertTrue(registry.resolve('a', '123', recording)[0])
        self.assertNotEqual(registry.add(recording(None), 'a'), registry.add(recording(None), 'a'))

    def test_concurrent_resolves_and_late_failure_share_one_replacement(self):
        registry = TrackRegistry()
        old = registry.add(recording(), 'a')
        entered, release = threading.Event(), threading.Event()
        def load():
            entered.set()
            self.assertTrue(release.wait(3))
            return recording()
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(registry.resolve, 'a', '123', load, failed_token=old)
            self.assertTrue(entered.wait(3))
            with self.assertRaises(player_sources.PrefetchBusy):
                registry.resolve('a', '123', self.fail, prefetch=True)
            two = pool.submit(registry.resolve, 'a', '123', self.fail, failed_token=old)
            release.set()
            renewed = one.result(3)[0]
            self.assertNotEqual(renewed, old)
            self.assertEqual(two.result(3)[0], renewed)
        self.assertEqual(registry.resolve('a', '123', self.fail, failed_token=old)[0], renewed)

    def test_prefetch_immediately_yields_and_releases_partial_reservations(self):
        with ExitStack() as stack:
            for _ in range(player_sources.MAX_SEARCH_SOURCES):
                stack.enter_context(player_sources._search_slots)
            with self.assertRaises(player_sources.PrefetchBusy):
                next(player_sources.source_results('KuwoMusicClient', 'Song', prefetch=True))
            self.assertTrue(player_sources._prefetch_slot.acquire(blocking=False))
            player_sources._prefetch_slot.release()
            self.assertTrue(player_sources._slots.acquire(blocking=False))
            player_sources._slots.release()

    def test_public_recovery_reuses_a_newer_token_and_excludes_untrusted_metadata(self):
        registry = TrackRegistry()
        with patch.object(player, 'REGISTRY', registry), player.app.test_client() as client:
            old = registry.add(recording(), 'KuwoMusicClient')
            upstream = Mock(status_code=403, headers={})
            with patch.object(player.requests, 'get', return_value=upstream):
                self.assertEqual(client.get('/api/stream/' + old).status_code, 410)
                upstream.close.assert_called_once()
            body = dict(source_id='KuwoMusicClient', identifier='123', song_name='Song', singers='Artist',
                        album='Album', failed_token=old, cover_url='https://evil.example')
            with patch.object(player, 'resolve_saved_track', return_value=recording()) as resolve:
                fresh = client.post('/api/playback/resolve', json=body).json['track']
                duplicate = client.post('/api/playback/resolve', json=body).json['track']
                self.assertNotEqual(fresh['token'], old)
                self.assertEqual(fresh['token'], duplicate['token'])
                resolve.assert_called_once()
                self.assertNotIn('cover_url', resolve.call_args.args[0])
                self.assertFalse(resolve.call_args.kwargs['trusted_metadata'])
                playlist = player.resolve_playlist_track('KuwoMusicClient', {**body, 'id': '123'})
                self.assertEqual(playlist['token'], fresh['token'])
            body['identifier'] = 'https://untrusted.example/audio'
            self.assertEqual(client.post('/api/playback/resolve', json=body).status_code, 400)

    def test_stream_checks_actual_kuwo_response_before_playback(self):
        prefix = b'x' * player.NOTICE_PREFIX_BYTES
        registry = TrackRegistry()
        with patch.object(player, 'REGISTRY', registry), player.app.test_client() as client:
            for notice in (True, False):
                with self.subTest(notice=notice):
                    token = registry.add(recording(), 'KuwoMusicClient')
                    body = prefix + b'rest'
                    upstream = Mock(status_code=206, headers={'Content-Range': f'bytes 0-{len(body)-1}/{len(body)}'})
                    upstream.iter_content.return_value = iter([prefix[:100], prefix[100:], b'rest'])
                    with patch.object(player.requests, 'get', return_value=upstream) as get, \
                            patch.object(player, 'is_kuwo_notice', return_value=notice) as check:
                        response = client.get('/api/stream/' + token, headers={'Range': 'bytes=0-'}, buffered=True)
                    get.assert_called_once()
                    check.assert_called_once_with(prefix)
                    upstream.close.assert_called_once()
                    if notice:
                        self.assertEqual(response.status_code, 410)
                        self.assertIsNone(registry.get(token))
                        self.assertNotIn(prefix, response.data)
                    else:
                        self.assertEqual(response.status_code, 206)
                        self.assertEqual(response.data, body)
                        self.assertEqual(response.headers['Content-Range'], upstream.headers['Content-Range'])
