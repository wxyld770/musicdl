'use strict';

/* ------------------------------------------------------------------ */
/* state + refs                                                        */
/* ------------------------------------------------------------------ */
const $ = (s) => document.querySelector(s);
const audio = $('#audio');
const tracks = new Map();          // token -> payload
let searchCollection = {songs: [], resolve: resolveSearchSong};
let playback = null, pendingPlayback = null;
let currentToken = null;
let searchES = null;
let sources = [];
let searchQuery = '';
let fallbackES = null;

/* ------------------------------------------------------------------ */
/* sources / chips                                                     */
/* ------------------------------------------------------------------ */
const preferenceKey = 'soundtrack.selectedSources';
const sourcePicker = $('#sourcePicker');
function savedSources() {
  try {
    const ids = JSON.parse(localStorage.getItem(preferenceKey));
    return Array.isArray(ids) && ids.every(id => typeof id === 'string') ? new Set(ids) : null;
  } catch { return null; }
}
function updateSourceControls() {
  const count = activeSources().length;
  $('#sourceCount').textContent = count + ' / ' + sources.length;
  $('#selectAllSources').disabled = count === sources.length;
  $('#clearSources').disabled = count === 0;
}
function setChip(chip, enabled) {
  chip.classList.toggle('on', enabled);
  chip.setAttribute('aria-pressed', String(enabled));
}
function sourceSelectionChanged() {
  const ids = activeSources();
  try {
    if (ids.length === sources.length) localStorage.removeItem(preferenceKey);
    else localStorage.setItem(preferenceKey, JSON.stringify(ids));
  } catch { /* Keep the selection for the current page when storage is unavailable. */ }
  updateSourceControls();
  if (searchQuery) runSearch(searchQuery);
  else if (!$('#playlistDetail').hidden) goHome();
  else showDiscovery();
}
for (const [button, enabled] of [[$('#selectAllSources'), true], [$('#clearSources'), false]]) {
  button.onclick = () => {
    for (const chip of $('#chips').children) setChip(chip, enabled);
    sourceSelectionChanged();
  };
}
function filterSources() {
  const query = $('#sourceFilter').value.trim().toLowerCase();
  let matches = 0;
  for (const chip of $('#chips').children) {
    chip.hidden = !chip.dataset.filter.includes(query);
    if (!chip.hidden) matches++;
  }
  $('#noMatchingSources').hidden = !sources.length || matches !== 0;
}
$('#sourceFilter').oninput = filterSources;
document.addEventListener('pointerdown', event => {
  if (sourcePicker.open && !sourcePicker.contains(event.target)) sourcePicker.open = false;
});
sourcePicker.addEventListener('keydown', event => {
  if (event.key === 'Escape' && sourcePicker.open) {
    sourcePicker.open = false;
    sourcePicker.querySelector('summary').focus();
  }
});
async function loadSources() {
  $('#discoveryStatus').textContent = '正在加载音乐源…';
  try {
    const response = await fetch('/api/sources');
    if (!response.ok) throw new Error();
    sources = await response.json();
  } catch {
    $('#discoveryStatus').replaceChildren('音乐源加载失败。', retryButton(loadSources));
    return;
  }
  const wrap = $('#chips'), saved = savedSources();
  wrap.innerHTML = '';
  sources.forEach(src => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'chip';
    setChip(chip, saved === null || saved.has(src.id));
    chip.dataset.id = src.id;
    chip.dataset.filter = [src.label, src.short, src.id].join(' ').toLowerCase();
    chip.innerHTML = '<span class="dot"></span>';
    chip.append(src.label);
    chip.onclick = () => {
      setChip(chip, !chip.classList.contains('on'));
      sourceSelectionChanged();
    };
    wrap.appendChild(chip);
  });
  filterSources();
  updateSourceControls();
  if (searchQuery) runSearch(searchQuery);
  else showDiscovery();
}
function activeSources() {
  return [...document.querySelectorAll('.chip.on')].map(c => c.dataset.id);
}

