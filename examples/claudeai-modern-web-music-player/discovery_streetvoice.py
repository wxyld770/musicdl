"""StreetVoice's public most-liked playlists and their ordered song lists."""
import re
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup


ORIGIN = 'https://streetvoice.com'
OWNER = r'[A-Za-z0-9_-]{1,64}'
NUMBER = r'[0-9]{1,24}'
PLAYLIST_KEY = re.compile(fr'({OWNER}):({NUMBER})')
PLAYLIST_PATH = re.compile(fr'/({OWNER})/playlists/({NUMBER})/')
SONG_PATH = re.compile(fr'/{OWNER}/songs/({NUMBER})/')


def fetch_streetvoice():
    response = requests.get(ORIGIN + '/music/playlists/all/most_liked/partial/',
                            headers={'HX-Request': 'true'}, timeout=(3, 8))
    response.raise_for_status()
    doc = BeautifulSoup(response.content, 'html.parser')
    cards = []
    for card in doc.select('.work-item'):
        link = card.select_one('h3 a[href]')
        if not link or not (match := PLAYLIST_PATH.fullmatch(link['href'])):
            continue
        title = link.get_text(strip=True)
        if not title:
            continue
        image = card.select_one('.cover-block img[src]')
        cover = image['src'] if image else ''
        parsed = urlsplit(cover)
        if parsed.scheme != 'https' or not (parsed.hostname or '').endswith('.streetvoice.com'):
            cover = ''
        cards.append({'id': ':'.join(match.groups()), 'title': title,
                      'url': ORIGIN + link['href'], 'cover': cover})
    return cards


def fetch_streetvoice_tracks(playlist_key):
    match = PLAYLIST_KEY.fullmatch(playlist_key)
    if not match:
        raise ValueError('Invalid StreetVoice playlist')
    owner, playlist_id = match.groups()
    path = f'/{owner}/playlists/{playlist_id}/'
    page, tracks, seen_pages = 1, [], set()
    with requests.Session() as session:
        while True:
            response = session.get(ORIGIN + path, params={'page': page}, timeout=(3, 8))
            response.raise_for_status()
            doc = BeautifulSoup(response.content, 'html.parser')
            listing = doc.select_one('#item_box_list_1 ul.list-group-song')
            if listing is None:
                raise ValueError('Missing StreetVoice song list')
            batch = []
            for row in listing.select('li.work-item'):
                title = row.select_one('.work-item-info h4 a[href]')
                if not title or not (song := SONG_PATH.fullmatch(title['href'])):
                    continue
                artist = row.select_one('.work-item-info h5')
                play = row.select_one('button.js-playlist[data-id]')
                batch.append({'id': song[1], 'song_name': title.get_text(strip=True),
                              'singers': artist.get_text(strip=True) if artist else '',
                              'album': '', 'duration': '',
                              'web_playable': bool(play and play['data-id'] == song[1] and not play.has_attr('disabled'))})
            signature = tuple(track['id'] for track in batch)
            if signature in seen_pages:
                raise ValueError('StreetVoice repeated a song page')
            seen_pages.add(signature)
            tracks.extend(batch)
            more = doc.select_one('[hx-select*="#item_box_list_1 "][hx-get]')
            if not more:
                return tracks
            page += 1
            if not batch or more['hx-get'] != f'{path}?page={page}':
                raise ValueError('Unexpected StreetVoice song pagination')
