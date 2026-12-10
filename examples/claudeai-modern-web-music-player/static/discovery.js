'use strict';

const discoveryGroups = new Map();
let detailRequest = null, detailCollection = null;

function retryButton(retry) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'discovery-retry';
  button.textContent = '重试';
  button.onclick = retry;
  return button;
}

function httpUrl(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
  } catch { return null; }
}

function playlistCard(item, source) {
  if (item.id == null || !item.title) return null;
  const card = document.createElement('button');
  card.type = 'button';
  card.className = 'discovery-card';
  card.setAttribute('aria-label', '查看' + source.label + '歌单：' + item.title);
  card.onclick = () => openPlaylistDetail(item, source);
  const artwork = document.createElement('div');
  artwork.className = 'discovery-art';
  const cover = httpUrl(item.cover);
  if (cover) {
    const img = new Image();
    img.alt = '';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.referrerPolicy = 'no-referrer';
    img.onerror = () => { img.remove(); };
    img.src = cover;
    artwork.append(img);
  }
  const title = document.createElement('strong');
  title.textContent = item.title;
  title.title = item.title;
  card.append(artwork, title);
  return card;
}

async function loadDiscoveryGroup(source, group) {
  const {status, grid, controller} = group;
  status.textContent = '正在加载歌单…';
  grid.replaceChildren();
  try {
    const result = await fetch('/api/discovery/' + encodeURIComponent(source.id), {signal: controller.signal});
    const data = await result.json();
    if (controller.signal.aborted) return;
    if (!result.ok) throw new Error(data.error || '歌单暂时不可用');
    const cards = data.items.map(item => playlistCard(item, source)).filter(Boolean);
    grid.replaceChildren(...cards);
    status.textContent = cards.length ? (data.stale ? '上次更新的歌单' : '') : '暂无热门歌单';
  } catch (err) {
    if (!controller.signal.aborted) {
      const message = err instanceof TypeError || err instanceof SyntaxError ? '歌单暂时不可用' : err.message;
      status.replaceChildren(message + ' ', retryButton(() => loadDiscoveryGroup(source, group)));
    }
  }
}

function showDiscovery() {
  const active = new Set(activeSources());
  const selected = sources.filter(source => active.has(source.id) && source.discovery);
  const visible = new Set(selected.map(source => source.id));
  for (const [id, group] of discoveryGroups) {
    if (visible.has(id)) continue;
    group.controller.abort();
    group.section.remove();
    discoveryGroups.delete(id);
  }
  let message = '';
  if (!active.size) message = '请选择音乐源以查看热门歌单';
  else if (!selected.length) message = '所选音乐源暂未提供热门歌单，可以直接搜索歌曲。';
  $('#discoveryStatus').textContent = message;
  for (const source of selected) {
    let group = discoveryGroups.get(source.id);
    if (!group) {
      const section = document.createElement('section'), title = document.createElement('h3');
      section.className = 'discovery-group';
      title.textContent = source.label;
      const grid = document.createElement('div'), status = document.createElement('p');
      grid.className = 'discovery-grid';
      status.className = 'discovery-state';
      status.setAttribute('role', 'status');
      section.append(title, status, grid);
      group = {section, status, grid, controller: new AbortController()};
      discoveryGroups.set(source.id, group);
      loadDiscoveryGroup(source, group);
    }
    $('#discoveryGroups').append(group.section);
  }
}

function closePlaylistDetail() {
  if (detailCollection) playbackCache.cancel(detailCollection);
  detailRequest?.abort();
  detailRequest = detailCollection = null;
  $('#playlistDetail').hidden = true;
  $('#playlistTracks').replaceChildren();
}

async function requestPlaylist(path, options) {
  const res = await fetch(path, options);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || '音乐源暂时不可用，请重试');
  return body;
}

async function openPlaylistDetail(item, source) {
  closePlaylistDetail();
  const request = new AbortController();
  detailRequest = request;
  $('#discovery').hidden = true;
  $('#playlistDetail').hidden = $('#backToDiscovery').hidden = false;
  $('#playlistSource').textContent = source.label;
  $('#playlistTitle').textContent = item.title;
  $('#playlistTitle').focus({preventScroll: true});
  $('#playlistCount').textContent = '';
  const cover = $('#playlistCover'), url = httpUrl(item.cover);
  cover.replaceChildren();
  cover.hidden = !url;
  if (url) {
    const image = new Image();
    image.alt = '';
    image.referrerPolicy = 'no-referrer';
    image.onerror = () => { if (detailRequest === request) cover.hidden = true; };
    image.src = url;
    cover.append(image);
  }
  $('.results-wrap').scrollTop = 0;
  const status = $('#playlistStatus');
  status.textContent = '正在加载曲目…';
  const base = '/api/discovery/' + encodeURIComponent(source.id) + '/' + encodeURIComponent(item.id) + '/tracks';
  try {
    const {items} = await requestPlaylist(base, {signal: request.signal});
    if (detailRequest !== request) return;
    const songs = items.filter(song => song.id != null && song.song_name);
    const collection = {
      key: base, source: source.id, songs,
      resolve: async (song, options) => {
        const path = base + '/' + encodeURIComponent(song.id) + '/resolve';
        return (await requestPlaylist(path, playbackOptions(options))).track;
      }
    };
    detailCollection = collection;
    $('#playlistCount').textContent = songs.length + ' 首';
    status.textContent = songs.length ? '' : '歌单暂无曲目';
    const rows = songs.map((song, index) => {
      const li = document.createElement('li'), button = document.createElement('button');
      button.type = 'button';
      button.className = 'detail-track';
      button.disabled = song.web_playable === false;
      button.setAttribute('aria-label', [song.song_name, song.singers, button.disabled ? '平台限制播放' : '播放'].filter(Boolean).join(' · '));
      button.onclick = () => selectTrack(collection, index);
      if (!button.disabled) prepareOnIntent(button, collection, index);
      const num = document.createElement('span'), meta = document.createElement('span');
      const title = document.createElement('strong'), artist = document.createElement('small');
      num.className = 'track-number';
      num.textContent = index + 1;
      meta.className = 'track-meta';
      title.textContent = song.song_name;
      artist.textContent = [song.singers, song.album].filter(Boolean).join(' · ');
      meta.append(title, artist);
      const icon = document.createElement('span');
      icon.className = 'track-icon';
      icon.setAttribute('aria-hidden', 'true');
      if (button.disabled) icon.textContent = '平台限制播放';
      else icon.innerHTML = ICON_PLAY;
      button.append(num, meta, icon);
      li.append(button);
      return li;
    });
    $('#playlistTracks').replaceChildren(...rows);
    updateDetailPlayback();
    prepareNext(collection, 0, () => detailCollection === collection);
  } catch (err) {
    if (detailRequest === request) {
      status.replaceChildren(err.message + ' ', retryButton(() => openPlaylistDetail(item, source)));
    }
  }
}

function updateDetailPlayback() {
  if (!detailCollection) return;
  const rows = $('#playlistTracks').children;
  for (const row of document.querySelectorAll('#playlistTracks [aria-busy], #playlistTracks [aria-current]')) {
    row.removeAttribute('aria-busy');
    row.removeAttribute('aria-current');
  }
  for (const [entry, attr] of [[playback, 'aria-current'], [pendingPlayback, 'aria-busy']]) {
    if (entry?.collection.key !== detailCollection.key) continue;
    const id = entry.collection.songs[entry.index].id;
    const index = detailCollection.songs.findIndex(song => song.id === id);
    rows[index]?.firstChild.setAttribute(attr, 'true');
  }
}
