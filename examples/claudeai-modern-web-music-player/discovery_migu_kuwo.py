"""Read the public playlist selections from Migu Music and Kuwo Music."""

from html import unescape
from urllib.parse import urlsplit

import requests


def _card(playlist_id, title, cover, image_domain, detail_url):
    playlist_id = str(playlist_id or '')
    if not playlist_id.isascii() or not playlist_id.isdecimal() or not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(cover, str):
        return None
    image = urlsplit(cover)
    host = image.hostname or ''
    if image.scheme not in ('http', 'https') or not (host == image_domain or host.endswith('.' + image_domain)):
        return None
    return {'id': playlist_id, 'title': title.strip(), 'cover': image._replace(scheme='https').geturl(),
            'url': detail_url.format(playlist_id)}


def fetch_migu():
    response = requests.get('https://app.u.nf.migu.cn/pc/bmw/page-data/music-index-show/v2.0',
                            params={'templateVersion': 1}, timeout=(3, 5))
    response.raise_for_status()
    data = response.json()
    if data.get('code') != '000000':
        raise ValueError('Migu Music homepage is unavailable')

    cards = []
    for section in data['data']['contents']:
        if section.get('view') != 'ZJ-SongList-Scroll':
            continue
        for item in section.get('contents', []):
            if item.get('view') != 'ZJ-SongList-Item':
                continue
            card = _card(item.get('resId'), item.get('txt'), item.get('img'), 'migu.cn',
                         'https://music.migu.cn/v5/#/playlist?playlistId={}&playlistType=ordinary')
            if card:
                cards.append(card)
    return cards


def fetch_kuwo():
    response = requests.get('https://wapi.kuwo.cn/api/pc/classify/playlist/getRcmPlayList',
                            params={'pn': 1, 'rn': 12, 'order': 'hot'}, timeout=(3, 5))
    response.raise_for_status()
    data = response.json()
    if data.get('code') != 200:
        raise ValueError('Kuwo Music playlists are unavailable')

    cards = []
    for item in data['data']['data']:
        card = _card(item.get('id'), item.get('name'), item.get('img'), 'kuwo.cn',
                     'https://www.kuwo.cn/playlist_detail/{}')
        if card:
            cards.append(card)
    return cards


def _track(identifier, title, artists, album, duration):
    identifier = str(identifier or '')
    if not identifier.isascii() or not identifier.isdecimal() or not title:
        raise ValueError('Playlist contains a track without an ID or title')
    seconds = int(duration or 0)
    return {'id': identifier, 'song_name': unescape(title), 'singers': unescape(artists or ''),
            'album': unescape(album or ''), 'duration': f'{seconds // 60:02d}:{seconds % 60:02d}' if seconds > 0 else ''}


def _all_tracks(playlist_id, fetch_page):
    playlist_id = str(playlist_id)
    if not playlist_id.isascii() or not playlist_id.isdecimal():
        raise ValueError('Invalid playlist ID')
    tracks, seen_pages = [], set()
    page, expected = 1, None
    with requests.Session() as session:
        while True:
            total, batch = fetch_page(session, playlist_id, page)
            if expected is None:
                expected = total
            if total != expected or len(tracks) + len(batch) > expected:
                raise ValueError('Playlist size changed while paging')
            if not batch and len(tracks) != expected:
                raise ValueError('Playlist ended before all tracks were returned')
            fingerprint = tuple(row['id'] for row in batch)
            if fingerprint in seen_pages:
                raise ValueError('Playlist provider repeated a page')
            seen_pages.add(fingerprint)
            tracks.extend(batch)
            if len(tracks) == expected:
                return tracks
            page += 1


def _migu_page(session, playlist_id, page):
    response = session.get('https://app.c.nf.migu.cn/MIGUM3.0/resource/playlist/song/v2.0',
                           params={'playlistId': playlist_id, 'pageNo': page, 'pageSize': 50}, timeout=(3, 5))
    response.raise_for_status()
    body = response.json()
    if body.get('code') != '000000':
        raise ValueError('Migu Music playlist is unavailable')
    data = body['data']
    rows = []
    for song in data['songList']:
        artists = ', '.join(s['name'] for s in song.get('singerList') or [] if s.get('name'))
        rows.append(_track(song.get('contentId'), song.get('songName'), artists or song.get('singer'),
                           song.get('album'), song.get('duration')))
    return int(data['totalCount']), rows


def fetch_migu_tracks(playlist_id):
    return _all_tracks(playlist_id, _migu_page)


def _kuwo_page(session, playlist_id, page):
    response = session.get('https://m.kuwo.cn/newh5app/wapi/api/www/playlist/playListInfo',
                           params={'pid': playlist_id, 'pn': page, 'rn': 100}, timeout=(3, 5))
    response.raise_for_status()
    body = response.json()
    if body.get('code') != 200:
        raise ValueError('Kuwo Music playlist is unavailable')
    data = body['data']
    rows = []
    for song in data['musicList']:
        identifier = str(song.get('musicrid') or song.get('rid') or '').removeprefix('MUSIC_')
        track = _track(identifier, song.get('name'), song.get('artist'), song.get('album'), song.get('duration'))
        if song.get('isListenFee') is True:
            track['web_playable'] = False
        rows.append(track)
    return int(data['total']), rows


def fetch_kuwo_tracks(playlist_id):
    return _all_tracks(playlist_id, _kuwo_page)
