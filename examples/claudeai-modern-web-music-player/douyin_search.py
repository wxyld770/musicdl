"""Find publicly embeddable Douyin performances and resolve official share links."""

import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from musicdl.modules.utils.data import SongInfo


IFRAME_API = 'https://open.douyin.com/api/douyin/v1/video/get_iframe_by_video'
PLAYER_URL = 'https://open.douyin.com/player/video'
INDEX_API = 'https://api.search.brave.com/res/v1/web/search'
INDEX_KEY_FILE = Path('/data/brave-search.key')
TIMEOUT = (3, 5)
VIDEO_ID = re.compile(r'[0-9]{15,20}')
SHORT_PATH = re.compile(r'/[A-Za-z0-9_-]{3,64}/?')
VIDEO_HOSTS = {'douyin.com', 'www.douyin.com', 'm.douyin.com', 'www.iesdouyin.com', 'iesdouyin.com'}

# Song, performer (when credited), version. The Douyin ID also identifies the source page.
CATALOG = {
    '7281291407690632504': ('七里香', '周杰伦', '原唱现场'),
    '7107178681881218304': ('七里香', '赵栖兑Cc', '热门翻唱'),
    '7714324359411155547': ('七里香', 'Rokey Melody', '翻唱'),
    '7702055869097743270': ('七里香', '', '翻唱'),
    '7717026497874583807': ('稻香', '周杰伦', '原唱现场'),
    '7716590390489832867': ('稻香', '', '翻唱'),
    '7538785184256511232': ('起风了', '买辣椒也用券', '原唱现场'),
    '7691670724222895739': ('起风了', '周深', '热门翻唱现场'),
    '7609179879002705202': ('海阔天空', 'Lily', '翻唱'),
    '7614062789534944558': ('海阔天空', '', '翻唱'),
    '7286095759060012344': ('海底', '一支榴莲', '原唱'),
    '7671327720328584630': ('海底', '凤凰传奇', '翻唱现场'),
    '7508982886066982154': ('红色高跟鞋', '', '热门翻唱'),
    '7714691691525903771': ('晴天', '', '翻唱'),
}

ORIGINAL_ARTISTS = {
    '七里香': '周杰伦', '稻香': '周杰伦', '晴天': '周杰伦', '起风了': '买辣椒也用券',
    '海阔天空': 'Beyond 黄家驹', '海底': '一支榴莲', '红色高跟鞋': '蔡健雅',
}


def _index_key():
    key = os.environ.get('BRAVE_SEARCH_API_KEY', '').strip()
    if key:
        return key
    try:
        return INDEX_KEY_FILE.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return ''


def has_search_index():
    return bool(_index_key())


def _url_reference(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443)):
            return None
        if parsed.hostname == 'v.douyin.com' and SHORT_PATH.fullmatch(parsed.path):
            return 'short', 'https://v.douyin.com' + parsed.path
        if parsed.hostname not in VIDEO_HOSTS:
            return None
        match = re.fullmatch(r'/(?:share/)?video/([0-9]{15,20})/?', parsed.path)
        if match:
            return 'video', match.group(1)
        modal = parse_qs(parsed.query).get('modal_id', [])
        if len(modal) == 1 and VIDEO_ID.fullmatch(modal[0]):
            return 'video', modal[0]
    except ValueError:
        pass
    return None


def _reference(text):
    text = (text or '').strip()
    if VIDEO_ID.fullmatch(text):
        return 'video', text
    for url in re.findall(r'https?://[A-Za-z0-9_./?%=&#:@+~-]+', text):
        reference = _url_reference(url)
        if reference:
            return reference
    return None


def is_douyin_reference(text):
    return _reference(text) is not None


def _resolve_reference(reference):
    kind, value = reference
    for _ in range(3):
        if kind == 'video':
            return value
        # Short links can redirect to mobile share pages. Only request the short-link host.
        with requests.get(value, allow_redirects=False, stream=True, timeout=TIMEOUT) as response:
            response.raise_for_status()
            if not response.is_redirect:
                return None
            target = _url_reference(urljoin(value, response.headers['Location']))
        if not target or target == (kind, value):
            return None
        kind, value = target
    return value if kind == 'video' else None


def _public_song(video_id):
    response = requests.get(IFRAME_API, params={'video_id': video_id}, timeout=TIMEOUT)
    response.raise_for_status()
    result = response.json()
    if result.get('err_no') == 28003004:
        return None
    if result.get('err_no') != 0:
        raise RuntimeError('抖音播放器暂时无法确认作品状态')
    data = result.get('data') or {}
    iframe = BeautifulSoup(data.get('iframe_code') or '', 'html.parser').find('iframe')
    src = urlsplit(iframe.get('src', '')) if iframe else None
    if (not src or (src.scheme, src.netloc, src.path) != ('https', 'open.douyin.com', '/player/video')
            or parse_qs(src.query).get('vid') != [video_id]):
        return None
    title = ' '.join((data.get('video_title') or '').split())[:512]
    song, artist, version = CATALOG.get(video_id, ('', '', ''))
    return SongInfo(source='DouyinMusicClient', identifier=video_id, ext='embed',
                    song_name=title or song or '抖音作品', singers=artist,
                    album=' · '.join(filter(None, (song, version))),
                    raw_data={'embed_url': f'{PLAYER_URL}?vid={video_id}&autoplay=0'})


def _catalog_ids(keyword):
    for video_id, (song, artist, version) in CATALOG.items():
        names = (song, artist.casefold(), *ORIGINAL_ARTISTS[song].casefold().split())
        query = keyword.casefold()
        for term in (*names, '原唱', '热门', '翻唱', '现场'):
            if term:
                query = query.replace(term, ' ' + term + ' ')
        words = re.findall(r'\w+', query)
        searchable = ' '.join((*names, version))
        if words and all(word in searchable for word in words):
            yield video_id


def _indexed_ids(keyword, key, limit):
    response = requests.get(INDEX_API, headers={'X-Subscription-Token': key},
                            params={'q': 'site:www.douyin.com/video/ ' + keyword,
                                    'count': min(20, limit * 2), 'search_lang': 'zh-hans'},
                            timeout=TIMEOUT)
    response.raise_for_status()
    for item in response.json().get('web', {}).get('results', []):
        reference = _url_reference(item.get('url') or '')
        if reference and reference[0] == 'video':
            yield reference[1]


def search_douyin(keyword, identifier=None, limit=10):
    """Search the built-in catalog and optional Brave index, or open a shared work."""
    if limit <= 0:
        return
    try:
        if identifier or is_douyin_reference(keyword):
            reference = _reference(identifier or keyword)
            video_id = _resolve_reference(reference) if reference else None
            song = _public_song(video_id) if video_id else None
            if song:
                yield song
            return
        if not keyword.strip() or '://' in keyword:
            return
        candidates = [_catalog_ids(keyword)]
        key = _index_key()
        if key:
            candidates.append(_indexed_ids(keyword, key, limit))
        seen = set()
        count = 0
        for group in candidates:
            for video_id in group:
                if video_id in seen:
                    continue
                seen.add(video_id)
                song = _public_song(video_id)
                if song:
                    yield song
                    count += 1
                    if count >= limit:
                        return
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError('抖音作品查询暂时不可用') from exc
