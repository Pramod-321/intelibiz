(function () {
  // Theme persistence (Light / Night Grind mode)
  const root = document.documentElement;
  const savedTheme = localStorage.getItem('ib-theme') || 'light';
  root.setAttribute('data-theme', savedTheme);

  document.addEventListener('DOMContentLoaded', function () {
    const toggleBtn = document.getElementById('themeToggleBtn');
    const toggleIcon = document.getElementById('themeToggleIcon');
    const syncIcon = () => {
      if (!toggleIcon) return;
      const dark = root.getAttribute('data-theme') === 'dark';
      toggleIcon.className = dark ? 'bi bi-sun-fill text-warning' : 'bi bi-moon-stars-fill';
    };
    syncIcon();

    if (toggleBtn) {
      toggleBtn.addEventListener('click', function () {
        const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        root.setAttribute('data-theme', next);
        localStorage.setItem('ib-theme', next);
        syncIcon();
      });
    }

    // Mobile sidebar drawer
    const mobileBtn = document.getElementById('mobileMenuBtn');
    const sidebar = document.getElementById('ibSidebar');
    if (mobileBtn && sidebar) {
      mobileBtn.addEventListener('click', function () {
        sidebar.classList.toggle('open');
      });
    }
  });
})();
