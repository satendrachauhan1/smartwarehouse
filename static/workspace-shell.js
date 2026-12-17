const workspaceSidebar = document.querySelector('.workspace-page .side');
const workspaceBackdrop = document.querySelector('.workspace-page .workspace-backdrop');
const workspaceMenu = document.getElementById('workspaceMenuToggle');

function closeWorkspaceNav() {
  if (!workspaceSidebar || !workspaceBackdrop || !workspaceMenu) return;
  workspaceSidebar.classList.remove('is-open', 'open');
  workspaceBackdrop.classList.remove('is-visible', 'show');
  workspaceMenu.setAttribute('aria-expanded', 'false');
  document.body.style.overflow = '';
}

function toggleWorkspaceNav() {
  if (!workspaceSidebar || !workspaceBackdrop || !workspaceMenu) return;
  const open = !workspaceSidebar.classList.contains('is-open');
  workspaceSidebar.classList.toggle('is-open', open);
  workspaceBackdrop.classList.toggle('is-visible', open);
  workspaceMenu.setAttribute('aria-expanded', String(open));
  document.body.style.overflow = open ? 'hidden' : '';
}

window.closeWorkspaceNav = closeWorkspaceNav;
window.toggleWorkspaceNav = toggleWorkspaceNav;
window.closeAdminNav = closeWorkspaceNav;
window.toggleAdminNav = toggleWorkspaceNav;
window.closeMobileNav = closeWorkspaceNav;
window.toggleMobileNav = toggleWorkspaceNav;

if (workspaceSidebar && workspaceBackdrop && workspaceMenu) {
  workspaceMenu.addEventListener('click', toggleWorkspaceNav);
  workspaceBackdrop.addEventListener('click', closeWorkspaceNav);
  workspaceSidebar.querySelectorAll('a').forEach(link => {
    link.addEventListener('click', closeWorkspaceNav);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') closeWorkspaceNav();
  });
}

function updateWorkspaceActiveLink() {
  if (!workspaceSidebar) return;
  const path = window.location.pathname;
  const hash = window.location.hash;
  let activeHref = path + hash;

  if (!hash && path === '/admin') activeHref = '/admin#overview';
  if (!hash && path === '/dashboard') activeHref = '/admin#analytics';
  if (!hash && path === '/customer') activeHref = '/customer#overview';
  if (!hash && path === '/delivery-agent/dashboard') activeHref = '/delivery-agent/dashboard#assignments';

  workspaceSidebar.querySelectorAll('a').forEach(link => {
    link.classList.toggle('active', link.pathname + link.hash === activeHref);
  });
}

window.addEventListener('hashchange', updateWorkspaceActiveLink);
window.addEventListener('popstate', updateWorkspaceActiveLink);
updateWorkspaceActiveLink();
