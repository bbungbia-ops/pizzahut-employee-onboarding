document.addEventListener('DOMContentLoaded', () => {
  document.body.classList.add('page-ready');
  document.querySelectorAll('[data-count]').forEach((el) => {
    const target = Number(el.dataset.count || 0), start = performance.now();
    const tick = (now) => { const p = Math.min((now - start) / 650, 1); el.textContent = Math.round((1 - Math.pow(1 - p, 3)) * target); if (p < 1) requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
  });
  document.querySelectorAll('[data-progress]').forEach((bar) => requestAnimationFrame(() => { bar.style.width = `${Math.min(Number(bar.dataset.progress || 0), 100)}%`; }));
  const path = window.location.pathname.replace(/\/$/, '') || '/';
  document.querySelectorAll('nav a').forEach((link) => { const lp = new URL(link.href).pathname.replace(/\/$/, '') || '/'; if (lp === path || (lp !== '/' && path.startsWith(`${lp}/`))) link.classList.add('active'); });
  document.querySelectorAll('.flash').forEach((flash) => setTimeout(() => { flash.classList.add('flash-hide'); setTimeout(() => flash.remove(), 350); }, 4500));
  const toggle = document.querySelector('.nav-toggle'), nav = document.querySelector('nav');
  if (toggle && nav) toggle.addEventListener('click', () => { const open = nav.classList.toggle('nav-open'); toggle.setAttribute('aria-expanded', open ? 'true' : 'false'); });
});
