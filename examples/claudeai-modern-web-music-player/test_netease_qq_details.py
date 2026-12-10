import json
import unittest
from unittest.mock import Mock, patch

from discovery_netease_qq import fetch_netease_tracks, fetch_qq_tracks


def reply(data):
    response = Mock()
    response.json.return_value = data
    return response


class PlaylistTrackTests(unittest.TestCase):
    @patch('discovery_netease_qq.requests.Session')
    def test_netease_preserves_playlist_order_across_metadata_batches(self, start_session):
        session = start_session.return_value.__enter__.return_value
        ids = list(range(1, 103))
        first = dict(id=1, name='First', ar=[{'name': 'Artist'}], al={'name': 'Album'}, dt=70000)

        def get(url, params, timeout):
            if 'playlist/detail' in url:
                return reply({'code': 200, 'playlist': {'tracks': [first], 'trackIds': [{'id': i} for i in ids]}})
            batch = json.loads(params['ids'])
            self.assertLessEqual(len(batch), 100)
            return reply({'code': 200, 'songs': [
                {'id': i, 'name': str(i), 'artists': [{'name': 'Artist'}], 'album': {'name': 'Album'},
                 'duration': 70000} for i in reversed(batch)
            ]})

        session.get.side_effect = get
        rows = fetch_netease_tracks('123')
        self.assertEqual([row['id'] for row in rows], list(map(str, ids)))
        self.assertEqual([row['duration'] for row in rows], ['1:10'] * len(ids))
        self.assertEqual(session.get.call_count, 3)

    @patch('discovery_netease_qq.requests.Session')
    def test_qq_pages_return_search_mids_in_order(self, start_session):
        session = start_session.return_value.__enter__.return_value
        offsets = []

        def get(url, params, timeout):
            page = json.loads(params['data'])['playlist']['param']
            offset = page['song_begin']
            offsets.append(offset)
            end = min(115, offset + page['song_num'])
            songs = [{'mid': f'Track{i}', 'id': i, 'name': str(i)} for i in range(offset, end)]
            return reply({'code': 0, 'playlist': {'code': 0, 'data': {
                'code': 0, 'dirinfo': {'id': 123}, 'total_song_num': 115,
                'hasmore': end < 115, 'songlist': songs,
            }}})

        session.get.side_effect = get
        rows = fetch_qq_tracks('123')
        self.assertEqual(offsets, [0, 100])
        self.assertEqual([row['id'] for row in rows], [f'Track{i}' for i in range(115)])


if __name__ == '__main__':
    unittest.main()