/* ------------------------------------------------------------------ */
/* search (real-time SSE stream)                                       */
/* ------------------------------------------------------------------ */
$('#searchForm').addEventListener('submit', (e) => { e.preventDefault(); runSearch(); });
$('#searchInput').addEventListener('input', e => { if (searchQuery && !e.target.value.trim()) goHome(); });
$('#backToDiscovery').onclick = goHome;
$('#broadenSearch').onclick = () => {
  for (const id of ['AppleMusicClient', 'YouTubeMusicClient', 'DouyinMusicClient']) {
    const chip = document.querySelector(`.chip[data-id="${id}"]`);
    if (chip) setChip(chip, true);
  }
  sourceSelectionChanged();
};

function goHome() {
  closePlaylistDetail();
  if (searchES) { searchES.close(); searchES = null; }
  if (fallbackES) { fallbackES.close(); fallbackES = null; }
  searchQuery = '';
  $('#searchInput').value = '';
  $('#searchBtn').disabled = false;
  $('#backToDiscovery').hidden = true;
  $('#results').replaceChildren();
  resetCatalog();
  $('#searchNotice').hidden = true;
  $('#resultsHead').hidden = $('#placeholder').hidden = true;
  setStatus(false, '');
  $('#discovery').hidden = false;
  if (sources.length) showDiscovery();
  $('.results-wrap').scrollTop = 0;
}

function runSearch(q = $('#searchInput').value.trim()) {
  if (!q) { goHome(); return; }
  closePlaylistDetail();
  if (searchES) { searchES.close(); searchES = null; }
  if (fallbackES) { fallbackES.close(); fallbackES = null; }
  searchQuery = q;
  $('#discovery').hidden = true;
  $('#backToDiscovery').hidden = false;
  $('.results-wrap').scrollTop = 0;
  tracks.clear();
  searchCollection = {songs: [], resolve: resolveSearchSong};
  $('#results').innerHTML = '';
  resetCatalog();
  $('#searchNotice').hidden = true;
  $('#placeholder').hidden = true;
  $('#resultsHead').hidden = false;

  const srcs = activeSources();
  if (!srcs.length) {
    $('#searchBtn').disabled = false;
    $('#resultsHead').hidden = true;
    setStatus(false, '请选择音乐源');
    return;
  }
  let count = 0;
  const sourceLabels = Object.fromEntries(sources.map(s => [s.id, s.label]));
  const failedSources = new Set();
  setStatus(true, '搜索中…');

  const url = `/api/search?q=${encodeURIComponent(q)}&sources=${srcs.join(',')}`;
  const es = new EventSource(url);
  searchES = es;

  let fallbackStarted = false;
  es.addEventListener('catalog', ev => {
    if (searchES !== es) return;
    const first = $('#catalogSection').hidden;
    addCatalogRow(JSON.parse(ev.data));
    if (first && count === 0) {
      $('#catalogSection').open = true;
      if (!fallbackStarted && !activeSources().includes('AppleMusicClient')) {
        fallbackStarted = true;
        startPreviewFallback(q, es, () => count, value => { count = value; });
      }
    }
  });
  es.addEventListener('result', (ev) => {
    if (searchES !== es) return;
    const t = JSON.parse(ev.data);
    tracks.set(t.token, t);
    playbackCache.remember(playbackCache.key(searchCollection, t), t);
    searchCollection.songs.push(t);
    addRow(t, searchCollection.songs.length - 1);
    count++;
    setStatus(true, `已找到 ${count} 首…`);
  });
  es.addEventListener('source_done', ev => {
    if (searchES !== es) return;
    const source = JSON.parse(ev.data);
    if (source.timed_out) failedSources.add(source.source);
    if (!count) setStatus(true, `已找到 ${$('#catalogResults').childElementCount} 首会员/付费，等待可播放版本…`);
  });
  es.addEventListener('source_error', ev => {
    if (searchES === es) failedSources.add(JSON.parse(ev.data).source);
  });
  es.addEventListener('done', () => {
    if (searchES !== es) return;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    const catalogCount = $('#catalogResults').childElementCount;
    if (count === 0) {
      $('#resultsHead').hidden = true;
      const hasCatalog = catalogCount > 0;
      $('#placeholder').hidden = hasCatalog;
      const reasons = [];
      if (hasCatalog) reasons.push(`所选来源只返回了 ${catalogCount} 首会员或付费曲目，暂无站内可播放版本`);
      else reasons.push('所选来源暂无可播放结果');
      if (failedSources.size) reasons.push('响应超时：' + [...failedSources].map(id => sourceLabels[id] || id).join('、'));
      reasons.push('可以换用 Apple Music、YouTube 或抖音重新搜索');
      $('#searchNoticeText').textContent = reasons.join('。') + '。';
      $('#searchNotice').hidden = false;
      setStatus(false, hasCatalog ? `0 首可播放 · ${catalogCount} 首会员/付费` : '0 首可播放');
    } else {
      $('#searchNotice').hidden = true;
      setStatus(false, `共 ${count} 首`);
    }
  });
  es.onerror = () => {
    if (searchES !== es) return;
    es.close(); searchES = null;
    $('#searchBtn').disabled = false;
    setStatus(false, count ? `共 ${count} 首` : '');
    if (count === 0) toast('搜索连接中断，请重试');
  };
}

