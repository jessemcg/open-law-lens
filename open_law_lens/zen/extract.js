// Invoked only in the owned tab; the background checks the URL again after extraction.
(() => {
  const url = location.href;
  const title = document.title.slice(0, 300);
  const visible = el => el.checkVisibility({visibilityProperty: true, opacityProperty: true});
  const challenge = document.querySelectorAll('#captcha-form,iframe[src*="recaptcha"],form[action*="/sorry/"],input[type=password]');
  if ([...challenge].some(visible)) return {error: 'blocked'};
  for (const box of document.querySelectorAll('[role=dialog],dialog[open],form')) {
    if (visible(box) && box.querySelector('button,input[type=submit]') &&
        /before you continue|sign in to continue|verify you are human|unusual traffic/i.test(box.innerText.slice(0, 300))) {
      return {error: 'blocked'};
    }
  }
  if (location.hostname === 'leginfo.legislature.ca.gov') {
    if (location.pathname !== '/faces/codes_displaySection.xhtml') return {error: 'unexpected'};
    const text = document.body.innerText;
    if (/verify you are human|checking your browser/i.test(text.slice(0, 200))) return {error: 'blocked'};
    return {url, title, text};
  }
  if (location.hostname !== 'scholar.google.com') return {error: 'unexpected'};
  if (location.pathname === '/scholar_case') {
    const opinion = document.querySelector('#gs_opinion');
    if (!opinion || !visible(opinion)) return {error: 'incomplete'};
    return {url, title, text: opinion.innerText};
  }
  if (location.pathname !== '/scholar') return {error: 'unexpected'};
  const rows = [];
  for (const result of document.querySelectorAll('.gs_r')) {
    if (!visible(result)) continue;
    const meta = result.querySelector('.gs_a');
    for (const a of result.querySelectorAll('.gs_rt a')) {
      if (!visible(a)) continue;
      rows.push({title: a.innerText.trim(), meta: meta && visible(meta) ? meta.innerText.trim() : '', href: a.href});
    }
  }
  const empty = !rows.length && /did not match any|no results found/i.test(document.querySelector('#gs_res_ccl_mid')?.innerText || '');
  return {url, rows, empty};
})();
