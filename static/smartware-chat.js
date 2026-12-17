(() => {
  const launcher = document.getElementById('smartwareChatLauncher');
  const panel = document.getElementById('smartwareChat');
  if (!launcher || !panel) return;
  const closeButton = document.getElementById('smartwareChatClose');
  const form = document.getElementById('smartwareChatForm');
  const input = document.getElementById('smartwareChatInput');
  const messagesEl = document.getElementById('smartwareChatMessages');
  const suggestions = document.getElementById('smartwareChatSuggestions');
  const history = [];
  let busy = false;

  function addMessage(text, kind) {
    const node = document.createElement('p');
    node.className = `chat-message chat-message--${kind}`;
    node.textContent = text;
    messagesEl.appendChild(node);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return node;
  }
  function setOpen(open) {
    panel.hidden = !open;
    launcher.setAttribute('aria-expanded', String(open));
    if (open) input.focus();
  }
  launcher.addEventListener('click', () => setOpen(panel.hidden));
  closeButton.addEventListener('click', () => setOpen(false));
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  suggestions?.querySelectorAll('button').forEach(button => button.addEventListener('click', () => {
    input.value = button.textContent.trim();
    form.requestSubmit();
  }));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || busy) return;
    input.value = '';
    if (suggestions) suggestions.hidden = true;
    addMessage(text, 'user');
    history.push({role:'user', text});
    const waiting = addMessage('', 'assistant chat-typing');
    waiting.setAttribute('aria-label', 'Assistant is responding');
    busy = true;
    form.querySelector('button').disabled = true;
    try {
      const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
      const response = await fetch('/api/chatbot', {
        method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},
        body:JSON.stringify({messages:history.slice(-10)})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'The assistant could not respond.');
      waiting.classList.remove('chat-typing');
      waiting.removeAttribute('aria-label');
      waiting.textContent = data.reply;
      history.push({role:'model', text:data.reply});
    } catch (error) {
      waiting.classList.remove('chat-typing');
      waiting.removeAttribute('aria-label');
      waiting.classList.add('chat-message--error');
      waiting.textContent = error.message || 'The assistant is temporarily unavailable.';
    } finally {
      busy = false;
      form.querySelector('button').disabled = false;
      input.focus();
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  });
})();