function startPreviewFallback(q, primary, getCount, setCount) {
  fallbackES = new EventSource(`/api/search?q=${encodeURIComponent(q)}&sources=AppleMusicClient`);
  let found = 0;
  fallbackES.addEventListener('result', ev => {
    if (searchES !== primary || fallbackES === null) return;
    const t = JSON.parse(ev.data);
    tracks.set(t.token, t);
    playbackCache.remember(playbackCache.key(searchCollection, t), t);
    searchCollection.songs.push(t);
    addRow(t, searchCollection.songs.length - 1);
    found++;
    setCount(getCount() + 1);
    setStatus(true, `已找到 ${getCount()} 首，补充 Apple Music 试听…`);
  });
  fallbackES.addEventListener('done', () => {
    fallbackES?.close();
    fallbackES = null;
    if (found) {
      $('#searchNoticeText').textContent = '所选来源的曲目多为会员或付费版本，已补充 Apple Music 官方试听。点「完整版」可在 Apple Music 收听全曲。';
      $('#searchNotice').hidden = false;
      $('#searchBtn').disabled = false;
      setStatus(false, `共 ${getCount()} 首 · 含官方试听`);
    } else if (!getCount()) {
      setStatus(false, '0 首可播放');
      toast('暂无可播放结果，可换用其他音乐源');
    }
  });
  fallbackES.onerror = () => { fallbackES?.close(); fallbackES = null; };
}

function setStatus(busy, text) {
  const el = $('#searchStatus');
  el.innerHTML = (busy ? '<span class="spin"></span>' : '') + (text || '');
}

function resetCatalog() {
  $('#catalogResults').replaceChildren();
  $('#catalogSection').hidden = true;
  $('#catalogSection').open = false;
}

function addCatalogRow(track) {
  if (track.source_id !== 'NeteaseMusicClient' || !/^\d+$/.test(track.identifier)) return;
  const row = document.createElement('li');
  const name = document.createElement('span');
  name.textContent = [track.song_name, track.singers].filter(Boolean).join(' · ');
  const link = document.createElement('a');
  link.href = 'https://music.163.com/song?id=' + track.identifier;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = '去网易云收听 ↗';
  row.append(name, link);
  $('#catalogResults').append(row);
  $('#catalogCount').textContent = String($('#catalogResults').childElementCount);
  $('#catalogSection').hidden = false;
}

/* ------------------------------------------------------------------ */
/* result rows                                                         */
/* ------------------------------------------------------------------ */
function addRow(t, index) {
  const collection = searchCollection;
  const li = document.createElement('li');
  li.className = 'row';
  li.dataset.token = t.token;
  const cover = t.cover_url
    ? `<img src="/api/cover/${encodeURIComponent(t.token)}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='grid'"><span class="ph" style="display:none">♪</span>`
    : `<span class="ph">♪</span>`;
  li.innerHTML = `
    <div class="r-cover">
      ${cover}
      <span class="eq"><i></i><i></i><i></i></span>
    </div>
    <div class="r-title">
      <div class="name">${esc(t.song_name)}</div>
      <div class="artist">${esc(t.singers)}</div>
    </div>
    <div class="r-album">${esc(t.album) || '—'}</div>
    <div class="r-dur">${esc(t.duration) || '—'}</div>
    <div class="r-size ${t.lossless ? 'lossless' : ''}">${esc(t.file_size) || '—'}</div>
    <div class="r-src"><span class="tag">${esc(t.source)}</span></div>
    <div class="r-act">
      <button class="a-play" title="播放">${ICON_PLAY}</button>
      <button class="a-dl" title="下载">${ICON_DL}</button>
    </div>`;
  li.querySelector('.a-play').onclick = () => selectTrack(collection, index);
  const download = li.querySelector('.a-dl');
  if (t.embed_url || t.preview) download.remove();
  else download.onclick = (e) => { e.stopPropagation(); startDownload(t.token, e.currentTarget); };
  library.addActions(li.querySelector('.r-act'), t);
  li.ondblclick = e => { if (!e.target.closest('button')) selectTrack(collection, index); };
  if (t.catalog_url) {
    const link = document.createElement('a');
    link.className = 'a-catalog';
    link.href = t.catalog_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.title = '在 Apple Music 收听完整版';
    link.textContent = '完整版 ↗';
    li.querySelector('.r-act').prepend(link);
  }
  $('#results').appendChild(li);
}

