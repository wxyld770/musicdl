import os
import unittest
from unittest.mock import MagicMock, patch

from douyin_search import IFRAME_API, INDEX_API, PLAYER_URL, has_search_index, is_douyin_reference, search_douyin


LIVE = '7281291407690632504'
COVER = '7107178681881218304'
OTHER = '7199999999999999999'


def reply(data):
    response = MagicMock()
    response.json.return_value = data
    return response


def public(video_id, title='作品标题'):
    return reply({'err_no': 0, 'data': {'video_title': title,
                 'iframe_code': f'<iframe src="{PLAYER_URL}?vid={video_id}&amp;autoplay=0"></iframe>'}})


class DouyinSearchTests(unittest.TestCase):
    @patch('douyin_search._index_key', return_value='')
    @patch('douyin_search.requests.get')
    def test_search_versions_and_limit(self, get, _key):
        get.side_effect = lambda url, params, timeout: public(params['video_id'])
        songs = list(search_douyin('七里香', limit=2))
        self.assertEqual([s.identifier for s in songs], [LIVE, COVER])
        self.assertEqual([s.album for s in songs], ['七里香 · 原唱现场', '七里香 · 热门翻唱'])
        self.assertEqual(songs[0].singers, '周杰伦')
        self.assertNotEqual(songs[1].singers, '周杰伦')
        self.assertEqual(next(search_douyin('七里香翻唱')).identifier, COVER)
        for query in ('周杰伦 七里香 翻唱', '七里香周杰伦翻唱', '周杰伦《七里香》热门翻唱'):
            self.assertEqual(next(search_douyin(query)).identifier, COVER)
        popular, = search_douyin('七里香热门翻唱')
        self.assertEqual(popular.identifier, COVER)
        self.assertEqual(list(search_douyin('不存在的歌曲')), [])
        self.assertTrue(all(call.args == (IFRAME_API,) for call in get.call_args_list))

    @patch('douyin_search.requests.get')
    def test_share_forms_resolve_exact_video(self, get):
        get.return_value = public(OTHER, '抖音实际标题')
        for reference in (OTHER, f'https://www.douyin.com/video/{OTHER}',
                          f'https://www.iesdouyin.com/share/video/{OTHER}/?region=CN',
                          f'打开抖音 https://www.douyin.com/user/abc?modal_id={OTHER} 看看'):
            self.assertTrue(is_douyin_reference(reference))
            song, = search_douyin(reference)
            self.assertEqual(song.song_name, '抖音实际标题')
            self.assertEqual(song.raw_data['embed_url'], f'{PLAYER_URL}?vid={OTHER}&autoplay=0')
        self.assertEqual(next(search_douyin('本地收藏显示名', identifier=OTHER)).identifier, OTHER)
        self.assertFalse(is_douyin_reference(f'https://www.douyin.com.example/video/{OTHER}'))
        self.assertFalse(is_douyin_reference(f'https://user@www.douyin.com/video/{OTHER}'))
        self.assertEqual(list(search_douyin('歌名', identifier='bad')), [])
        self.assertEqual(get.call_count, 5)

    @patch('douyin_search.requests.get')
    def test_short_share_redirect(self, get):
        short = 'https://v.douyin.com/iabcd123/'
        response = MagicMock()
        response.__enter__.return_value = response
        response.is_redirect = True
        for location, allowed in ((f'https://www.douyin.com/video/{OTHER}', True),
                                  (f'https://example.com/video/{OTHER}', False),
                                  ('http://127.0.0.1/', False)):
            response.headers = {'Location': location}
            get.side_effect = [response, public(OTHER)]
            songs = list(search_douyin('来看看 ' + short))
            self.assertEqual(len(songs), int(allowed))
            self.assertEqual(get.call_args_list[0].args, (short,))
            self.assertFalse(get.call_args_list[0].kwargs['allow_redirects'])
            self.assertEqual(get.call_count, 2 if allowed else 1)
            get.reset_mock()

    @patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': 'test-key'})
    @patch('douyin_search.requests.get')
    def test_index_deduplicates_and_validates_public_players(self, get):
        ids = [LIVE, LIVE, COVER, OTHER]
        index = reply({'web': {'results': [{'url': f'https://www.douyin.com/video/{i}'} for i in ids]}})
        get.side_effect = [
            index, reply({'err_no': 28003004}),
            reply({'err_no': 0, 'data': {'iframe_code': '<iframe src="https://other.example"></iframe>'}}),
            public(OTHER),
        ]
        songs = list(search_douyin('来自索引的作品', limit=3))
        self.assertEqual([s.identifier for s in songs], [OTHER])
        self.assertEqual(get.call_args_list[0].args, (INDEX_API,))
        self.assertEqual(get.call_args_list[0].kwargs['headers']['X-Subscription-Token'], 'test-key')
        self.assertEqual([c.kwargs['params']['video_id'] for c in get.call_args_list[1:]],
                         [LIVE, COVER, OTHER])

    @patch('douyin_search.requests.get')
    def test_resolver_failure_is_reported(self, get):
        get.return_value = reply({'err_no': 28001007})
        with self.assertRaises(RuntimeError):
            list(search_douyin(OTHER))

    @patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': ''})
    @patch('douyin_search.INDEX_KEY_FILE')
    def test_index_configuration_is_read_on_demand(self, file):
        file.read_text.side_effect = FileNotFoundError()
        self.assertFalse(has_search_index())
        file.read_text.side_effect = None
        file.read_text.return_value = '  file-key\n'
        self.assertTrue(has_search_index())
        with patch('douyin_search.requests.get') as get:
            get.return_value = reply({'web': {'results': []}})
            list(search_douyin('来自索引的作品'))
            self.assertEqual(get.call_args.kwargs['headers'], {'X-Subscription-Token': 'file-key'})
            with patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': 'env-key'}):
                list(search_douyin('来自索引的作品'))
            self.assertEqual(get.call_args.kwargs['headers'], {'X-Subscription-Token': 'env-key'})


if __name__ == '__main__':
    unittest.main()
