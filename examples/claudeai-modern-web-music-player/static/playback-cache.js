'use strict';

// Resolved addresses are short-lived. Speculation has a single slot; explicit playback never queues behind another song.
const playbackCache = (() => {
  const entries = new Map();
  const ttl = 90_000;
  let scheduled = null, warming = null;

  function key(collection, song) {
    const source = collection.source || song.source_id;
    const identifier = collection.source ? song.id : song.identifier;
    if (source && identifier) return JSON.stringify([source, String(identifier)]);
    return song.id != null ? 'library:' + song.id : 'search:' + song.token;
  }

  function remember(id, track) {
    entries.delete(id);
    entries.set(id, {track, expires: Date.now() + ttl});
    if (entries.size > 96) entries.delete(entries.keys().next().value);
    return track;
  }

  function get(id) {
    const entry = entries.get(id);
    if (entry && Date.now() < entry.expires) return entry.track;
    entries.delete(id);
    return null;
  }

  function cancel(collection) {
    if (scheduled && (!collection || collection === scheduled.collection)) {
      clearTimeout(scheduled.timer);
      scheduled = null;
    }
  }

  function schedule(collection, index, delay, allowed) {
    const song = collection.songs[index];
    if (!song || song.web_playable === false || !collection.resolve || song.token) return;
    const id = key(collection, song);
    cancel();
    if (get(id) || warming || document.hidden || navigator.connection?.saveData) return;
    const timer = setTimeout(() => {
      scheduled = null;
      if (document.hidden || !allowed() || warming || get(id)) return;
      const promise = collection.resolve(song, {prefetch: true}).then(track => remember(id, track));
      warming = {id, promise};
      promise.catch(() => {}).finally(() => { warming = null; });
    }, delay);
    scheduled = {collection, timer};
  }

  async function resolve(id, collection, song, options) {
    if (!options.failedToken && warming?.id === id) {
      try { return await warming.promise; }
      catch { if (options.signal.aborted) throw new DOMException('Aborted', 'AbortError'); }
    }
    const track = await collection.resolve(song, options);
    if (!options.signal.aborted) remember(id, track);
    return track;
  }

  return {key, get, remember, cancel, schedule, resolve, forget: id => entries.delete(id)};
})();

function playbackOptions({signal, prefetch, failedToken}) {
  const headers = {};
  if (prefetch) headers['X-Playback-Intent'] = 'prefetch';
  if (failedToken) headers['Content-Type'] = 'application/json';
  return {method: 'POST', signal, headers, body: failedToken ? JSON.stringify({failed_token: failedToken}) : undefined};
}
