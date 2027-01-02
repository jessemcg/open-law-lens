document.getElementById('minimize').addEventListener('click', async () => {
  const status = document.getElementById('status');
  status.textContent = '';
  try {
    // Use this page's window, not the most recently focused Zen window.
    const win = await browser.windows.getCurrent();
    if (win.type !== 'popup' || win.incognito) return;
    await browser.windows.update(win.id, {state: 'minimized'});
  } catch {
    status.textContent = 'Zen could not minimize this window. Try your desktop’s minimize shortcut.';
  }
});
