// Exercise the packaged background script via real loopback and Web Crypto,
// but replace all browser operations with synthetic tabs. No external network.
import {readFileSync} from 'node:fs';
import {webcrypto} from 'node:crypto';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const [port] = process.argv.slice(2);
const key = readFileSync(0, 'utf8');
const source = readFileSync(new URL('../open_law_lens/zen/background.js', import.meta.url), 'utf8');
const windows = new Map();
const parked = 'moz-extension://abcdef/parked.html';
const events = [], minimizedWindows = [];
let acknowledged = false;
let onCreate = () => {};
const runtime = {getURL: () => parked, onInstalled: {addListener() {}}};
const browser = {
  runtime,
  storage: {local: {get: async () => ({key})}, onChanged: {addListener() {}}},
  windows: {
    async create({url, state, type, incognito}) {
      assert.equal(type, 'popup');
      assert.equal(incognito, false);
      assert.equal(state, 'minimized');
      assert(url.startsWith(parked + '#'));
      onCreate();
      const id = Math.max(0, ...windows.keys()) + 1;
      const tab = {id, windowId: id, url, status: 'complete'};
      windows.set(id, tab);
      return new Promise(() => {}); // Zen can leave creation pending while minimized.
    },
    async getAll({populate, windowTypes}) {
      assert.equal(populate, true);
      assert.equal(windowTypes.join(), 'popup');
      return [...windows.values()].filter(t => t.url.startsWith(parked + '#'))
        .map(t => ({id: t.windowId, type: 'popup', state: 'minimized', tabs: [t]}));
    },
    async get(id, {populate}) {
      assert.equal(populate, true);
      return {type: 'normal', tabs: await browser.tabs.query({windowId: id})};
    },
    async remove(id) {
      assert.fail(`must not remove entire window ${id}`);
    },
    async update(id, change) {
      if (change.state === 'minimized') {
        minimizedWindows.push(id);
        return new Promise(() => {}); // Zen/Wayland
      }
      events.push([id, change]);
    },
  },
  tabs: {
    async get(id) { return windows.get(id); },
    async query({windowId, url}) {
      if (url) {
        assert.equal(url, 'http://127.0.0.1/start');
        return [...windows.values()].filter(t => t.url.startsWith('http://127.0.0.1:'));
      }
      return [...windows.values()].filter(t => t.windowId === windowId);
    },
    async update(id, {url}) {
      const page = new URL(url);
      if (page.hostname === 'scholar.google.com') {
        page.searchParams.set('ntpr', '');
        page.searchParams.set('sgst', 'synthetic');
        page.searchParams.sort();
      }
      windows.get(id).url = page.href;
    },
    async remove(id) { windows.delete(id); },
    async executeScript(id, {file}) {
      assert.equal(file, 'extract.js');
      const url = windows.get(id).url;
      if (url.includes('sectionNum=2')) return [{error: 'blocked'}];
      return [{url, text: '§ 1 — café'}];
    },
  },
};
const context = vm.createContext({
  browser, crypto: webcrypto, AbortSignal, TextEncoder, URL,
  setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 15)),
  fetch: async (address, options) => {
    const url = new URL(address);
    if (url.origin !== 'http://127.0.0.1:37844') throw Error('no warm lease');
    options.headers.Origin = 'moz-extension://abcdef';
    const response = await fetch('http://127.0.0.1:' + port + url.pathname, options);
    if (response.ok && url.pathname === '/reply' && events.length) acknowledged = true;
    return response;
  },
});
vm.runInContext(source, context);
const search = new URL('https://scholar.google.com/scholar?hl=en&as_sdt=6,33&q=11+Cal.5th+614');
const same = vm.runInContext('matchesTarget', context);
const changed = search.href.replace('6,33', '6%2C33') + '&sgst=test';
assert(same('search', search, changed));
assert(same('search', search, search.href + '&ntpr&sgst=test'));
assert(!same('search', search, changed + '&ntpr=other'));
assert(!same('search', search, changed + '&ntpr&ntpr'));
for (const other of [changed.replace('614', '615'), changed.replace('6%2C33', '6%2C32'),
  changed.replace('hl=en', 'hl=fr'), changed.replace('google.com', 'google.com.invalid'),
  changed.replace('/scholar?', '/sorry?'), changed + '&q=other', changed + '&sgst=extra',
  changed + '&start=10', changed + '#changed', '', undefined]) {
  assert.equal(same('search', search, other), false);
}
const opinion = new URL('https://scholar.google.com/scholar_case?case=123&hl=en');
assert(!same('opinion', opinion, opinion.href.replace('123', '124') + '&sgst=test'));
assert(!same('opinion', opinion, opinion.href + '&case=123'));
const deadline = Date.now() + 7000;
while (!acknowledged && Date.now() < deadline) await new Promise(r => setTimeout(r, 30));
assert.equal(windows.size, 1);
assert.equal(events.at(-1)[1].focused, true);
// The blocked window now belongs to the user. A new job needs its own window.
await vm.runInContext('ensureWindow()', context);
assert.equal(windows.size, 2);
windows.get(2).url = 'https://example.invalid/personal';
await vm.runInContext('retire()', context);
assert.equal(windows.size, 2);
assert.equal(windows.get(2).url, 'https://example.invalid/personal');
// A normal startup window is never the research target.
const marker = 'c'.repeat(48);
const start = `http://127.0.0.1:37843/start#${marker}`;
const identify = () => context.launchWindow(37843, marker);
const tab = {id: 3, windowId: 3, url: start, active: true, status: 'complete'};
windows.set(3, tab);
for (const flag of ['pinned', 'incognito', 'hidden']) {
  tab[flag] = true;
  await assert.rejects(identify());
  tab[flag] = false;
  assert.equal(tab.url, start);
}
windows.set(4, {...tab, id: 4, windowId: 4});
await assert.rejects(identify());
windows.delete(4);
for (const change of [
  () => { tab.active = false; },
  () => { tab.url = 'https://example.invalid/personal'; },
  () => windows.set(4, {...tab, id: 4, url: 'https://example.invalid/other'}),
]) {
  onCreate = change;
  const popup = await context.ensureWindow(37843, marker);
  assert.notEqual(popup.window, 3);
  assert.equal(windows.get(popup.tab).url, popup.home);
  await context.retire();
  assert.equal(windows.get(3), tab);
  assert(!tab.url.startsWith(parked));
  windows.delete(4);
  tab.url = start;
  tab.active = true;
}
assert.deepEqual(minimizedWindows, []);
// Realistic cold start: restored tabs precede the active marker.
windows.delete(3);
const restored = [4, 5, 6].map(id => ({id, windowId: 3, url: 'https://example.invalid/' + id}));
for (const t of restored) windows.set(t.id, {...t});
windows.set(3, tab);
onCreate = () => {};
const shared = await context.ensureWindow(37843, marker);
assert.equal(windows.get(shared.tab).url, shared.home);
assert.deepEqual(minimizedWindows, [3]);
assert(!windows.has(3));
assert.deepEqual(await browser.tabs.query({windowId: 3}), restored);
await context.retire();
for (const t of restored) windows.delete(t.id);
windows.set(3, tab);
onCreate = () => { throw Error('popup unavailable'); };
await assert.rejects(context.ensureWindow(37843, marker));
assert.equal(windows.get(3).url, start);
onCreate = () => {};
const popup = await context.ensureWindow(37843, marker);
assert.equal(windows.has(3), false);
assert.equal(windows.get(popup.tab).url, popup.home);
assert.equal(await context.ensureWindow(), popup);
await context.retire();
assert.equal(windows.size, 2);
assert.equal(windows.get(2).url, 'https://example.invalid/personal');
// Run the actual content script on synthetic pages: no snippet/boilerplate
// can become an opinion, and a visible verification control takes priority.
const extract = readFileSync(new URL('../open_law_lens/zen/extract.js', import.meta.url), 'utf8');
const visible = {checkVisibility: () => true};
const page = {
  title: 'Synthetic case',
  querySelector: selector => selector === '#gs_opinion' ?
    {...visible, innerText: 'OPINION: The court discussed consent and unusual traffic.'} : null,
  querySelectorAll: () => [],
};
const inspect = (location = opinion) => vm.runInNewContext(extract, {location, document: page});
assert(inspect().text.startsWith('OPINION:'));
page.querySelectorAll = selector => selector.includes('#captcha-form') ? [visible] : [];
assert.equal(inspect().error, 'blocked');
page.querySelectorAll = selector => selector.includes('dialog') ?
  [{...visible, innerText: 'Sign in to continue', querySelector: () => visible}] : [];
