/* Cabecera compartida por portada, páginas de episodios y privacidad. */
(() => {
  const themeMode = document.getElementById('theme-mode');
  const THEME_KEY = 'hdp-theme-mode';
  function setTheme(mode, remember = false) {
    if (!['light', 'dark'].includes(mode)) mode = 'light';
    document.documentElement.dataset.theme = mode;
    if (themeMode) themeMode.value = mode;
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.content = mode === 'dark' ? '#17191d' : '#faf9f7';
    // Sólo guardar una elección expresa del visitante, nunca por defecto.
    if (remember) { try { localStorage.setItem(THEME_KEY, mode); } catch (error) {} }
  }
  let savedTheme = 'light';
  try { savedTheme = localStorage.getItem(THEME_KEY) || 'light'; } catch (error) {}
  setTheme(savedTheme);
  themeMode?.addEventListener('change', () => setTheme(themeMode.value, true));

  const menuButton = document.getElementById('menu-toggle');
  const menuNav = document.getElementById('site-nav');
  function closeMenu() {
    menuNav.classList.remove('is-open');
    menuButton.setAttribute('aria-expanded', 'false');
    menuButton.setAttribute('aria-label', 'Abrir menú');
    menuButton.textContent = '☰';
  }
  if (menuButton && menuNav) {
    menuButton.addEventListener('click', () => {
      const open = menuNav.classList.toggle('is-open');
      menuButton.setAttribute('aria-expanded', String(open));
      menuButton.setAttribute('aria-label', open ? 'Cerrar menú' : 'Abrir menú');
      menuButton.textContent = open ? '✕' : '☰';
    });
    menuNav.addEventListener('click', event => { if (event.target.closest('a')) closeMenu(); });
  }

  // Copiar sin salir de la página ni modificar el historial de navegación.
  const feedbackTimers = new WeakMap();
  document.addEventListener('click', async event => {
    const button = event.target.closest('button[data-copy-url]');
    if (!button || !button.dataset.copyUrl) return;
    const url = button.dataset.copyUrl;
    const label = button.querySelector('.copy-label');
    let copied = false;
    if (navigator.clipboard?.writeText) {
      try { await navigator.clipboard.writeText(url); copied = true; } catch (error) {}
    }
    if (!copied) {
      // Compatible con previsualizaciones locales y navegadores que no
      // permiten el acceso al portapapeles: el enlace sigue siendo seleccionable.
      window.prompt('Copia el enlace del episodio:', url);
      return;
    }
    if (button.dataset.copyUrl !== url || !label) return;
    clearTimeout(feedbackTimers.get(button));
    label.textContent = 'Enlace copiado';
    feedbackTimers.set(button, setTimeout(() => { label.textContent = 'Copiar enlace'; }, 2600));
  });
})();
