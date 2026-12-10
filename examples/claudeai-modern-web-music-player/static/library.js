'use strict';

const library = (() => {
  const auth = $('#authDialog'), panel = $('#libraryDialog'), picker = $('#pickDialog');
  const select = $('#librarySelect'), rows = $('#libraryRows');
  const authForm = $('#authForm'), pickForm = $('#pickForm');
  let user = null, register = false, afterLogin = null, pickTrack = null;
  let favorites = [], libraryRequest = 0;

  async function api(path, method = 'GET', body, signal, headers = {}) {
    const options = {method, signal, headers, cache: 'no-store'};
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch('/api/' + path, options);
    const data = await response.json();
    if (response.status === 401 && user && !path.startsWith('auth/')) location.reload();
    if (!response.ok) throw new Error(data.error || '请求失败，请重试');
    return data;
  }

  async function action(button, task, status) {
    if (button?.disabled) return;
    if (button) button.disabled = true;
    try { await task(); }
    catch (err) {
      if (status) status.textContent = err.message;
      else toast(err.message);
    } finally { if (button) button.disabled = false; }
  }

  function button(label, text, handler) {
    const b = document.createElement('button');
    b.type = 'button';
    b.title = label;
    b.setAttribute('aria-label', label);
    b.textContent = text;
    b.onclick = () => action(b, handler);
    return b;
  }

  function songKey(song) {
    const normalize = s => String(s || '').trim().toLowerCase();
    const parts = song.identifier ? [String(song.identifier)] : [song.song_name, song.singers, song.album].map(normalize);
    return JSON.stringify([song.source_id || song.source, ...parts]);
  }

  function markHeart(b, on) {
    b.setAttribute('aria-pressed', String(on));
    b.title = on ? '取消收藏' : '收藏歌曲';
    b.setAttribute('aria-label', b.title);
    b.textContent = on ? '♥' : '♡';
  }
  function syncHearts() {
    const keys = new Set(favorites.map(songKey));
    document.querySelectorAll('.a-favorite').forEach(b => markHeart(b, keys.has(b.dataset.key)));
  }

  function updateAccount(next) {
    user = next;
    const b = $('#accountBtn');
    b.disabled = false;
    b.textContent = user ? user.username + ' · 退出' : '登录 / 注册';
    b.title = user ? '退出登录' : '登录或注册账号';
  }

  function setAuthMode(create) {
    register = create;
    const verb = create ? '注册' : '登录';
    $('#authTitle').textContent = $('#authSubmit').textContent = verb;
    $('#authSwitch').textContent = create ? '已有账号，去登录' : '注册账号';
    authForm.elements.password.autocomplete = create ? 'new-password' : 'current-password';
    $('#authMessage').textContent = create ? '密码需为 8 至 128 个字符' : '';
  }

  function withUser(task) {
    if (user) return task();
    afterLogin = task;
    setAuthMode(false);
    auth.showModal();
  }

  // A browser shares its session cookie across tabs, including a change of account.
  const accountChannel = 'soundtrack-account-change';
  function notifyTabs() {
    try { localStorage.setItem(accountChannel, String(Date.now())); } catch { /* Storage may be disabled. */ }
  }
  window.addEventListener('storage', e => { if (e.key === accountChannel) location.reload(); });
  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
  document.querySelectorAll('[data-close]').forEach(b => { b.onclick = () => b.closest('dialog').close(); });
  auth.onclose = () => { authForm.reset(); afterLogin = null; };
  $('#authSwitch').onclick = () => setAuthMode(!register);
  authForm.onsubmit = e => {
    e.preventDefault();
    action($('#authSubmit'), async () => {
      const data = await api('auth/' + (register ? 'register' : 'login'), 'POST', {
        username: authForm.elements.username.value.trim(), password: authForm.elements.password.value
      });
      const task = afterLogin;
      updateAccount(data.user);
      notifyTabs();
      auth.close();
      await loadFavorites();
      if (task) await action(null, task);
    }, $('#authMessage'));
  };
  $('#accountBtn').onclick = () => {
    if (!user) { withUser(null); return; }
    action($('#accountBtn'), async () => {
      await api('auth/logout', 'POST', {});
      notifyTabs();
      location.reload();
    });
  };

  async function loadFavorites() {
    favorites = (await api('favorites')).items;
    syncHearts();
  }

  async function refresh(selected = select.value) {
    const request = ++libraryRequest;
    $('#libraryMessage').textContent = '正在加载…';
    rows.replaceChildren();
    const [favs, lists] = await Promise.all([api('favorites'), api('playlists')]);
    if (request !== libraryRequest || !panel.open) return;
    favorites = favs.items;
    syncHearts();
    select.replaceChildren(new Option('收藏的歌曲 (' + favorites.length + ')', 'favorites'));
    lists.items.forEach(p => select.add(new Option(p.name + ' (' + p.count + ')', String(p.id))));
    select.value = [...select.options].some(o => o.value === selected) ? selected : 'favorites';
    const id = select.value;
    const isFavorites = id === 'favorites';
    $('#deletePlaylist').hidden = isFavorites;
    const songs = isFavorites ? favorites : (await api('playlists/' + id)).tracks;
    if (request !== libraryRequest || !panel.open) return;
    const collection = {
      songs,
      resolve: async (song, {signal, prefetch, failedToken}) => (await api('library/tracks/' + song.id + '/resolve', 'POST',
        failedToken ? {failed_token: failedToken} : {}, signal, prefetch ? {'X-Playback-Intent': 'prefetch'} : {})).track
    };
    $('#libraryMessage').textContent = songs.length ? '' : (isFavorites ? '还没有收藏歌曲' : '这个歌单还没有歌曲');
    songs.forEach((song, i) => {
      const row = document.createElement('li'), meta = document.createElement('div');
      const title = document.createElement('strong'), detail = document.createElement('small');
      title.textContent = song.song_name;
      detail.textContent = [song.singers, song.source_label].filter(Boolean).join(' · ');
      meta.append(title, detail);
      const removeLabel = isFavorites ? '取消收藏' : '从歌单移除';
      const playButton = button('播放', '▶', async () => {
        if (await selectTrack(collection, i) && request === libraryRequest && panel.open) panel.close();
      });
      prepareOnIntent(playButton, collection, i);
      row.append(meta, playButton,
        button('加入歌单', '＋', () => openPicker({track_id: song.id})),
        button(removeLabel, '×', async () => {
          const path = isFavorites ? 'favorites/' + song.id : 'playlists/' + id + '/tracks/' + song.id;
          await api(path, 'DELETE');
          await refresh();
        }));
      rows.append(row);
    });
    prepareNext(collection, 0, () => request === libraryRequest && panel.open);
  }

  $('#libraryBtn').onclick = () => action($('#libraryBtn'), async () => {
    await ready;
    return withUser(async () => {
      panel.showModal();
      await action(null, () => refresh('favorites'), $('#libraryMessage'));
    });
  });
  select.onchange = () => action(null, () => refresh(), $('#libraryMessage'));
  panel.onclose = () => { libraryRequest++; };
  const create = $('#createPlaylist');
  create.onsubmit = e => {
    e.preventDefault();
    action(create.querySelector('button'), async () => {
      const {item} = await api('playlists', 'POST', {name: create.elements.name.value.trim()});
      create.reset();
      await refresh(String(item.id));
    }, $('#libraryMessage'));
  };
  $('#deletePlaylist').onclick = () => {
    const id = select.value;
    if (id === 'favorites' || !confirm('删除这个歌单？')) return;
    action($('#deletePlaylist'), async () => {
      await api('playlists/' + id, 'DELETE');
      await refresh('favorites');
    }, $('#libraryMessage'));
  };

  function syncPicker() {
    const creating = pickForm.elements.playlist.value === 'new';
    $('#pickName').hidden = !creating;
    pickForm.elements.name.required = creating;
  }
  pickForm.elements.playlist.onchange = syncPicker;
  async function openPicker(payload) {
    pickTrack = payload;
    const {items} = await api('playlists');
    pickForm.reset();
    pickForm.elements.playlist.replaceChildren(...items.map(p => new Option(p.name, String(p.id))));
    pickForm.elements.playlist.add(new Option('新建歌单…', 'new'));
    $('#pickMessage').textContent = '';
    syncPicker();
    picker.showModal();
  }
  pickForm.onsubmit = e => {
    e.preventDefault();
    action(pickForm.querySelector('button.primary'), async () => {
      let id = pickForm.elements.playlist.value;
      if (id === 'new') {
        const {item} = await api('playlists', 'POST', {name: pickForm.elements.name.value.trim()});
        id = String(item.id);
        pickForm.elements.playlist.add(new Option(item.name, id, true, true));
        syncPicker();
      }
      await api('playlists/' + id + '/tracks', 'POST', pickTrack);
      picker.close();
      if (panel.open) await refresh();
      toast('已加入歌单');
    }, $('#pickMessage'));
  };

  const ready = api('auth/me').then(async data => {
    updateAccount(data.user);
    if (user) await loadFavorites();
  }).catch(err => { updateAccount(user); toast(err.message); });

  return {
    addActions(actions, t) {
      const heart = button('收藏歌曲', '♡', async () => {
        await ready;
        return withUser(async () => {
          const old = favorites.find(f => songKey(f) === songKey(t));
          if (old) await api('favorites/' + old.id, 'DELETE');
          else await api('favorites', 'POST', {token: t.token});
          await loadFavorites();
        });
      });
      heart.className = 'a-favorite';
      heart.dataset.key = songKey(t);
      markHeart(heart, favorites.some(f => songKey(f) === heart.dataset.key));
      actions.append(heart, button('加入歌单', '＋', async () => {
        await ready;
        return withUser(() => openPicker({token: t.token}));
      }));
    }
  };
})();
