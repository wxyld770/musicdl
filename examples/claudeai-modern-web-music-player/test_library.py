"""Offline regression tests for the web player's accounts and personal library."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask

from accounts import init_accounts
from library_store import init_library


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / 'player.sqlite3'
        self.song = SimpleNamespace(identifier='song-123', song_name='Night', singers='Echo',
                                    album='Moon', ext='mp3', duration='3:24', file_size='4 MB',
                                    lossless=False)
        self.app = self.make_app()
        self.owner = self.app.test_client()
        self.credentials = {'username': 'Owner', 'password': 'owner-test-password'}

    def make_app(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, MUSICDL_DB=self.db_path)
        init_accounts(app)
        source = 'TestMusicClient'
        registry = Mock()
        registry.get.return_value = {'song_info': self.song, 'source': source}
        registry.add.return_value = 'resolved-token'
        labels = {source: {'short': 'Test', 'label': 'Test Music'}}
        self.resolve = Mock(return_value=self.song)

        def payload(song, token, source=None):
            return {**vars(song), 'token': token}

        init_library(app, registry, payload, labels, self.resolve)
        return app

    def register_owner(self):
        response = self.owner.post('/api/auth/register', json=self.credentials)
        self.assertEqual(response.status_code, 201)
        return response.json['user']

    def create_playlist(self, client, name):
        response = client.post('/api/playlists', json={'name': name})
        self.assertEqual(response.status_code, 201)
        return '/api/playlists/' + str(response.json['item']['id'])

    def test_guest(self):
        self.assertEqual(self.owner.get('/api/auth/me').json, {'user': None})
        for method, path in [
            ('GET', '/api/favorites'), ('POST', '/api/favorites'), ('DELETE', '/api/favorites/1'),
            ('GET', '/api/playlists'), ('POST', '/api/playlists'), ('GET', '/api/playlists/1'),
            ('DELETE', '/api/playlists/1'), ('POST', '/api/playlists/1/tracks'),
            ('DELETE', '/api/playlists/1/tracks/1'), ('POST', '/api/library/tracks/1/resolve'),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.owner.open(path, method=method).status_code, 401)

    def test_saved_track_without_playback_url_names_the_source(self):
        self.register_owner()
        item = self.owner.post('/api/favorites', json={'token': 'search-token'}).json['item']
        self.resolve.return_value = None
        failed = self.owner.post(f"/api/library/tracks/{item['id']}/resolve")
        self.assertEqual(failed.status_code, 502)
        self.assertIn('未获取到Test Music的可用播放地址', failed.json['error'])

    def test_accounts_have_separate_libraries(self):
        self.register_owner()
        first = self.create_playlist(self.owner, 'Shared name')
        track = self.owner.post('/api/favorites', json={'token': 'search-token'}).json['item']
        self.owner.post(first + '/tracks', json={'track_id': track['id']})
        other = self.app.test_client()
        self.assertEqual(other.post('/api/auth/register',
                                    json={'username': 'Other', 'password': 'other-test-password'}).status_code, 201)
        self.assertEqual(other.get('/api/playlists').json['items'], [])
        self.assertEqual(other.get('/api/favorites').json['items'], [])
        second = self.create_playlist(other, 'Shared name')
        for method, path, body in [
            ('GET', first, None), ('DELETE', first, None),
            ('POST', first + '/tracks', {'token': 'search-token'}),
            ('DELETE', f"{first}/tracks/{track['id']}", None),
            ('POST', second + '/tracks', {'track_id': track['id']}),
            ('POST', '/api/favorites', {'track_id': track['id']}),
            ('DELETE', f"/api/favorites/{track['id']}", None),
            ('POST', f"/api/library/tracks/{track['id']}/resolve", None),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(other.open(path, method=method, json=body).status_code, 404)
        self.resolve.assert_not_called()
        self.assertEqual(self.owner.get(first).json['tracks'], [track])
        self.assertEqual(self.owner.get('/api/favorites').json['items'], [track])

    def test_membership_is_independent_and_idempotent(self):
        self.register_owner()
        first = self.create_playlist(self.owner, 'First')
        second = self.create_playlist(self.owner, 'Second')
        track = self.owner.post('/api/favorites', json={'token': 'search-token'}).json['item']
        for _ in range(2):
            self.owner.post('/api/favorites', json={'token': 'refreshed-search-token'})
            self.owner.post(first + '/tracks', json={'token': 'refreshed-search-token'})
            self.owner.post(second + '/tracks', json={'track_id': track['id']})
        self.assertEqual(self.owner.get('/api/favorites').json['items'], [track])
        for path in (first, second):
            self.assertEqual(self.owner.get(path).json['tracks'], [track])
        self.owner.delete(f"{first}/tracks/{track['id']}")
        self.assertEqual(self.owner.get(first).json['tracks'], [])
        self.assertEqual(self.owner.get('/api/favorites').json['items'], [track])
        self.owner.delete(f"/api/favorites/{track['id']}")
        self.assertEqual(self.owner.get('/api/favorites').json['items'], [])
        self.assertEqual(self.owner.get(second).json['tracks'], [track])
        self.owner.delete(second)
        self.assertEqual(self.owner.get(second).status_code, 404)
        self.assertEqual(self.owner.post(f"/api/library/tracks/{track['id']}/resolve").status_code, 404)

    def test_reopen_database_and_log_in(self):
        user = self.register_owner()
        self.assertEqual(self.owner.get('/api/auth/me').json['user'], user)
        playlist = self.create_playlist(self.owner, 'Keep me')
        track = self.owner.post(playlist + '/tracks', json={'token': 'old-token'}).json['item']
        self.assertEqual(self.owner.post('/api/auth/logout').json, {'user': None})
        self.assertEqual(self.owner.get(playlist).status_code, 401)

        client = self.make_app().test_client()
        invalid_password = {**self.credentials, 'password': 'wrong-password'}
        self.assertEqual(client.post('/api/auth/login', json=invalid_password).status_code, 401)
        self.assertEqual(client.post('/api/auth/login', json=self.credentials).json['user'], user)
        self.assertEqual(client.get(playlist).json['tracks'], [track])
        response = client.post(f"/api/library/tracks/{track['id']}/resolve")
        self.assertEqual(response.json['track']['token'], 'resolved-token')
        self.resolve.assert_called_once_with(track)


if __name__ == '__main__':
    unittest.main()