assert.equal(inspect().error, 'blocked');
page.querySelector = () => null;
page.querySelectorAll = () => [];
assert.equal(inspect().error, 'incomplete');
assert.equal(inspect(search).empty, false);
page.querySelectorAll = selector => selector === '.gs_r' ? [{
  ...visible, innerText: 'snippet with unrelated citation',
  querySelector: key => key === '.gs_a' ? {...visible, innerText: '11 Cal.5th 614'} : null,
  querySelectorAll: key => key === '.gs_rt a' ?
    [{...visible, href: opinion.href, innerText: 'Case title'}] : [],
}] : [];
const row = inspect(search).rows[0];
assert.equal(row.meta, '11 Cal.5th 614');
assert.equal(row.title, 'Case title');
assert.equal(row.href, opinion.href);

// The idle page may minimize only its own nonprivate popup.
let click, minimized;
const current = {type: 'popup', id: 31};
const status = {};
vm.runInNewContext(readFileSync(new URL('../open_law_lens/zen/parked.js', import.meta.url), 'utf8'), {
  document: {getElementById: id => id === 'status' ? status : {
    addEventListener(event, fn) { assert.equal(event, 'click'); click = fn; },
  }},
  browser: {windows: {
    getCurrent: async () => current,
    update: async (id, change) => { minimized = [id, change.state]; },
  }},
});
await click();
assert.deepEqual(minimized, [31, 'minimized']);
minimized = null;
current.incognito = true;
await click();
current.incognito = false;
current.type = 'normal';
await click();
assert.equal(minimized, null);
process.exit(0);
