"""Search catalog metadata for tracks that play inside the provider's own player."""

import json
import re
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from musicdl.modules.utils.data import SongInfo


def _preview_song(item, identifier, title='', artists='', album='', duration=''):
    preview = item.get('previewUrl') or ''
    catalog = item.get('trackViewUrl') or ''
    try:
        audio = urlsplit(preview)
        page = urlsplit(catalog)
        if (audio.scheme != 'https' or audio.hostname != 'audio-ssl.itunes.apple.com'
                or page.scheme != 'https' or not (page.hostname or '').endswith('music.apple.com')):
            return None
    except ValueError:
        return None
    seconds = (item.get('trackTimeMillis') or 0) // 1000
    cover = item.get('artworkUrl100') or ''
    return SongInfo(source='AppleMusicClient', identifier=identifier, ext='m4a',
                    song_name=title or item.get('trackName') or '',
                    singers=artists or item.get('artistName') or '',
                    album=album or item.get('collectionName') or '',
                    duration=duration or (f'{seconds // 60}:{seconds % 60:02d}' if seconds else ''),
                    cover_url=cover if (urlsplit(cover).hostname or '').endswith('.mzstatic.com') else '',
                    download_url=preview, download_url_status={'ok': True, 'ctype': 'audio/x-m4p'},
                    raw_data={'catalog_url': page.geturl(), 'preview': True})


def apple_song_from_metadata(item):
    """Build the official player for a catalog track already known to the server."""
    identifier = str(item.get('identifier', ''))
    if not re.fullmatch(r'[0-9]{1,20}', identifier):
        return None
    def label(key):
        value = item.get(key)
        return ' '.join(value.split())[:512] if isinstance(value, str) else ''
    cover = label('cover_url')
    try:
        parsed = urlsplit(cover)
        if (parsed.scheme != 'https' or not (parsed.hostname or '').endswith('.mzstatic.com')
                or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)):
            cover = ''
    except ValueError:
        cover = ''
    return SongInfo(source='AppleMusicClient', identifier=identifier, ext='embed',
                    song_name=label('song_name'), singers=label('singers'), album=label('album'),
                    duration=label('duration'), cover_url=cover,
                    raw_data={'catalog_url': 'https://music.apple.com/hk/song/' + identifier})


def _apple_songs(keyword, identifier, limit):
    params = {'entity': 'song', 'country': 'hk', 'limit': limit}
    if identifier:
        if not re.fullmatch(r'[0-9]+', identifier):
            return
        endpoint = 'lookup'
        params['id'] = identifier
    else:
        endpoint = 'search'
        params['term'] = keyword
    response = requests.get('https://itunes.apple.com/' + endpoint, params=params, timeout=(3, 8))
    response.raise_for_status()
    for item in response.json()['results']:
        song_id = str(item.get('trackId', ''))
        if (item.get('kind') != 'song' or not re.fullmatch(r'[0-9]+', song_id)
                or (identifier and song_id != identifier)):
            continue
        catalog = urlsplit(item.get('trackViewUrl') or '')
        if catalog.hostname != 'music.apple.com' or not catalog.path.startswith('/hk/album/'):
            continue
        song = _preview_song(item, song_id)
        if song is not None:
            yield song
            continue
        seconds = (item.get('trackTimeMillis') or 0) // 1000
        cover = item.get('artworkUrl100') or ''
        yield SongInfo(source='AppleMusicClient', identifier=song_id, ext='embed',
                       song_name=item['trackName'], singers=item.get('artistName'), album=item.get('collectionName'),
                       duration=f'{seconds // 60}:{seconds % 60:02d}' if seconds else '',
                       cover_url=cover if (urlsplit(cover).hostname or '').endswith('.mzstatic.com') else '',
                       raw_data={'catalog_url': catalog.geturl()})


def _youtube_song(video_id, title, artists='', album='', duration=''):
    return SongInfo(source='YouTubeMusicClient', identifier=video_id, ext='embed',
                    song_name=title, singers=artists, album=album, duration=duration,
                    cover_url=f'https://i.ytimg.com/vi/{video_id}/hqdefault.jpg',
                    raw_data={'embed_url': 'https://www.youtube-nocookie.com/embed/' + video_id})


def _streetvoice_songs(keyword, identifier, limit):
    def song(song_id, title, artist='', cover=''):
        return SongInfo(source='StreetVoiceMusicClient', identifier=song_id, song_name=title,
                        singers=artist, cover_url=cover, ext='embed',
                        raw_data={'embed_url': f'https://streetvoice.com/music/embed/?id={song_id}&s=s'})

    if identifier:
        if re.fullmatch(r'[0-9]+', identifier):
            yield song(identifier, keyword)
        return
    response = requests.get('https://streetvoice.com/search/', params={'type': 'song', 'q': keyword}, timeout=(3, 8))
    response.raise_for_status()
    page = BeautifulSoup(response.content, 'html.parser')
    for row in page.select('li.work-item')[:limit]:
        title = row.select_one('h4 a')
        link = re.fullmatch(r'/[^/]+/songs/([0-9]+)/', title.get('href', '')) if title else None
        if not link:
            continue
        artist = row.select_one('h5 a')
        image = row.select_one('img')
        cover = image.get('src', '') if image else ''
        yield song(link[1], title.get_text(strip=True), artist.get_text(strip=True) if artist else '',
                   cover if (urlsplit(cover).hostname or '').endswith('.streetvoice.com') else '')


def search_embedded(source, keyword, identifier, limit):
    if source == 'DouyinMusicClient':
        from douyin_search import search_douyin
        yield from search_douyin(keyword, identifier, limit)
        return
    if source == 'StreetVoiceMusicClient':
        yield from _streetvoice_songs(keyword, identifier, limit)
        return
    if source == 'AppleMusicClient':
        yield from _apple_songs(keyword, identifier, limit)
        return
    if source != 'YouTubeMusicClient':
        raise ValueError('Unsupported embedded player')
    if identifier:
        if re.fullmatch(r'[\w-]{11}', identifier, re.ASCII):
            yield _youtube_song(identifier, keyword)
        return
    response = requests.get('https://www.youtube.com/results', params={'search_query': keyword},
                            timeout=(3, 8))
    response.raise_for_status()
    page = BeautifulSoup(response.content, 'html.parser')
    for script in page.find_all('script'):
        data = script.string or ''
        marker = re.match(r'\s*var ytInitialData\s*=\s*', data)
        if marker:
            initial = json.JSONDecoder().raw_decode(data, marker.end())[0]
            break
    else:
        raise ValueError('YouTube search page unavailable')
    sections = initial['contents']['twoColumnSearchResultsRenderer']['primaryContents']['sectionListRenderer']
    count = 0
    for section in sections['contents']:
        for row in section.get('itemSectionRenderer', {}).get('contents', []):
            video = row.get('videoRenderer', {})
            video_id = video.get('videoId', '')
            if not re.fullmatch(r'[\w-]{11}', video_id, re.ASCII):
                continue
            title = ''.join(run['text'] for run in video.get('title', {}).get('runs', []))
            if title:
                artist = ''.join(run['text'] for run in video.get('ownerText', {}).get('runs', []))
                yield _youtube_song(video_id, title, artist, duration=video.get('lengthText', {}).get('simpleText'))
                count += 1
                if count >= limit:
                    return
