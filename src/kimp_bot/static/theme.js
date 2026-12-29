// Loaded in the page head so a saved light theme applies before the first paint.
try {
  if (localStorage.getItem('theme') === 'light') document.documentElement.dataset.theme = 'light';
} catch {
  // Storage can be blocked; keep the default dark theme.
}
