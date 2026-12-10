"""Public playlist recommendations from NetEase Cloud Music and QQ Music."""
import json
from html import unescape
from urllib.parse import urlsplit

import requests


def _cards(rows, *, id_key, title_key, cover_key, page):
    cards = []
    seen = set()
    for row in rows:
        playlist_id = str(row.get(id_key) or '')
        title = unescape(row.get(title_key) or '').strip()
        cover = urlsplit(row.get(cover_key) or '')
        if not (playlist_id.isascii() and playlist_id.isdigit() and title and
                cover.scheme in ('http', 'https') and cover.hostname and playlist_id not in seen):
            continue
        seen.add(playlist_id)
        cards.append({'id': playlist_id, 'title': title, 'cover': cover._replace(scheme='https').geturl(),
                      'url': page + playlist_id})
    return cards


def fetch_netease():
    response = requests.get('https://music.163.com/api/personalized/playlist',
                            params={'limit': 12}, timeout=(2, 4))
    response.raise_for_status()
    data = response.json()
    if data.get('code') != 200:
        raise ValueError('NetEase playlist recommendations unavailable')
    return _cards(data['result'], id_key='id', title_key='name', cover_key='picUrl',
                  page='https://music.163.com/playlist?id=')


def fetch_qq():
    query = {'recomPlaylist': {'module': 'playlist.HotRecommendServer',
                              'method': 'get_hot_recommend', 'param': {'async': 1, 'cmd': 2}}}
    response = requests.get('https://u.y.qq.com/cgi-bin/musicu.fcg',
                            params={'data': json.dumps(query)}, timeout=(2, 4))
    response.raise_for_status()
    data = response.json()
    section = data.get('recomPlaylist') or {}
    if data.get('code') != 0 or section.get('code') != 0:
        raise ValueError('QQ Music playlist recommendations unavailable')
    return _cards(section['data']['v_hot'], id_key='content_id', title_key='title',
                  cover_key='cover', page='https://y.qq.com/n/ryqq_v2/playlist/')


def _track(identifier, name, artists, album, seconds):
    if not identifier or not name:
        return None
    minutes, seconds = divmod(max(0, int(seconds or 0)), 60)
    return {
        'id': str(identifier), 'song_name': unescape(name),
        'singers': ', '.join(unescape(artist['name']) for artist in artists if artist.get('name')),
        'album': unescape(album or ''), 'duration': f'{minutes}:{seconds:02d}',
    }


def fetch_netease_tracks(playlist_id):
    with requests.Session() as session:
        response = session.get('https://music.163.com/api/v6/playlist/detail',
                               params={'id': playlist_id}, timeout=(2, 4))
        response.raise_for_status()
        data = response.json()
        if data.get('code') != 200 or not data.get('playlist'):
            raise ValueError('NetEase playlist unavailable')
        playlist = data['playlist']
        ids = [item['id'] for item in playlist['trackIds']]
        songs = {song['id']: song for song in playlist['tracks']}
        # The playlist carries ordered IDs but embeds metadata for only a preview.
        missing = [sid for sid in dict.fromkeys(ids) if sid not in songs]
        for start in range(0, len(missing), 100):
            response = session.get('https://music.163.com/api/song/detail',
                                   params={'ids': json.dumps(missing[start:start + 100])}, timeout=(2, 4))
            response.raise_for_status()
            details = response.json()
            if details.get('code') != 200:
                raise ValueError('NetEase song metadata unavailable')
            songs.update((song['id'], song) for song in details['songs'])
    tracks = []
    for sid in ids:
        song = songs.get(sid)
        if song is None:
            continue  # The service omits metadata for withdrawn tracks.
        album = song.get('al') or song.get('album') or {}
        track = _track(sid, song.get('name'), song.get('ar') or song.get('artists') or [],
                       album.get('name'), (song.get('dt') or song.get('duration') or 0) // 1000)
        if track:
            tracks.append(track)
    return tracks


def fetch_qq_tracks(playlist_id):
    module = 'music.srfDissInfo.DissInfo'
    params = {'disstid': int(playlist_id), 'dirid': 0, 'song_begin': 0, 'song_num': 100,
              'tag': True, 'userinfo': True, 'orderlist': True, 'onlysonglist': False}
    tracks = []
    with requests.Session() as session:
        session.headers.update({'User-Agent': 'musicdl-web-player/1.0',
                                'Referer': f'https://y.qq.com/n/ryqq_v2/playlist/{playlist_id}'})
        while True:
            query = {'playlist': {'module': module, 'method': 'CgiGetDiss', 'param': params}}
            response = session.get('https://u.y.qq.com/cgi-bin/musicu.fcg',
                                   params={'data': json.dumps(query)}, timeout=(2, 4))
            response.raise_for_status()
            result = response.json()
            section = result.get('playlist') or {}
            data = section.get('data') or {}
            if (result.get('code') != 0 or section.get('code') != 0 or data.get('code') != 0
                    or str(data.get('dirinfo', {}).get('id')) != str(playlist_id)):
                raise ValueError('QQ Music playlist unavailable')
            rows = data['songlist']
            for song in rows:
                album = song.get('album') or {}
                track = _track(song.get('mid'), song.get('title') or song.get('name'),
                               song.get('singer') or [], album.get('title') or album.get('name'),
                               song.get('interval'))
                if track:
                    tracks.append(track)
            params['song_begin'] += len(rows)
            if not data.get('hasmore') or params['song_begin'] >= data['total_song_num']:
                return tracks
            if not rows:
                raise ValueError('QQ Music playlist pagination stalled')
