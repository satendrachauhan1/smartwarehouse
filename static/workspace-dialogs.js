(() => {
  let dialog;
  let pending = Promise.resolve();

  function getDialog() {
    if (dialog) return dialog;

    dialog = document.createElement('dialog');
    dialog.className = 'sw-feedback-dialog';
    dialog.setAttribute('aria-labelledby', 'sw-dialog-title');

    const form = document.createElement('form');
    form.className = 'sw-feedback-dialog__form';
    form.noValidate = true;
    const headingRow = document.createElement('div');
    headingRow.className = 'sw-feedback-dialog__heading';
    const icon = document.createElement('span');
    icon.className = 'sw-feedback-dialog__icon';
    icon.setAttribute('aria-hidden', 'true');
    const title = document.createElement('h2');
    title.id = 'sw-dialog-title';
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'sw-feedback-dialog__close';
    close.setAttribute('aria-label', 'Close dialog');
    close.textContent = '×';
    headingRow.append(icon, title, close);

    const message = document.createElement('p');
    message.className = 'sw-feedback-dialog__message';
    const inputLabel = document.createElement('label');
    inputLabel.className = 'sw-feedback-dialog__input-label';
    const input = document.createElement('textarea');
    input.className = 'sw-feedback-dialog__input';
    input.rows = 3;
    input.maxLength = 500;
    inputLabel.append(input);

    const actions = document.createElement('div');
    actions.className = 'sw-feedback-dialog__actions';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'sw-feedback-dialog__button sw-feedback-dialog__button--secondary';
    cancel.textContent = 'Cancel';
    const accept = document.createElement('button');
    accept.type = 'submit';
    accept.className = 'sw-feedback-dialog__button sw-feedback-dialog__button--primary';
    actions.append(cancel, accept);
    form.append(headingRow, message, inputLabel, actions);
    dialog.append(form);
    document.body.append(dialog);
    dialog._parts = { form, icon, title, close, message, inputLabel, input, cancel, accept };
    return dialog;
  }

  function show(mode, options = {}) {
    const node = getDialog();
    const { form, icon, title, close, message, inputLabel, input, cancel, accept } = node._parts;
    const isPrompt = mode === 'prompt';
    const isConfirm = mode === 'confirm';
    const tone = options.tone || (options.danger ? 'warning' : 'info');

    node.dataset.tone = tone;
    title.textContent = options.title || (isPrompt ? 'Update details' : isConfirm ? 'Please confirm' : 'SmartWare message');
    message.textContent = String(options.message ?? '');
    icon.textContent = tone === 'error' ? '!' : tone === 'warning' ? '!' : tone === 'success' ? '✓' : 'i';
    inputLabel.hidden = !isPrompt;
    input.value = options.value ?? '';
    input.placeholder = options.placeholder || '';
    input.setAttribute('aria-label', options.inputLabel || options.title || 'Enter a value');
    input.rows = options.rows || 3;
    input.maxLength = options.maxLength || 500;
    cancel.hidden = !isConfirm && !isPrompt;
    cancel.textContent = options.cancelText || 'Cancel';
    accept.textContent = options.confirmText || (isPrompt ? 'Save' : isConfirm ? 'Confirm' : 'OK');
    accept.className = `sw-feedback-dialog__button sw-feedback-dialog__button--primary${options.danger ? ' is-danger' : ''}`;
    close.hidden = !isConfirm && !isPrompt;

    return new Promise(resolve => {
      let settled = false;
      const finish = value => {
        if (settled) return;
        settled = true;
        if (node.open) node.close();
        form.removeEventListener('submit', onSubmit);
        cancel.removeEventListener('click', onCancel);
        close.removeEventListener('click', onCancel);
        node.removeEventListener('cancel', onNativeCancel);
        resolve(value);
      };
      const onSubmit = event => {
        event.preventDefault();
        finish(isPrompt ? input.value : true);
      };
      const onCancel = () => finish(isPrompt ? null : false);
      const onNativeCancel = event => {
        event.preventDefault();
        onCancel();
      };

      form.addEventListener('submit', onSubmit);
      cancel.addEventListener('click', onCancel);
      close.addEventListener('click', onCancel);
      node.addEventListener('cancel', onNativeCancel);
      node.showModal();
      window.requestAnimationFrame(() => (isPrompt ? input : accept).focus());
    });
  }

  function enqueue(mode, options) {
    const result = pending.then(() => show(mode, options));
    pending = result.catch(() => undefined);
    return result;
  }

  window.SmartWareDialog = Object.freeze({
    alert: options => enqueue('alert', typeof options === 'string' ? { message: options } : options),
    confirm: options => enqueue('confirm', typeof options === 'string' ? { message: options } : options),
    prompt: options => enqueue('prompt', typeof options === 'string' ? { message: options } : options)
  });

  const notificationLink = document.querySelector('.top-action--notification');
  const notificationBadge = document.getElementById('headerNotificationCount');
  const notificationPanel = document.getElementById('headerNotificationPanel');
  const notificationList = document.getElementById('customerNotificationRows');
  const paintNotifications = data => {
    if (!data) return;
    window.updateSmartWareNotificationBadge(data.unread_count);
    if (!notificationList) return;
    notificationList.replaceChildren();
    if (!data.notifications?.length) {
      const empty = document.createElement('li');
      empty.className = 'notification-empty';
      empty.textContent = 'No order notifications yet.';
      notificationList.appendChild(empty);
      return;
    }
    data.notifications.slice(0, 8).forEach(item => {
      const row = document.createElement('li');
      row.className = 'notification-item';
      const copy = document.createElement('div');
      copy.className = 'notification-copy';
      const title = document.createElement('strong');
      title.textContent = item.title;
      const message = document.createElement('span');
      message.textContent = item.message;
      copy.append(title, message);
      row.appendChild(copy);
      if (!item.is_read) row.classList.add('is-unread');
      notificationList.appendChild(row);
    });
  };
  const refreshNotifications = () => fetch('/api/customer/notifications', { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
    .then(response => response.ok ? response.json() : null)
    .then(paintNotifications)
    .catch(() => undefined);
  window.updateSmartWareNotificationBadge = unreadCount => {
    if (!notificationBadge || !notificationLink) return;
    const count = Math.max(0, Number(unreadCount) || 0);
    notificationBadge.textContent = count > 99 ? '99+' : String(count);
    notificationBadge.hidden = count === 0;
    notificationLink.setAttribute('aria-label', count ? `${count} unread order notifications` : 'Order notifications');
  };

  if (notificationLink && notificationPanel) {
    notificationLink.addEventListener('click', () => {
      const isOpen = !notificationPanel.hidden;
      notificationPanel.hidden = isOpen;
      notificationLink.setAttribute('aria-expanded', String(!isOpen));
      if (!isOpen) refreshNotifications();
    });
    document.addEventListener('click', event => {
      if (!notificationPanel.hidden && !notificationPanel.contains(event.target) && !notificationLink.contains(event.target)) {
        notificationPanel.hidden = true;
        notificationLink.setAttribute('aria-expanded', 'false');
      }
    });
    document.getElementById('headerMarkAllRead')?.addEventListener('click', async () => {
      const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
      const response = await fetch('/api/customer/notifications/read-all', { method: 'POST', headers: { 'X-CSRF-Token': csrf, 'Content-Type': 'application/json' }, body: '{}' });
      if (response.ok) {
        if (typeof window.loadCustomerNotifications === 'function') await window.loadCustomerNotifications();
        else await refreshNotifications();
      }
    });
    refreshNotifications();
  }
})();
