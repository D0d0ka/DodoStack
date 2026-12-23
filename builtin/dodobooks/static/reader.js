(() => {
  const page = document.getElementById('reading-page');
  if (!page) return;
  let font = 20;
  let dark = false;
  try {
    font = Math.max(14, Math.min(32, Number(localStorage.getItem('dodobooks-font')) || 20));
    dark = localStorage.getItem('dodobooks-dark') === 'true';
  } catch {}
  const theme = document.getElementById('reader-theme');
  function update() {
    page.style.fontSize = `${font}px`;
    page.classList.toggle('dark', dark);
    theme.textContent = dark ? 'Light' : 'Dark';
    theme.setAttribute('aria-pressed', String(dark));
    try {
      localStorage.setItem('dodobooks-font', String(font));
      localStorage.setItem('dodobooks-dark', String(dark));
    } catch {}
  }
  document.querySelectorAll('[data-font]').forEach(button => button.addEventListener('click', () => {
    font = Math.max(14, Math.min(32, font + Number(button.dataset.font) * 2));
    update();
  }));
  theme.addEventListener('click', () => { dark = !dark; update(); });
  update();
})();
