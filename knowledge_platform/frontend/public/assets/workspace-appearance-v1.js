// Run before first paint, including on the login page.
(() => {
  let mode = new URLSearchParams(location.search).get('theme');
  if (mode !== 'light' && mode !== 'dark') {
    try { mode = localStorage.getItem('zhiheng-oss.appearance'); } catch { mode = 'light'; }
  }
  document.documentElement.dataset.theme = mode === 'dark' ? 'dark' : 'light';
})();