const ICON_PLAY = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>`;
const ICON_DL = `<svg viewBox="0 0 24 24" width="16" height="16"><path d="M12 3v10m0 0l-4-4m4 4l4-4M5 19h14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const esc = (s) => (s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ------------------------------------------------------------------ */
/* playback + Web Audio visualizer                                     */
/* ------------------------------------------------------------------ */
let audioCtx = null, analyser = null, srcNode = null, vizData = null, vizRAF = null;

function ensureAudioGraph() {
  if (audioCtx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AC();
  srcNode = audioCtx.createMediaElementSource(audio);
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 128;
  analyser.smoothingTimeConstant = 0.8;
  srcNode.connect(analyser);
  analyser.connect(audioCtx.destination);
  vizData = new Uint8Array(analyser.frequencyBinCount);
  drawViz();
}

function embedAddress(value) {
  let url;
  try { url = new URL(value); } catch { throw new Error('平台播放器地址无效'); }
  if (!url.username && !url.password &&
      (url.origin === 'https://embed.music.apple.com' ||
       (url.origin === 'https://open.douyin.com' && url.pathname === '/player/video' && /^\d{15,20}$/.test(url.searchParams.get('vid'))) ||
       (url.origin === 'https://streetvoice.com' && url.pathname === '/music/embed/' && /^[0-9]+$/.test(url.searchParams.get('id'))) ||
       (url.origin === 'https://www.youtube-nocookie.com' && /^\/embed\/[A-Za-z0-9_-]{11}$/.test(url.pathname)))) return url;
  throw new Error('平台播放器地址无效');
}

async function resolveSearchSong(song, {signal, failedToken}) {
  if (!failedToken) return song;
  const {source_id, identifier, song_name, singers, album} = song;
  const data = await requestPlaylist('/api/playback/resolve', {
    method: 'POST', signal, headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({source_id, identifier, song_name, singers, album, failed_token: failedToken})
  });
  return data.track;
}

function prepareNext(collection, start, allowed) {
  let index = start;
  while (collection.songs[index]?.web_playable === false) index++;
  playbackCache.schedule(collection, index, 400, () => !pendingPlayback && allowed());
}

function prepareOnIntent(button, collection, index) {
  const schedule = () => playbackCache.schedule(collection, index, 350, () =>
    !pendingPlayback && button.isConnected && (button.matches(':hover') || button.matches(':focus-visible')));
  let moved = false;
  button.addEventListener('pointermove', event => {
    if (event.pointerType === 'mouse' && !moved) { moved = true; schedule(); }
  });
  button.addEventListener('pointerleave', () => { moved = false; });
  button.addEventListener('focus', () => { if (button.matches(':focus-visible')) schedule(); });
}

function previewAddress(value) {
  try {
    const url = new URL(value);
    if (!url.username && !url.password && url.protocol === 'https:' &&
        url.hostname === 'audio-ssl.itunes.apple.com' && /\.m4a$/.test(url.pathname)) return url.href;
  } catch { /* Invalid previews stay unavailable. */ }
  return null;
}

function clearEmbed() {
  $('#embedPlayer').replaceChildren();
  $('#embedActions').replaceChildren();
  $('#embedPlayer').hidden = $('#embedActions').hidden = $('#closeEmbed').hidden = true;
  delete document.body.dataset.embed;
  $('#playBtn').disabled = false;
}

function playAudio(attempt) {
  audio.play().catch(err => {
    if (playback !== attempt || err.name === 'AbortError') return;
    if (err.name === 'NotAllowedError') toast('请点击播放按钮继续');
    else if (audio.error) recoverMedia(attempt);
    else toast('无法播放该曲目');
  });
}

function play(token) {
  const t = tracks.get(token);
  if (!t) return;
  const directPreview = t.preview && previewAddress(t.preview_url);
  const url = t.embed_url ? embedAddress(t.embed_url) : null;
  if (!directPreview && !url && t.catalog_url) {
    window.open(t.catalog_url, '_blank', 'noopener,noreferrer');
    toast('这首歌暂时没有试听，已在 Apple Music 打开完整版');
    return;
  }
  currentToken = token;
  clearEmbed();
  if (directPreview) {
    ensureAudioGraph();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    if (vizRAF === null) drawViz();
    audio.src = directPreview;
    playAudio(playback);
    $('#lyricsToggle').classList.remove('on');
    lyricLines = [];
  } else if (url) {
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    const frame = document.createElement('iframe');
    frame.title = [t.song_name, t.source, '播放器'].filter(Boolean).join(' · ');
    frame.referrerPolicy = 'strict-origin-when-cross-origin';
    frame.allow = 'autoplay; encrypted-media; fullscreen';
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-presentation');
    const douyin = url.hostname === 'open.douyin.com';
    if (douyin) url.searchParams.set('autoplay', '1');
    frame.src = url.href;
    document.body.dataset.embed = douyin || url.hostname === 'www.youtube-nocookie.com' ? 'video' : 'audio';
    $('#embedPlayer').append(frame);
    library.addActions($('#embedActions'), t);
    $('#embedPlayer').hidden = $('#embedActions').hidden = $('#closeEmbed').hidden = false;
    $('#playBtn').disabled = true;
    $('#lyricsPanel').classList.remove('open');
    $('#lyricsToggle').classList.remove('on');
    lyricLines = [];
    if (vizRAF !== null) { cancelAnimationFrame(vizRAF); vizRAF = null; }
  } else {
    ensureAudioGraph();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    if (vizRAF === null) drawViz();
    audio.src = `/api/stream/${token}`;
    playAudio(playback);
    loadLyrics(token);
  }

  // now-playing meta
  $('#player').dataset.empty = 'false';
  $('#npTitle').textContent = t.song_name;
  $('#npArtist').textContent = t.preview
    ? t.singers + ' · 官方试听 · ' + (t.catalog_url ? '点「完整版」收听全曲' : '完整版在平台收听')
    : t.singers;
  const cv = $('#npCover');
  cv.innerHTML = `<div class="np-cover-fallback">♪</div>`;
  if (t.cover_url) {
    const img = new Image();
    img.onload = () => { if (currentToken === token) cv.replaceChildren(img); };
    img.src = `/api/cover/${token}`;
  }

  document.querySelectorAll('.row.playing').forEach(r => r.classList.remove('playing'));
  const row = document.querySelector(`.row[data-token="${CSS.escape(token)}"]`);
  if (row) row.classList.add('playing');

}

async function selectTrack(collection, index, failedToken = null) {
  const song = collection.songs[index];
  if (song?.catalog_url && song.ext === 'embed' && !song.embed_url && !song.preview) {
    window.open(song.catalog_url, '_blank', 'noopener,noreferrer');
    toast('这首歌没有试听，已在平台打开完整版');
    return false;
  }
  if (!song || song.web_playable === false) return false;
  const id = playbackCache.key(collection, song);
  if (pendingPlayback?.id === id && !failedToken) return false;
  playbackCache.cancel();
  pendingPlayback?.controller.abort();
  const request = {collection, index, id, recovered: !!failedToken, controller: new AbortController()};
  pendingPlayback = request;
  updateDetailPlayback();
  let loading;
  try {
    if (!song.embed_url && (window.AudioContext || window.webkitAudioContext)) {
      ensureAudioGraph();
      if (audioCtx.state === 'suspended') audioCtx.resume();
    }
    if (!failedToken && playback?.id === id && !audio.error && audio.getAttribute('src') && !document.body.dataset.embed) {
      request.token = currentToken;
      playback = request;
      audio.currentTime = 0;
      playAudio(request);
      return true;
    }
    if (failedToken) playbackCache.forget(id);
    let t = playbackCache.get(id) || (!failedToken && song.token ? song : null);
    if (!t) {
      loading = setTimeout(() => { if (pendingPlayback === request) toast('正在获取播放地址…'); }, 300);
      t = await playbackCache.resolve(id, collection, song, {signal: request.controller.signal, failedToken});
    }
    if (pendingPlayback !== request) return false;
    tracks.set(t.token, t);
    request.token = t.token;
    playback = request;
    play(t.token);
    if (t.embed_url || t.preview) prepareNext(collection, index + 1, () => playback === request);
    return true;
  } catch (err) {
    if (pendingPlayback === request) toast(err.message || '无法播放该曲目');
    return false;
  } finally {
    clearTimeout(loading);
    if (pendingPlayback === request) pendingPlayback = null;
    updateDetailPlayback();
  }
}

function recoverMedia(attempt) {
  if (!attempt || playback !== attempt || attempt.token !== currentToken || pendingPlayback || !audio.error || audio.error.code === 1) return;
  playbackCache.forget(attempt.id);
  if (attempt.recovered) { toast('无法播放该曲目，请重试或切换音源'); return; }
  attempt.recovered = true;
  selectTrack(attempt.collection, attempt.index, attempt.token);
}

audio.addEventListener('error', () => recoverMedia(playback));
audio.addEventListener('playing', () => {
  const attempt = playback;
  if (!attempt || attempt.token !== currentToken || attempt.preparedNext) return;
  attempt.preparedNext = true;
  prepareNext(attempt.collection, attempt.index + 1, () => playback === attempt);
});

function step(dir, auto = false) {
  if (auto && pendingPlayback) return;
  const from = pendingPlayback || playback;
  if (!from) return;
  let next = from.index + dir;
  while (from.collection.songs[next]?.web_playable === false) next += dir;
  selectTrack(from.collection, next);
}

$('#playBtn').onclick = () => {
  if (!currentToken) { if (!pendingPlayback) selectTrack(searchCollection, 0); return; }
  if (audio.error && playback) { selectTrack(playback.collection, playback.index, currentToken); return; }
  if (audio.paused) { if (audioCtx?.state === 'suspended') audioCtx.resume(); playAudio(playback); }
  else audio.pause();
};
$('#prevBtn').onclick = () => step(-1);
$('#nextBtn').onclick = () => step(1);
$('#closeEmbed').onclick = () => {
  pendingPlayback?.controller.abort();
  pendingPlayback = playback = currentToken = null;
  clearEmbed();
  $('#player').dataset.empty = 'true';
  $('#npTitle').textContent = '未在播放';
  $('#npArtist').textContent = '选择一首歌开始';
  $('#npCover').innerHTML = '<div class="np-cover-fallback">♪</div>';
  $('#durTime').textContent = '0:00';
  document.querySelector('.row.playing')?.classList.remove('playing');
  updateDetailPlayback();
  $('#searchInput').focus();
};
audio.addEventListener('ended', () => { if (!document.body.dataset.embed) step(1, true); });
const transportPath = $('#playBtn path');
const playShape = transportPath.getAttribute('d');
function syncPlayIcon() {
  const playing = !audio.paused && !audio.ended && !audio.error;
  transportPath.setAttribute('d', playing ? 'M7 5h4v14H7zM13 5h4v14h-4z' : playShape);
  $('#playBtn').setAttribute('aria-label', playing ? '暂停' : '播放');
}
for (const event of ['play', 'pause', 'ended', 'emptied', 'error']) audio.addEventListener(event, syncPlayIcon);

/* time + seek */
audio.addEventListener('loadedmetadata', () => { $('#durTime').textContent = fmt(audio.duration); });
audio.addEventListener('timeupdate', () => {
  const d = audio.duration || 0, c = audio.currentTime || 0;
  $('#curTime').textContent = fmt(c);
  const p = d ? (c / d) * 100 : 0;
  $('#seekFill').style.width = p + '%';
  $('#seekKnob').style.left = p + '%';
  syncLyric(c);
});
function fmt(s) { if (!isFinite(s)) return '0:00'; s = Math.floor(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; }

dragControl($('#seekTrack'), (ratio) => { if (audio.duration) audio.currentTime = ratio * audio.duration; });
const volFill = $('#volFill');
audio.volume = 0.75;
dragControl($('#volTrack'), (ratio) => { audio.volume = ratio; volFill.style.width = (ratio * 100) + '%'; });

function dragControl(track, onSet) {
  const handle = (e) => {
    const rect = track.getBoundingClientRect();
    const x = (e.touches ? e.touches[0].clientX : e.clientX) - rect.left;
    onSet(Math.min(1, Math.max(0, x / rect.width)));
  };
  let dragging = false;
  const down = (e) => { dragging = true; handle(e); e.preventDefault(); };
  track.addEventListener('mousedown', down);
  track.addEventListener('touchstart', down, { passive: false });
  window.addEventListener('mousemove', (e) => dragging && handle(e));
  window.addEventListener('touchmove', (e) => dragging && handle(e), { passive: false });
  window.addEventListener('mouseup', () => dragging = false);
  window.addEventListener('touchend', () => dragging = false);
}

/* visualizer */
function drawViz() {
  const canvas = $('#viz'), ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.width = 220 * dpr, H = canvas.height = 44 * dpr;
  const render = () => {
    vizRAF = requestAnimationFrame(render);
    ctx.clearRect(0, 0, W, H);
    const bars = 40;
    let data;
    if (analyser && !audio.paused) { analyser.getByteFrequencyData(vizData); data = vizData; }
    const grad = ctx.createLinearGradient(0, 0, W, 0);
    grad.addColorStop(0, '#FFB46B'); grad.addColorStop(1, '#FF6B9D');
    ctx.fillStyle = grad;
    const gap = 2 * dpr, bw = (W - gap * (bars - 1)) / bars;
    for (let i = 0; i < bars; i++) {
      let v;
      if (data) { v = (data[Math.floor(i * data.length / bars)] / 255); }
      else { v = 0.06 + 0.04 * Math.abs(Math.sin(Date.now() / 600 + i)); }
      const bh = Math.max(2 * dpr, v * H);
      const x = i * (bw + gap), y = (H - bh) / 2;
      const r = Math.min(bw / 2, 2 * dpr);
      roundRect(ctx, x, y, bw, bh, r); ctx.fill();
    }
  };
  render();
}
function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/* ------------------------------------------------------------------ */
/* lyrics (synced LRC)                                                 */
/* ------------------------------------------------------------------ */
let lyricLines = [];   // {t, text}
let lyricActive = -1;

async function loadLyrics(token) {
  lyricLines = []; lyricActive = -1;
  const scroll = $('#lyricsScroll');
  scroll.innerHTML = '<div class="empty">加载歌词…</div>';
  try {
    const { lyric } = await fetch(`/api/lyric/${token}`).then(r => r.json());
    if (currentToken !== token) return;
    lyricLines = parseLRC(lyric);
    if (!lyricLines.length) { scroll.innerHTML = '<div class="empty">暂无歌词</div>'; return; }
    scroll.innerHTML = '';
    lyricLines.forEach((l, i) => {
      const d = document.createElement('div');
      d.className = 'lr'; d.dataset.i = i; d.textContent = l.text;
      d.onclick = () => { if (audio.duration) audio.currentTime = l.t; };
      scroll.appendChild(d);
    });
  } catch { if (currentToken === token) scroll.innerHTML = '<div class="empty">暂无歌词</div>'; }
}
function parseLRC(text) {
  if (!text) return [];
  const out = [];
  for (const line of text.split('\n')) {
    const times = [...line.matchAll(/\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]/g)];
    const content = line.replace(/\[[^\]]*\]/g, '').trim();
    if (!content) continue;
    for (const m of times) {
      const t = (+m[1]) * 60 + (+m[2]) + (m[3] ? (+('0.' + m[3])) : 0);
      out.push({ t, text: content });
    }
  }
  return out.sort((a, b) => a.t - b.t);
}
function syncLyric(c) {
  if (!lyricLines.length) return;
  let idx = -1;
  for (let i = 0; i < lyricLines.length; i++) { if (lyricLines[i].t <= c + 0.2) idx = i; else break; }
  if (idx === lyricActive) return;
  lyricActive = idx;
  const scroll = $('#lyricsScroll');
  scroll.querySelectorAll('.lr.active').forEach(e => e.classList.remove('active'));
  const el = scroll.querySelector(`.lr[data-i="${idx}"]`);
  if (el) {
    el.classList.add('active');
    if ($('#lyricsPanel').classList.contains('open')) {
      const top = el.offsetTop - scroll.clientHeight / 2 + el.clientHeight / 2;
      scroll.scrollTo({ top, behavior: 'smooth' });
    }
  }
}
$('#lyricsToggle').onclick = () => {
  const p = $('#lyricsPanel');
  p.classList.toggle('open');
  $('#lyricsToggle').classList.toggle('on', p.classList.contains('open'));
  if (p.classList.contains('open')) $('#dlDrawer').classList.remove('open');
};
$('#lyricsClose').onclick = () => { $('#lyricsPanel').classList.remove('open'); $('#lyricsToggle').classList.remove('on'); };

