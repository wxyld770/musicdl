const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

const source = readFileSync(require.resolve('./static/playback-cache.js'), 'utf8');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

function fixture() {
  const context = {document: {hidden: false}, navigator: {}, setTimeout, clearTimeout, DOMException, Date: {now: () => 1}};
  const cache = vm.runInNewContext(source + '\nplaybackCache', context);
  return {cache, context};
}

test('reuses exact source and track identity between discovery, search, and saved tracks until expiry', () => {
  const {cache, context} = fixture();
  const id = cache.key({source: 'source'}, {id: '12'});
  assert.equal(id, cache.key({}, {id: 9, identifier: '12', source_id: 'source'}));
  assert.notEqual(id, cache.key({}, {identifier: '12', source_id: 'other'}));
  cache.remember(id, {token: 'ready'});
  assert.equal(cache.get(id).token, 'ready');
  context.Date.now = () => 90001;
  assert.equal(cache.get(id), null);
});

test('click joins the same warmup but plays another song without waiting for the speculative slot', async () => {
  const {cache} = fixture();
  let finish;
  const calls = [];
  const collection = {source: 'src', songs: [{id: '1'}, {id: '2'}], resolve(song, options) {
    calls.push([song.id, !!options.prefetch]);
    return options.prefetch ? new Promise(resolve => { finish = resolve; }) : Promise.resolve({token: song.id});
  }};
  const [one, two] = collection.songs;
  const options = {signal: new AbortController().signal};
  cache.schedule(collection, 0, 0, () => true);
  await delay(10);
  cache.schedule(collection, 1, 0, () => true);
  const joined = cache.resolve(cache.key(collection, one), collection, one, options);
  const direct = await cache.resolve(cache.key(collection, two), collection, two, options);
  assert.equal(direct.token, '2');
  finish({token: '1'});
  assert.equal((await joined).token, '1');
  assert.deepEqual(calls, [['1', true], ['2', false]]);
});

test('failed speculative lookup can be retried on click and canceled view never starts work', async () => {
  const {cache} = fixture();
  let count = 0;
  const song = {id: '1'};
  const collection = {source: 'src', songs: [song], async resolve(track, options) {
    count++;
    if (options.prefetch) throw Error('busy');
    return {token: 'ready'};
  }};
  cache.schedule(collection, 0, 0, () => true);
  cache.cancel(collection);
  await delay(10);
  assert.equal(count, 0);
  cache.schedule(collection, 0, 0, () => true);
  await delay(10);
  assert.equal(cache.get(cache.key(collection, song)), null);
  assert.equal((await cache.resolve(cache.key(collection, song), collection, song, {signal: new AbortController().signal})).token, 'ready');
  assert.equal(count, 2);
});
