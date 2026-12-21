// Clearlytics – theme helpers
document.addEventListener('DOMContentLoaded', () => {
  // 1. Optional tooltip for elements carrying data-tooltip attributes
  const tooltip = document.createElement('div');
  tooltip.className = 'custom-tooltip';
  document.body.appendChild(tooltip);

  const showTooltip = (content, x, y) => {
    tooltip.innerHTML = content;
    tooltip.style.display = 'block';

    const width = tooltip.offsetWidth;
    const height = tooltip.offsetHeight;

    let finalX = x + 15;
    let finalY = y + 15;
    if (finalX + width > window.innerWidth) finalX = x - width - 15;
    if (finalY + height > window.innerHeight) finalY = y - height - 15;

    tooltip.style.left = finalX + 'px';
    tooltip.style.top = finalY + 'px';
  };

  const hideTooltip = () => {
    tooltip.style.display = 'none';
  };

  window.Clearlytics = { showTooltip, hideTooltip };

  window.addEventListener('mousedown', () => {
    if (tooltip.style.display === 'block') hideTooltip();
  });

  document.querySelectorAll('[data-tooltip], [data-value], [data-insight]').forEach(el => {
    el.addEventListener('mouseenter', (e) => {
      const title = el.getAttribute('data-tooltip');
      const value = el.getAttribute('data-value');
      const insight = el.getAttribute('data-insight');
      if (!title && !value && !insight) return;
      showTooltip(`
        ${title ? `<div class="tooltip-title">${title}</div>` : ''}
        ${value ? `<div class="tooltip-value">${value}</div>` : ''}
        ${insight ? `<div class="mt-2 small">${insight}</div>` : ''}
      `, e.clientX, e.clientY);
    });
    el.addEventListener('mouseleave', hideTooltip);
  });

  // 2. Dark mode toggle (simple switch)
  const themeToggles = document.querySelectorAll('.theme-toggle');

  const updateToggleUI = (isDark) => {
    themeToggles.forEach(btn => {
      if (!btn) return;
      btn.classList.toggle('is-dark', isDark);
      btn.setAttribute('aria-checked', isDark ? 'true' : 'false');
    });

    if (isDark) {
      document.documentElement.setAttribute('data-theme', 'dark');
      localStorage.setItem('theme', 'dark');
    } else {
      document.documentElement.removeAttribute('data-theme');
      localStorage.setItem('theme', 'light');
    }
  };

  const initTheme = () => {
    const savedTheme = localStorage.getItem('theme');
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    updateToggleUI(savedTheme === 'dark' || (!savedTheme && prefersDark));
  };

  initTheme();

  window.addEventListener('pageshow', initTheme);

  themeToggles.forEach(btn => {
    btn.addEventListener('click', () => {
      const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
      updateToggleUI(!isDark);
    });
  });
});