/* ------------------------------------------------------------------ */
/* downloads                                                           */
/* ------------------------------------------------------------------ */
let dlCount = 0;
const fab = document.createElement('button');
fab.className = 'dl-fab'; fab.title = '下载列表';
fab.innerHTML = `${ICON_DL}<span class="badge">0</span>`;
fab.onclick = () => { $('#dlDrawer').classList.toggle('open'); $('#lyricsPanel').classList.remove('open'); };
document.body.appendChild(fab);
$('#dlClose').onclick = () => $('#dlDrawer').classList.remove('open');

async function startDownload(token, btn) {
  const t = tracks.get(token);
  if (!t) return;
  if (btn) btn.classList.add('busy');
  try {
    const res = await fetch('/api/download', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token })
    }).then(r => r.json());
    if (res.error) { toast(res.error); if (btn) btn.classList.remove('busy'); return; }
    const item = addDlItem(t);
    trackDownload(res.download_id, item, btn);
  } catch {
    toast('下载启动失败'); if (btn) btn.classList.remove('busy');
  }
}

function addDlItem(t) {
  const list = $('#dlList');
  const empty = list.querySelector('.dl-empty'); if (empty) empty.remove();
  const li = document.createElement('li');
  li.className = 'dl-item';
  li.innerHTML = `
    <div class="dl-name">${esc(t.song_name)} · ${esc(t.singers)}</div>
    <div class="dl-bar"><i></i></div>
    <div class="dl-stat"><span class="prog">准备中…</span><span class="s"></span></div>`;
  list.prepend(li);
  dlCount++; fab.classList.add('has'); fab.querySelector('.badge').textContent = dlCount;
  return li;
}

