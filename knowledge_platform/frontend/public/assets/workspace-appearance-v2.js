// Select the surface before React loads. The trial belongs to this URL only.
(() => {
  const params = new URLSearchParams(location.search);
  let mode = params.get('theme');
  if (mode !== 'light' && mode !== 'dark') {
    try { mode = localStorage.getItem('zhiheng-oss.appearance'); } catch { mode = 'light'; }
  }
  const root = document.documentElement;
  root.dataset.classicTheme = mode === 'dark' ? 'dark' : 'light';
  if (params.get('ui') === 'motion') root.dataset.workspaceSkin = 'motion';
  root.dataset.theme = root.dataset.workspaceSkin === 'motion' ? 'dark' : root.dataset.classicTheme;
})();
