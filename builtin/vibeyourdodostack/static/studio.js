'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const base = document.body.dataset.base;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const state = {projects: [], connections: [], project: null, chat: null, run: null,
    cursor: 0, events: new Map(), attachments: new Set(), caps: null, review: null,
    fileRevision: 'new', polling: false, lastHeartbeat: 0, heartbeatError: false};
  const active = new Set(['queued', 'running', 'waiting', 'pausing', 'cancelling']);
  const resumable = new Set(['paused', 'interrupted']);
  let noticeTimer, capabilityTimer;

  function notice(message, error = false) {
    clearTimeout(noticeTimer);
    $('notice').textContent = message;
    $('notice').classList.toggle('error', error);
    $('notice').hidden = false;
    noticeTimer = setTimeout(() => { $('notice').hidden = true; }, error ? 15000 : 6000);
  }
  async function api(path, data, form) {
    const options = {headers: {'Accept': 'application/json'}, credentials: 'same-origin', cache: 'no-store'};
    if (data !== undefined || form) {
      options.method = 'POST';
      options.headers['X-CSRFToken'] = csrf;
      if (form) options.body = form;
      else { options.headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(data); }
    }
    const response = await fetch(base + path, options);
    let result;
    try { result = await response.json(); }
    catch { throw new Error(response.status === 503 ? 'The workspace is busy. Wait a moment and retry.' : 'The session may have expired. Reload this page and sign in again.'); }
    if (!response.ok) throw new Error(result.error || `Request failed (${response.status}).`);
    return result;
  }
  function action(handler) {
    return async event => {
      event?.preventDefault();
      const button = event?.submitter;
      if (button) button.disabled = true;
      try { await handler(event); }
      catch (error) { notice(error.message || 'The action failed.', true); }
      finally { if (button) button.disabled = false; updateControls(); }
    };
  }
  function node(tag, value, className) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = value;
    if (className) element.className = className;
    return element;
  }
  function option(value, label) { const result = node('option', label); result.value = value; return result; }
  function remember() {
    try { sessionStorage.setItem('vibe-selection', JSON.stringify({project: state.project?.id, chat: state.chat?.id})); } catch {}
  }
  function busy() { return state.run && (active.has(state.run.state) || resumable.has(state.run.state)); }
  function updateControls() {
    $('new-chat').disabled = !state.project;
    $('project-settings').disabled = !state.project || busy();
    $('files-open').disabled = !state.project;
    $('export').hidden = !state.project;
    if (state.project) $('export').href = base + `/api/projects/${state.project.id}/export`;
    $('export').setAttribute('aria-disabled', busy() ? 'true' : 'false');
    $('publish').hidden = !state.project || !state.canInstall;
    $('publish').disabled = Boolean(busy());
    $('prompt').disabled = !state.chat || Boolean(busy());
    $('send').disabled = !state.chat || Boolean(busy());
    $('file-save').disabled = Boolean(busy());
    $('job-panel').hidden = !state.run;
    if (state.run) {
      $('job-status').textContent = `Agent · ${state.run.state}`;
      $('pause').hidden = !active.has(state.run.state);
      $('resume').hidden = !resumable.has(state.run.state);
      $('cancel').hidden = !busy();
      $('job-note').textContent = active.has(state.run.state)
        ? 'Maintenance break is active for other members. Keep this page open; an unattended job pauses after five minutes.'
        : resumable.has(state.run.state) ? 'Maintenance has ended. Review the project before resuming; pending approvals will be requested again.'
        : state.run.state === 'done' ? 'Work finished. Review your files, export the source, or publish a reviewed version.'
        : 'Maintenance has ended. Check the activity log and files before trying again.';
    }
  }
  function renderProjects() {
    $('projects').replaceChildren();
    for (const project of state.projects) {
      const button = node('button', project.name, state.project?.id === project.id ? 'active' : '');
      button.onclick = action(() => selectProject(project.id));
      $('projects').append(button);
    }
    if (!state.projects.length) $('projects').append(node('p', 'Your next service starts here.', 'muted'));
  }
  async function loadState() {
    const result = await api('/api/state');
    Object.assign(state, {projects: result.projects, connections: result.connections, canInstall: result.can_install,
      defaults: result.defaults, installed: result.installed, activeRun: result.active_run});
    renderProjects();
    const selected = $('connection').value;
    $('connection').replaceChildren(option('', 'Choose a connection'));
    $('connection-edit').replaceChildren(option('', 'New connection'));
    for (const connection of state.connections) {
      $('connection').append(option(connection.id, connection.name));
      $('connection-edit').append(option(connection.id, connection.name));
    }
    $('connection').value = state.connections.some(c => c.id === selected) ? selected : state.connections[0]?.id || '';
    $('project-source').replaceChildren(option('', 'New service from the DodoStack template'));
    for (const service of result.installed) $('project-source').append(option(service.id, service.name));
    $('sandbox-note').textContent = result.sandbox.available ? 'Isolated checks ready' : 'Isolated checks need setup';
    $('sandbox-note').title = result.sandbox.message;
    refreshModels();
    providerHelp();
    updateControls();
  }
  async function selectProject(id, preferredChat) {
    if (state.run && active.has(state.run.state) && state.project?.id !== id) {
      throw new Error('Pause or finish the active job before switching projects.');
    }
    const result = await api(`/api/projects/${id}`);
    state.project = result.project;
    state.chat = null; state.run = null;
    $('project-title').textContent = result.project.name;
    $('project-description').textContent = 'A private source project · conversations share these files';
    $('welcome').hidden = false;
    $('welcome-create').textContent = 'Start a conversation';
    $('thread').replaceChildren();
    $('attachments')?.replaceChildren();
    $('attachment-list').replaceChildren();
    renderProjects();
    renderChats(result.chats);
    renderFiles(result.files);
    if (result.chats.length) await selectChat(result.chats.some(c => c.id === preferredChat) ? preferredChat : result.chats[0].id);
    updateControls(); remember();
  }
  function renderChats(chats) {
    $('chats').replaceChildren();
    for (const chat of chats) {
      const button = node('button', chat.name, state.chat?.id === chat.id ? 'active' : '');
      button.dataset.id = chat.id;
      button.onclick = action(() => selectChat(chat.id));
      $('chats').append(button);
    }
    if (!chats.length) $('chats').append(node('p', 'Start a conversation to build.', 'muted'));
  }
  async function selectChat(id) {
    if (state.run && active.has(state.run.state) && state.chat?.id !== id) {
      throw new Error('Pause or finish the active job before switching conversations.');
    }
    const result = await api(`/api/chats/${id}`);
    state.chat = result.chat;
    state.attachments.clear();
    $('welcome').hidden = true;
    $('thread').replaceChildren();
    for (const message of result.messages) renderMessage(message);
    for (const button of $('chats').querySelectorAll('button')) button.classList.toggle('active', button.dataset.id === id);
    renderAttachments(result.attachments);
    state.run = result.runs[0] || null;
    state.cursor = 0; state.events.clear();
    $('events').replaceChildren(); $('stream').textContent = ''; $('approvals').replaceChildren();
    updateControls(); remember();
    if (state.run) await pollRun();
  }
  function renderMessage(message) {
    const card = node('article', undefined, `message ${message.role}`);
    card.append(node('div', message.role === 'assistant' ? 'Development agent' : message.role === 'user' ? 'You' : message.name || 'Tool', 'role'));
    card.append(node('div', message.text || (message.calls?.length ? 'Requested project actions.' : ''), 'message-text'));
    if (message.calls?.length) {
      const details = node('details'); details.append(node('summary', `${message.calls.length} tool request(s)`));
      details.append(node('pre', JSON.stringify(message.calls, null, 2))); card.append(details);
    }
    if (message.attachments?.length) card.append(node('p', message.attachments.map(a => a.name).join(' · '), 'muted'));
    $('thread').append(card);
  }
  function renderAttachments(attachments) {
    $('attachment-list').replaceChildren();
    for (const attachment of attachments) {
      const label = node('label', undefined, 'attachment');
      const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.checked = state.attachments.has(attachment.id);
      checkbox.onchange = () => checkbox.checked ? state.attachments.add(attachment.id) : state.attachments.delete(attachment.id);
      label.append(checkbox);
      if (attachment.mime.startsWith('image/')) {
        const image = document.createElement('img'); image.alt = ''; image.loading = 'lazy';
        image.src = base + `/api/chats/${state.chat.id}/attachments/${attachment.id}`;
        label.append(image);
      }
      label.append(node('span', attachment.name)); $('attachment-list').append(label);
    }
  }
  function renderFiles(files) {
    $('file-list').replaceChildren();
    for (const path of files) {
      const button = node('button', path); button.onclick = action(async () => {
        const result = await api(`/api/projects/${state.project.id}/file?path=${encodeURIComponent(path)}`);
        $('file-path').value = result.path; $('file-content').value = result.content;
        state.fileRevision = result.revision;
      });
      $('file-list').append(button);
    }
  }
  function refreshModels() {
    const connection = state.connections.find(c => c.id === $('connection').value);
    $('models').replaceChildren();
    for (const model of connection?.models || []) $('models').append(option(model.id, model.id));
    if (!$('model').value && connection?.models?.length) $('model').value = connection.models[0].id;
    state.caps = null;
    $('verified-tools').checked = false; $('verified-images').checked = false;
    scheduleCapabilities();
  }
  function scheduleCapabilities() {
    clearTimeout(capabilityTimer);
    state.caps = null;
    $('verify-capabilities').hidden = true;
    capabilityTimer = setTimeout(action(async () => {
      const id = $('connection').value, model = $('model').value.trim();
      if (!id || !model) { $('capabilities').textContent = 'Select a connection and model.'; return; }
      const caps = await api(`/api/connections/${id}/capabilities`, {model});
      if (id !== $('connection').value || model !== $('model').value.trim()) return;
      state.caps = caps;
      const label = value => value === true ? 'yes' : value === false ? 'no' : 'unreported';
      $('capabilities').textContent = `Tools: ${label(caps.tools)} · Images: ${label(caps.images)}. ${caps.source}`;
      $('verify-capabilities').hidden = caps.tools !== null;
    }), 500);
  }
  function providerHelp() {
    const provider = $('provider').value;
    $('provider-endpoint').readOnly = provider !== 'ollama';
    $('provider-endpoint').value = state.defaults?.[provider] || '';
    const help = {
      openai: 'Use an OpenAI API key with model access. API usage is billed separately from ChatGPT subscriptions.',
      anthropic: 'Use an Anthropic API key. A Claude chat subscription does not provide API access.',
      gemini: 'Use a Gemini API key with access to the selected model.',
      ollama: 'No key is needed for the default local server. Other endpoints must first be allowed in the server configuration.',
      ollama_cloud: 'Use an Ollama API key for the official cloud endpoint.',
      copilot: 'Requires the optional official SDK, an isolated Copilot runtime and a supported GitHub token/subscription. This bridge supports text and supervised actions; image input is unavailable. See docs/providers.md.'
    };
    $('provider-help').textContent = help[provider];
  }

  function appendEvent(event) {
    const entry = node('div', undefined, 'event');
    entry.append(node('strong', event.kind.replaceAll('_', ' ')));
    if (event.kind === 'delta') {
      $('stream').textContent += event.body.text;
      $('stream').scrollTop = $('stream').scrollHeight;
      return;
    }
    if (event.kind === 'assistant') $('stream').textContent = '';
    entry.append(node('pre', typeof event.body.message === 'string' ? event.body.message : JSON.stringify(event.body, null, 2)));
    $('events').append(entry);
    while ($('events').children.length > 200) $('events').firstChild.remove();
    $('events').scrollTop = $('events').scrollHeight;
  }
  function renderPending(pending) {
    const visible = new Set(pending.map(call => call.id));
    for (const existing of [...$('approvals').children]) if (!visible.has(existing.dataset.id)) existing.remove();
    if (state.run?.state !== 'waiting') { $('approvals').replaceChildren(); return; }
    for (const call of pending) {
      if ([...$('approvals').children].some(child => child.dataset.id === call.id)) continue;
      const card = node('section', undefined, 'approval-card'); card.dataset.id = call.id;
      const question = call.name === 'ask_user';
      card.append(node('h3', question ? 'Your agent has a question' : `Review: ${call.name.replaceAll('_', ' ')}`));
      const event = state.events.get(call.id);
      if (question) card.append(node('p', call.args.question));
      else {
        card.append(node('pre', JSON.stringify(call.args, null, 2)));
        if (event?.preview) { const details = node('details'); details.open = true; details.append(node('summary', 'Change preview'));
          details.append(node('pre', typeof event.preview === 'string' ? event.preview : JSON.stringify(event.preview, null, 2))); card.append(details); }
      }
      const form = document.createElement('form');
      let answer;
      if (question) { answer = document.createElement('textarea'); answer.required = true; answer.rows = 3; answer.maxLength = 16000; answer.setAttribute('aria-label', 'Your answer'); form.append(answer); }
      const buttons = node('div', undefined, 'buttons');
      for (const choice of question ? ['answer'] : ['approve', 'deny']) {
        const button = node('button', choice === 'answer' ? 'Send answer' : choice === 'approve' ? 'Approve action' : 'Deny action', choice === 'deny' ? 'danger' : 'primary');
        button.type = 'submit'; button.value = choice; buttons.append(button);
      }
      form.append(buttons);
      form.onsubmit = action(async event => {
        await api(`/api/runs/${state.run.id}/decisions/${call.id}`, {action: event.submitter.value, answer: answer?.value || ''});
        card.remove(); await pollRun();
      });
      card.append(form); $('approvals').append(card);
    }
  }
  async function pollRun() {
    if (!state.run || state.polling) return;
    state.polling = true;
    const id = state.run.id;
    try {
      const previousState = state.run.state;
      const result = await api(`/api/runs/${id}?after=${state.cursor}`);
      if (state.run?.id !== id) return;
      state.run = result.run;
      for (const event of result.events) {
        state.cursor = Math.max(state.cursor, event.id);
        if (event.kind === 'approval') state.events.set(event.body.call_id, event.body);
        appendEvent(event);
      }
      renderPending(result.pending); updateControls();
      if (active.has(state.run.state) && Date.now() - state.lastHeartbeat > 10000) {
        await api(`/api/runs/${id}/heartbeat`, {}); state.lastHeartbeat = Date.now();
      }
      if (previousState !== state.run.state && !active.has(state.run.state)) {
        const chat = await api(`/api/chats/${state.chat.id}`);
        $('thread').replaceChildren(); chat.messages.forEach(renderMessage);
        const project = await api(`/api/projects/${state.project.id}`); renderFiles(project.files);
      }
      state.heartbeatError = false;
    } catch (error) {
      if (!state.heartbeatError) notice(error.message + ' Reconnecting…', true);
      state.heartbeatError = true;
    } finally { state.polling = false; }
  }

  for (const button of document.querySelectorAll('[data-close]')) button.onclick = () => button.closest('dialog').close();
  $('new-project').onclick = () => $('project-dialog').showModal();
  $('welcome-create').onclick = () => (state.project ? $('chat-dialog') : $('project-dialog')).showModal();
  $('new-chat').onclick = () => $('chat-dialog').showModal();
  $('connections-open').onclick = () => $('connections-dialog').showModal();
  $('provider').onchange = providerHelp;
  $('connection').onchange = refreshModels;
  $('model').oninput = scheduleCapabilities;
  $('project-source').onchange = () => {
    $('service-id-label').hidden = Boolean($('project-source').value);
    $('service-id').required = !$('project-source').value;
  };
  $('project-form').onsubmit = action(async () => {
    const result = await api('/api/projects', Object.fromEntries(new FormData($('project-form'))));
    $('project-dialog').close(); $('project-form').reset(); await loadState(); await selectProject(result.id);
    $('chat-dialog').showModal();
  });
  $('chat-form').onsubmit = action(async () => {
    const result = await api(`/api/projects/${state.project.id}/chats`, Object.fromEntries(new FormData($('chat-form'))));
    $('chat-dialog').close(); $('chat-form').reset(); await selectProject(state.project.id, result.id);
  });
  $('project-settings').onclick = () => {
    $('settings-form').elements.name.value = state.project.name;
    $('settings-form').elements.instructions.value = state.project.instructions;
    $('settings-dialog').showModal();
  };
  $('settings-form').onsubmit = action(async () => {
    await api(`/api/projects/${state.project.id}/settings`, Object.fromEntries(new FormData($('settings-form'))));
    $('settings-dialog').close(); await loadState(); await selectProject(state.project.id, state.chat?.id);
  });
  $('connection-edit').onchange = () => {
    $('connection-form').reset();
    const connection = state.connections.find(c => c.id === $('connection-edit').value);
    if (connection) {
      for (const key of ['id', 'name', 'provider', 'endpoint']) $('connection-form').elements[key].value = connection[key];
      providerHelp(); $('provider-endpoint').value = connection.endpoint;
    } else providerHelp();
    $('connection-test').disabled = !connection;
    $('connection-result').textContent = '';
  };
  $('connection-form').onsubmit = action(async () => {
    const data = Object.fromEntries(new FormData($('connection-form')));
    $('connection-form').elements.key.value = '';
    const result = await api('/api/connections', data);
    await loadState(); $('connection-edit').value = result.id; $('connection-edit').onchange();
    $('connection').value = result.id; refreshModels(); notice('Connection saved. Test it to list available models.');
  });
  $('connection-test').onclick = action(async () => {
    $('connection-result').textContent = 'Checking model access…';
    try {
      const result = await api(`/api/connections/${$('connection-edit').value}/test`, {});
      $('connection-result').textContent = result.message + '\n\n' + result.models.map(m => m.id).join('\n');
      await loadState();
    } catch (error) { $('connection-result').textContent = error.message; throw error; }
  });
  $('attachment-file').onchange = action(async () => {
    if (!state.chat) throw new Error('Choose a conversation before adding files.');
    for (const file of $('attachment-file').files) {
      const data = new FormData(); data.append('file', file);
      const result = await api(`/api/chats/${state.chat.id}/attachments`, undefined, data);
      state.attachments.add(result.id);
    }
    $('attachment-file').value = '';
    const result = await api(`/api/chats/${state.chat.id}`); renderAttachments(result.attachments);
  });
  $('composer').onsubmit = action(async () => {
    const result = await api(`/api/chats/${state.chat.id}/runs`, {
      connection_id: $('connection').value, model: $('model').value.trim(), prompt: $('prompt').value,
      approval: $('approval').value, attachments: [...state.attachments],
      verified: $('verified-tools').checked ? {images: $('verified-images').checked} : null
    });
    $('prompt').value = '';
    state.run = {id: result.id, state: 'queued'}; state.cursor = 0; state.lastHeartbeat = 0;
    $('events').replaceChildren(); $('stream').textContent = ''; state.events.clear();
    updateControls(); await pollRun();
  });
  for (const control of ['pause', 'resume', 'cancel']) $(control).onclick = action(async () => {
    await api(`/api/runs/${state.run.id}/control`, {action: control});
    await pollRun();
  });
  $('files-open').onclick = action(async () => {
    const result = await api(`/api/projects/${state.project.id}`); renderFiles(result.files); $('file-panel').hidden = false;
  });
  $('files-close').onclick = () => { $('file-panel').hidden = true; };
  $('file-path').oninput = () => { state.fileRevision = 'new'; };
  $('file-editor').onsubmit = action(async () => {
    await api(`/api/projects/${state.project.id}/file`, {path: $('file-path').value, content: $('file-content').value, expected: state.fileRevision});
    const file = await api(`/api/projects/${state.project.id}/file?path=${encodeURIComponent($('file-path').value)}`); state.fileRevision = file.revision;
    const result = await api(`/api/projects/${state.project.id}`); renderFiles(result.files); notice('Source file saved.');
  });
  $('export').onclick = event => { if (busy()) { event.preventDefault(); notice('Finish or cancel the job before exporting.', true); } };
  $('publish').onclick = action(async () => {
    const result = await api(`/api/projects/${state.project.id}/review`); state.review = result;
    $('publish-summary').textContent = `${result.action === 'install' ? 'Install' : 'Update'} ${result.service} · reviewed source ${result.revision.slice(0, 12)}`;
    $('publish-warning').textContent = result.warning;
    $('publish-diff').textContent = result.diff || 'No source changes.';
    $('publish-requirements').textContent = result.requirements || 'No additional dependencies declared.';
    $('publish-reviewed').checked = false; $('publish-dialog').showModal();
  });
  $('publish-form').onsubmit = action(async () => {
    const result = await api(`/api/projects/${state.project.id}/publish`, {...state.review, reviewed: $('publish-reviewed').checked});
    location.assign(result.redirect);
  });
  setInterval(() => { if (state.run && active.has(state.run.state)) pollRun(); }, 1200);
  action(async () => {
    await loadState();
    let saved;
    try { saved = JSON.parse(sessionStorage.getItem('vibe-selection')); } catch {}
    if (state.activeRun) await selectProject(state.activeRun.project_id, state.activeRun.chat_id);
    else if (state.projects.some(p => p.id === saved?.project)) await selectProject(saved.project, saved.chat);
    else if (state.projects.length) await selectProject(state.projects[0].id);
  })();
})();
