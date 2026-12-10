"""Offline fixtures from StreetVoice's public playlist markup."""
import unittest
from unittest.mock import Mock, patch

from flask import Flask

import discovery
import discovery_streetvoice as street


def page(html):
    return Mock(content=html.encode())


def song_page(song_id, more_html='', playable=True):
    button = f'<button class="js-playlist" data-id="{song_id}"></button>' if playable else ''
    return page(f"""
        <div id="item_box_list_1"><ul class="list-group-song"><li class="work-item">
          {button}<div class="work-item-info"><h4><a href="/artist/songs/{song_id}/">
          Song {song_id}</a></h4><h5>Artist</h5></div>
        </li></ul></div>{more_html}""")


class StreetVoicePlaylistTests(unittest.TestCase):
    def test_cards_use_owner_and_official_number(self):
        body = page("""
            <div class="work-item"><h3><a href="/author/playlists/12/">An album</a></h3>
            <div class="cover-block"><img src="https://akstatic.streetvoice.com/a.jpg"></div></div>
            <div class="work-item"><h3><a href="https://example.org/a/playlists/7/">Other</a></h3></div>""")
        with patch.object(street.requests, 'get', return_value=body):
            self.assertEqual(street.fetch_streetvoice(), [{
                'id': 'author:12', 'title': 'An album', 'url': 'https://streetvoice.com/author/playlists/12/',
                'cover': 'https://akstatic.streetvoice.com/a.jpg'}])

    def test_tracks_follow_only_song_pages_and_preserve_ids(self):
        next_page = '<div hx-select="#item_box_list_1 .item_box" hx-get="/author/playlists/12/?page=2"></div>'
        comments = '<div hx-select="#comment-block-wrapper .item_box" hx-get="/author/playlists/12/?page=3"></div>'
        with patch.object(street.requests, 'Session') as factory:
            get = factory.return_value.__enter__.return_value.get
            get.side_effect = [song_page('204', next_page), song_page('102', comments, playable=False)]
            tracks = street.fetch_streetvoice_tracks('author:12')
        self.assertEqual([t['id'] for t in tracks], ['204', '102'])
        self.assertEqual([t['web_playable'] for t in tracks], [True, False])
        self.assertEqual([c.kwargs['params']['page'] for c in get.call_args_list], [1, 2])

    def test_detail_route_validates_compound_id(self):
        app = Flask(__name__)
        app.register_blueprint(discovery.create_discovery(Mock()))
        discovery._playlist_cache.cache_clear()
        with patch.dict(discovery.TRACK_FETCHERS, {'StreetVoiceMusicClient': Mock(return_value=[])}):
            client = app.test_client()
            url = '/api/discovery/StreetVoiceMusicClient/'
            self.assertEqual(client.get(url + 'author%3A12/tracks').status_code, 200)
            self.assertEqual(client.get(url + '12/tracks').status_code, 404)
            self.assertEqual(client.get(url + '..%3A12/tracks').status_code, 404)


if __name__ == '__main__':
    unittest.main()
