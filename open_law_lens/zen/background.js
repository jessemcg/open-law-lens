// Zen initiates all connections. Never accept messages from a web page.
const LEASE = 37843, JOB = 37844;
const encode = value => new TextEncoder().encode(value);
const hex = bytes => Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
const nonce = () => hex(crypto.getRandomValues(new Uint8Array(32)));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const scholar = 'https://scholar.google.com';
const leginfo = 'https://leginfo.legislature.ca.gov';
let owned = null, leaseUntil = 0, idleUntil = 0, generation = 0;
const parked = browser.runtime.getURL('parked.html');
browser.runtime.onInstalled.addListener(details => {
  if (details.reason === 'install') browser.runtime.openOptionsPage();
});
browser.storage.onChanged.addListener(() => { generation++; leaseUntil = idleUntil = 0; });

async function exchange(key, port, path, fields, challengeNonce) {
  const id = challengeNonce || nonce();
  const body = challengeNonce || JSON.stringify({...fields, nonce: id});
  const headers = {'Content-Type': 'application/json'};
  if (!challengeNonce) headers['X-Lens'] = hex(await crypto.subtle.sign('HMAC', key, encode(path + ':' + body)));
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    method: 'POST', credentials: 'omit', redirect: 'error', cache: 'no-store',
    signal: AbortSignal.timeout(3500), headers, body
  });
  if (!response.ok || !response.headers.has('Content-Length') || Number(response.headers.get('Content-Length')) > 65536) throw Error();
  const {data, mac} = await response.json();
  if (typeof mac !== 'string' || !/^[0-9a-f]{64}$/.test(mac) || typeof data !== 'string') throw Error();
  const signature = Uint8Array.from(mac.match(/../g), b => parseInt(b, 16));
  if (!await crypto.subtle.verify('HMAC', key, signature, encode(`response:${id}:${data}`))) throw Error();
  return JSON.parse(data);
}

async function poll(key, port) {
  const {challenge} = await exchange(key, port, '/hello', {}, nonce());
  return exchange(key, port, '/take', {challenge});
}

async function stillOurs(ref) {
  if (!ref || owned !== ref) return false;
  try {
    const tab = await browser.tabs.get(ref.tab);
    return tab.windowId === ref.window && !tab.pinned && !tab.incognito && tab.url === ref.url &&
      (await browser.tabs.query({windowId: ref.window})).length === 1;
  } catch { return false; }
}

async function launchWindow(port, marker) {
  if (!/^[0-9a-f]{48}$/.test(marker)) throw Error();
  const url = `http://127.0.0.1:${port}/start#${marker}`;
  // The extension can start before Zen finishes loading its first window.
  for (let i = 0; i < 40; i++) {
    const matches = (await browser.tabs.query({url: 'http://127.0.0.1/start'}))
      .filter(tab => tab.url === url);
    if (matches.length > 1) throw Error();
    const tab = matches[0];
    if (tab && tab.status === 'complete') {
      if (!tab.active || tab.hidden || tab.pinned || tab.incognito) throw Error();
      const ref = {window: tab.windowId, tab: tab.id, url};
      const win = await browser.windows.get(ref.window, {populate: true});
      if (!validLaunch(win, ref)) throw Error();
      ref.tabs = win.tabs.map(t => t.id);
      return ref;
    }
    await delay(100);
  }
  throw Error();
}

function validLaunch(win, ref) {
  const tab = win.tabs.find(t => t.id === ref.tab);
  return win.type === 'normal' && !win.incognito && tab &&
    tab.url === ref.url && tab.status === 'complete' && tab.active &&
    !tab.hidden && !tab.pinned && !tab.incognito;
}

async function dismissLaunch(ref) {
  const win = await browser.windows.get(ref.window, {populate: true});
  if (!validLaunch(win, ref) || win.tabs.length !== ref.tabs.length ||
      win.tabs.some((t, i) => t.id !== ref.tabs[i])) return;
  // Zen may restore personal tabs alongside the marker. Never close a whole
  // window. Wayland can leave the minimize promise pending until restore.
  if (win.tabs.length > 1 && win.state !== 'minimized') {
    browser.windows.update(ref.window, {state: 'minimized'}).catch(() => {});
  }
  await browser.tabs.remove(ref.tab);
}

async function ensureWindow(port, marker) {
  if (await stillOurs(owned)) return owned;
  // A normal window is only a cold-start marker, never a research target.
  const launch = marker ? await launchWindow(port, marker).catch(() => null) : null;
  // Zen on Wayland can create a minimized popup but leave create() pending
  // until it is restored. Identify this exact launch without waiting for it.
  const home = `${parked}#${nonce()}`;
  let failed = false;
  browser.windows.create({url: home, type: 'popup', state: 'minimized', incognito: false})
    .catch(() => { failed = true; });
  for (let i = 0; i < 40 && !failed; i++) {
    const popups = await browser.windows.getAll({populate: true, windowTypes: ['popup']});
    const matches = popups.filter(w => w.type === 'popup' && !w.incognito &&
      w.tabs.length === 1 && w.tabs[0].url === home);
    if (matches.length > 1) throw Error();
    const win = matches[0];
    if (win && win.tabs[0].status === 'complete') {
      owned = {window: win.id, tab: win.tabs[0].id, url: home, home};
      if (!await stillOurs(owned)) { owned = null; throw Error(); }
      // Recheck after popup startup: a user may have opened another tab.
      if (launch && launch.window !== win.id) {
        await dismissLaunch(launch).catch(() => {});
      }
      if (win.state !== 'minimized') {
        browser.windows.update(win.id, {state: 'minimized'}).catch(() => {});
      }
      return owned;
    }
    await delay(100);
  }
  throw Error();
}

