const message = document.querySelector('#status');
async function refresh() {
  const {key} = await browser.storage.local.get('key');
  message.textContent = key ? 'Key loaded. Run open-law-lens zen-companion enable, then restart Lens.' : 'Not paired.';
}
document.querySelector('#pair').onchange = async event => {
  const file = event.target.files[0];
  event.target.value = '';
  const key = file?.size === 64 && await file.text();
  if (!key || !/^[a-f0-9]{64}$/.test(key)) {
    message.textContent = 'Invalid file. Pairing not changed.';
    return;
  }
  await browser.storage.local.set({key});
  await refresh();
};
document.querySelector('#forget').onclick = async () => {
  await browser.storage.local.remove('key');
  await refresh();
};
refresh();
