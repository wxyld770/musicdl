import json
import unittest
from unittest.mock import Mock, patch

from requests import Response

from musicdl.modules.sources.migu import MiguMusicClient


def response(payload, status=200):
    result = Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    return result


class MiguPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.client = MiguMusicClient.__new__(MiguMusicClient)
        self.client.default_search_headers = {}
        self.client._initsession = Mock()
        self.client.get = Mock()
        self.client.audio_link_tester = Mock()
        self.row = {'name': 'Song', 'contentId': '1000', 'copyrightId': '2000',
                    'lyricUrl': 'https://example.org/lyrics',
                    'rateFormats': [{'formatType': 'PQ', 'resourceType': '2'}]}

    def test_empty_url_and_repeated_quality_do_not_probe_audio(self):
        self.row['audioFormats'] = self.row['rateFormats'].copy()
        self.client.get.return_value = response({'code': '000000', 'data': {}})
        song = self.client._parsewithofficialapiv1(self.row)
        self.assertFalse(song.with_valid_download_url)
        self.client.get.assert_called_once()
        self.client.audio_link_tester.test.assert_not_called()

    def test_uses_original_url_from_next_available_quality(self):
        self.row['rateFormats'].append({'formatType': 'LQ', 'resourceType': '3'})
        original = 'https://cdn.example.org/MP3_128_16_Stero/file.mp3?time=1&key=abc'
        self.client.get.side_effect = [response({}, status=503), response({'data': {'url': original}})]
        self.client.audio_link_tester.test.return_value = {
            'ok': True, 'ext': 'mp3', 'file_size_bytes': 4096, 'file_size': '4 KB',
            'download_url': 'https://audio.example.org/redirected.mp3',
        }
        with patch('musicdl.modules.sources.migu.requests.get', return_value=response('Lyrics')):
            song = self.client._parsewithofficialapiv1(self.row)
        self.client.audio_link_tester.test.assert_called_once_with(
            url=original, request_overrides={}, renew_session=True)
        self.assertTrue(song.with_valid_download_url)
        self.assertEqual(song.download_url, original)

    def test_resolves_only_exact_identifier(self):
        unrelated = {**self.row, 'contentId': '999'}
        body = {'songResultData': {'result': [unrelated, self.row, unrelated]}}
        self.client.get.return_value = response(body)
        self.client._constructsearchurls = Mock(return_value=['https://example.org/search'])
        parse = self.client._parsewithofficialapiv1 = Mock()
        parse.return_value.with_valid_download_url = True
        found = self.client.resolve_track('Song', '1000')
        self.assertIs(found, parse.return_value)
        self.assertEqual(parse.call_args.args, (self.row,))
        self.assertEqual(parse.call_count, 1)
        self.assertIsNone(self.client.resolve_track('Song', '1001'))
        self.assertEqual(parse.call_count, 1)


if __name__ == '__main__':
    unittest.main()
