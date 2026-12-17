(() => {
  const root = document.documentElement;
  const overlay = document.getElementById('intro-overlay');
  const skipButton = overlay?.querySelector('.intro-skip');
  if (!overlay || !root.classList.contains('smartware-intro-pending')) return;

  let finished = false;
  let exitTimer;
  const background = [
    document.querySelector('.topbar'),
    document.querySelector('main'),
    document.querySelector('.footer')
  ].filter(Boolean);

  overlay.setAttribute('aria-hidden', 'false');
  background.forEach(element => { element.inert = true; });

  const finish = () => {
    if (finished) return;
    finished = true;
    window.clearTimeout(exitTimer);
    overlay.hidden = true;
    overlay.setAttribute('aria-hidden', 'true');
    background.forEach(element => { element.inert = false; });
    root.classList.remove('smartware-intro-pending');
    window.setTimeout(() => root.classList.remove('smartware-intro-revealing'), 1200);
  };

  const closeIntro = () => {
    if (finished || overlay.classList.contains('is-exiting')) return;
    try { sessionStorage.setItem('smartware_intro_seen', '1'); } catch (_) { /* Continue even when storage is blocked. */ }
    root.classList.add('smartware-intro-revealing');
    overlay.classList.add('is-exiting');
    exitTimer = window.setTimeout(finish, 950);
  };

  skipButton?.addEventListener('click', closeIntro);

  // Mark the session before the animation starts so refresh/back navigation never replays it.
  try { sessionStorage.setItem('smartware_intro_seen', '1'); } catch (_) { /* The intro still runs for this view. */ }
  window.setTimeout(closeIntro, 3400);
})();
