// Clearlytics – theme, tooltips & auto-dismissing toast helpers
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

  // 2. Dark mode toggle (simple switch + custom event for charts)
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

    window.dispatchEvent(new CustomEvent('clearlytics:themechange', { detail: { isDark } }));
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

  // 3. Auto-dismissing floating toast notifications (4s)
  const dismissToast = (toast) => {
    if (!toast || toast.classList.contains('is-leaving')) return;
    toast.classList.add('is-leaving');
    setTimeout(() => toast.remove(), 320);
  };

  document.querySelectorAll('.flash-toast').forEach((toast, idx) => {
    const duration = 4000;
    let remaining = duration;
    let startTime = Date.now();
    let timerId = null;

    const progress = toast.querySelector('.flash-toast-progress');
    const closeBtn = toast.querySelector('.flash-toast-close');

    if (progress) {
      progress.style.animationDuration = `${duration}ms`;
    }

    const startTimer = () => {
      startTime = Date.now();
      if (progress) progress.style.animationPlayState = 'running';
      timerId = setTimeout(() => dismissToast(toast), remaining);
    };

    const pauseTimer = () => {
      if (timerId) clearTimeout(timerId);
      remaining -= Date.now() - startTime;
      if (progress) progress.style.animationPlayState = 'paused';
    };

    // Stagger entrance slightly
    setTimeout(() => {
      toast.classList.add('is-visible');
      startTimer();
    }, 60 + idx * 90);

    toast.addEventListener('mouseenter', pauseTimer);
    toast.addEventListener('mouseleave', () => {
      if (remaining > 300) startTimer();
      else dismissToast(toast);
    });

    if (closeBtn) {
      closeBtn.addEventListener('click', () => {
        if (timerId) clearTimeout(timerId);
        dismissToast(toast);
      });
    }
  });
});