function trackDownload(id, item, btn) {
  const es = new EventSource(`/api/download/${id}/progress`);
  es.addEventListener('progress', (ev) => {
    const d = JSON.parse(ev.data);
    const bar = item.querySelector('.dl-bar i');
    const prog = item.querySelector('.prog');
    const s = item.querySelector('.s');
    if (d.status === 'error') {
      item.classList.add('error'); prog.textContent = '失败';
      s.textContent = (d.message || '').slice(0, 24);
      es.close(); if (btn) btn.classList.remove('busy'); return;
    }
    const total = d.total || 0, done = d.downloaded || 0;
    const pct = total ? Math.min(100, done / total * 100) : 0;
    bar.style.width = (total ? pct : 8) + '%';
    prog.textContent = mb(done) + (total ? ' / ' + mb(total) : '');
    if (d.status === 'downloading' && d.speed) s.textContent = mb(d.speed) + '/s';
    if (d.status === 'done') {
      item.classList.add('done');
      bar.style.width = '100%';
      prog.textContent = mb(d.total || done);
      s.textContent = '完成';
      const a = document.createElement('a');
      a.className = 'dl-save'; a.href = `/api/file/${id}`; a.textContent = '↓ 保存到本地';
      a.setAttribute('download', '');
      item.appendChild(a);
      es.close(); if (btn) btn.classList.remove('busy');
      toast('下载完成：' + (d.name || ''));
    }
  });
  es.onerror = () => { es.close(); if (btn) btn.classList.remove('busy'); };
}
function mb(b) { return (b / 1048576).toFixed(1) + 'MB'; }

/* ------------------------------------------------------------------ */
/* misc                                                                */
/* ------------------------------------------------------------------ */
let toastTimer = null;
function toast(msg) {
  const el = $('#toast'); el.textContent = msg; el.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}
document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, select, textarea, button, summary, dialog') || document.querySelector('dialog[open]')) return;
  if (e.code === 'Space') { e.preventDefault(); $('#playBtn').click(); }
  if (e.code === 'ArrowRight' && e.altKey) step(1);
  if (e.code === 'ArrowLeft' && e.altKey) step(-1);
});

loadSources();