async function retire() {
  const ref = owned;
  if (await stillOurs(ref)) await browser.tabs.remove(ref.tab);
  owned = null;
}

async function releaseForReview(ref, error = 'blocked') {
  owned = null;
  const tab = await browser.tabs.get(ref.tab);
  if (!tab.pinned && tab.windowId === ref.window &&
      (await browser.tabs.query({windowId: ref.window})).length === 1) {
    // Window-state promises can remain pending on Wayland. Do not let a
    // compositor refusal hide the blocked outcome from the calling process.
    browser.windows.update(ref.window, {state: 'normal'}).catch(() => {});
    browser.windows.update(ref.window, {focused: true}).catch(() => {});
  }
  return {error};
}

function allowed(op, u) {
  if (u.username || u.password || u.hash) return false;
  if (op === 'statute') return u.origin === leginfo && u.pathname === '/faces/codes_displaySection.xhtml' &&
    /^\?lawCode=[A-Z]+&sectionNum=[0-9a-z.]+$/i.test(u.search);
  if (u.origin !== scholar) return false;
  if (op === 'search') return u.pathname === '/scholar' && /^\?hl=en&as_sdt=6,33&q=[^&]+$/.test(u.search);
  return op === 'opinion' && u.pathname === '/scholar_case' && /^\?case=\d+&hl=en$/.test(u.search);
}

// Scholar may re-encode the scope, reorder parameters and add sgst.
// Compare decoded pairs, not substrings; duplicate identity fields fail closed.
function matchesTarget(op, target, observed) {
  if (!observed) return false;
  if (observed === target.href) return true;
  if (op !== 'search' && op !== 'opinion') return false;
  const page = new URL(observed);
  if (page.origin !== scholar || page.pathname !== target.pathname ||
      page.username || page.password || page.hash) return false;
  const params = page.searchParams;
  if (params.getAll('sgst').length > 1) return false;
  // Zen also observed a bare ntpr flag alongside sgst, never a value.
  if (params.has('sgst') && params.getAll('ntpr').length === 1 && params.get('ntpr') === '') {
    params.delete('ntpr');
  }
  params.delete('sgst');
  return params.size === target.searchParams.size &&
    [...target.searchParams].every(([key, value]) =>
      params.getAll(key).length === 1 && params.get(key) === value);
}

async function run(cmd, epoch) {
  if (cmd.op === 'ping') return {version: 1};
  const target = new URL(cmd.url);
  if (!allowed(cmd.op, target)) throw Error();
  const ref = await ensureWindow(JOB, cmd.launch);
  if (epoch !== generation || !await stillOurs(ref)) throw Error();
  // Only navigate from our parked page, never from a user or challenge page.
  if (ref.url !== ref.home) throw Error();
  await browser.tabs.update(ref.tab, {url: cmd.url});
  const end = Date.now() + 18000;
  while (Date.now() < end && epoch === generation) {
    await delay(150);
    const tab = await browser.tabs.get(ref.tab);
    if (tab.windowId !== ref.window || tab.pinned) throw Error();
    if (tab.status !== 'complete' || tab.url === ref.url) continue;
    if (!matchesTarget(cmd.op, target, tab.url)) return releaseForReview(ref, 'redirect');
    ref.url = tab.url;
    const [data] = await browser.tabs.executeScript(ref.tab, {file: 'extract.js'});
    if (data.error === 'blocked') return releaseForReview(ref);
    if (data.error) return releaseForReview(ref, 'incomplete');
    if (data.url !== ref.url || !await stillOurs(ref) || epoch !== generation) throw Error();
    // Return only the verified canonical request, never the browser's sgst value.
    data.url = cmd.url;
    if (encode(JSON.stringify(data)).length > 11000000) throw Error();
    // Do not leave legal research displayed in a warm window.
    await browser.tabs.update(ref.tab, {url: ref.home});
    ref.url = ref.home;
    for (let i = 0; i < 15 && !await stillOurs(ref); i++) await delay(100);
    return data;
  }
  return releaseForReview(ref, 'timeout');
}

async function loop() {
  let nextLease = 0;
  for (;;) {
    let wait = 1500;
    try {
      const epoch = generation;
      const {key: value} = await browser.storage.local.get('key');
      if (!value) {
        await retire();
      } else {
        const key = await crypto.subtle.importKey('raw', encode(value), {name:'HMAC', hash:'SHA-256'}, false, ['sign','verify']);
        if (Date.now() >= nextLease) {
          nextLease = Date.now() + 3000;
          const lease = await poll(key, LEASE).catch(() => null);
          if (lease?.op === 'warm' && epoch === generation) {
            const starting = !leaseUntil;
            leaseUntil = Date.now() + 8000;
            if (starting) await ensureWindow(LEASE, lease.launch);
          }
        }
        if (Date.now() > leaseUntil) leaseUntil = 0;
        if (!leaseUntil && Date.now() > idleUntil && owned) await retire();
        const cmd = await poll(key, JOB);
        if (cmd.ticket && epoch === generation) {
          const result = await run(cmd, epoch).catch(() => {
            // Relinquish a changed or unverified page; never claim it again.
            if (owned && owned.url !== owned.home) owned = null;
            return {error:'incomplete'};
          });
          // A cancelled CLI may have exited while Zen was loading. Check
          // that a paired listener still owns the port before returning text.
          await exchange(key, JOB, '/hello', {}, nonce());
          if (epoch !== generation) throw Error();
          idleUntil = Date.now() + 5000;
          await exchange(key, JOB, '/reply', {ticket: cmd.ticket, result});
          wait = 120;
        }
      }
    } catch { /* No listener or expired transaction: never retry a dispatched operation. */ }
    await delay(wait);
  }
}
loop();
