'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const base = document.body.dataset.base;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const state = {projects: [], connections: [], project: null, chat: null, run: null,
    cursor: 0, events: new Map(), attachments: new Set(), caps: null, review: null,
    fileRevision: 'new', polling: false, lastHeartbeat: 0, heartbeatError: false,
    templates: [], modelByConnection: new Map(), modelLoads: new Map(), modelErrors: new Map(), currentConnection: '', deviceLogin: null,
    pending: [], deciding: false};
  const active = new Set(['queued', 'running', 'waiting', 'pausing', 'cancelling']);
  const resumable = new Set(['paused', 'interrupted']);
  let noticeTimer, capabilityTimer, loginTimer;
  let projectSelection = 0, chatSelection = 0, deletion = null;
  const narrowLayout = window.matchMedia('(max-width: 760px)');
  function showSidebar(open) {
    document.body.classList.toggle('sidebar-open', open);
    document.body.classList.toggle('sidebar-collapsed', !open);
    $('sidebar-toggle').setAttribute('aria-expanded', String(open));
    $('studio-sidebar').inert = !open;
    document.querySelector('.workspace').inert = open && narrowLayout.matches;
    $('file-panel').inert = open && narrowLayout.matches;
    $('sidebar-backdrop').hidden = !open || !narrowLayout.matches;
  }
  function closeMobileSidebar() {
    if (narrowLayout.matches) { showSidebar(false); $('conversation-scroll').focus({preventScroll: true}); }
  }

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
    $('prompt').disabled = !state.chat;
    $('send').disabled = !state.chat || Boolean(busy()) || !$('prompt').value.trim();
    $('prompt').placeholder = busy() ? 'Draft your next message while the agent works…' : 'Ask for a feature, describe a fix, or share an idea…';
    $('approval').disabled = Boolean(busy());
    $('file-save').disabled = Boolean(busy());
    $('job-panel').hidden = !state.run;
    $('job-controls').hidden = !state.run;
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
  function removeButton(kind, item) {
    const button = node('button', '×', 'nav-remove danger');
    button.type = 'button';
    button.setAttribute('aria-label', `Delete ${kind}: ${item.name}`);
    button.title = `Delete ${kind}`;
    button.onclick = () => {
      deletion = {kind, id: item.id};
      $('delete-title').textContent = `Delete ${kind}?`;
      $('delete-name').textContent = item.name;
      $('delete-description').textContent = kind === 'project'
        ? 'This permanently deletes the project source, all its conversations, attachments and job history. Published services remain installed.'
        : 'This permanently deletes the conversation, its attachments and job history. The project source is preserved.';
      $('delete-dialog').showModal();
    };
    return button;
  }
  function clearConversation() {
    ++chatSelection;
    state.chat = null; state.run = null; state.attachments.clear();
    state.cursor = 0; state.events.clear();
    for (const id of ['thread', 'events', 'approvals', 'attachment-list']) $(id).replaceChildren();
    $('stream').textContent = ''; $('prompt').value = ''; resizePrompt();
    renderPending([]);
    $('welcome').hidden = false; $('welcome-create').hidden = false;
    updateControls();
  }
  function clearProject() {
    ++projectSelection;
    state.project = null;
    clearConversation();
    $('project-title').textContent = 'New session';
    $('project-description').textContent = 'Choose a project to begin';
    $('welcome-create').textContent = 'Create your first project';
    $('chats-title').textContent = 'Conversations';
    $('chats').replaceChildren(node('p', 'Choose a project.', 'muted'));
    renderFiles([]);
    $('file-panel').hidden = true;
    $('file-path').value = ''; $('file-content').value = ''; state.fileRevision = 'new';
    renderProjects(); remember();
  }
  function renderProjects() {
    $('projects').replaceChildren();
    for (const project of state.projects) {
      const button = node('button', project.name, state.project?.id === project.id ? 'active' : '');
      button.onclick = action(() => selectProject(project.id));
      const row = node('div', undefined, 'nav-row');
      row.append(button, removeButton('project', project));
      $('projects').append(row);
    }
    if (!state.projects.length) $('projects').append(node('p', 'Your next service starts here.', 'muted'));
  }
  async function loadState() {
    const result = await api('/api/state');
    Object.assign(state, {projects: result.projects, connections: result.connections, canInstall: result.can_install,
      defaults: result.defaults, installed: result.installed, activeRun: result.active_run, templates: result.templates,
      copilotClientId: result.copilot_client_id});
    renderProjects();
    const selected = $('connection').value;
    $('connection').replaceChildren(option('', 'Choose a connection'));
    const editing = $('connection-form').elements.id.value;
    $('connection-edit').replaceChildren(option('', 'Adding a new connection'));
    for (const connection of state.connections) {
      const label = `${connection.name} · ${result.providers[connection.provider]}`;
      $('connection').append(option(connection.id, label));
      $('connection-edit').append(option(connection.id, label));
    }
    $('connection-edit').value = editing;
    $('connection').value = state.connections.some(c => c.id === selected) ? selected : state.connections[0]?.id || '';
    $('project-source').replaceChildren(option('', 'New service from the DodoStack template'));
    for (const service of result.installed) $('project-source').append(option(service.id, service.name));
    $('sandbox-note').textContent = result.sandbox.available ? 'Isolated checks ready' : 'Isolated checks need setup';
    $('sandbox-note').title = result.sandbox.message;
    refreshModels();
    renderConnectionChoices();
    if (!$('connection-form').elements.name.value) applyTemplate($('provider').value);
    if (!$('copilot-client-id').value) $('copilot-client-id').value = result.copilot_client_id;
    if (result.copilot_login) renderDeviceLogin(result.copilot_login);
    updateControls();
  }
  async function selectProject(id, preferredChat) {
    if (state.run && active.has(state.run.state) && state.project?.id !== id) {
      throw new Error('Pause or finish the active job before switching projects.');
    }
    clearProject();
    const selection = ++projectSelection;
    const result = await api(`/api/projects/${id}`);
    if (selection !== projectSelection) return;
    state.project = result.project;
    state.chat = null; state.run = null;
    renderPending([]);
    $('project-title').textContent = result.project.name;
    $('project-description').textContent = 'A private source project · conversations share these files';
    $('welcome').hidden = false;
    $('welcome-create').hidden = false;
    $('welcome-create').textContent = 'Start a conversation';
    $('thread').replaceChildren();
    $('attachments')?.replaceChildren();
    $('attachment-list').replaceChildren();
    renderProjects();
    $('chats-title').textContent = `${result.project.name} · Conversations`;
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
      const row = node('div', undefined, 'nav-row');
      row.append(button, removeButton('conversation', chat));
      $('chats').append(row);
    }
    if (!chats.length) $('chats').append(node('p', 'Start a conversation to build.', 'muted'));
  }
  async function selectChat(id) {
    if (state.run && active.has(state.run.state) && state.chat?.id !== id) {
      throw new Error('Pause or finish the active job before switching conversations.');
    }
    const project = state.project?.id;
    const selection = ++chatSelection;
    const result = await api(`/api/chats/${id}`);
    if (selection !== chatSelection || state.project?.id !== project || result.chat.project_id !== project) return;
    clearConversation();
    state.chat = result.chat;
    state.attachments.clear();
    $('welcome').hidden = result.messages.length > 0 || result.runs.length > 0;
    $('welcome-create').hidden = true;
    $('project-description').textContent = result.chat.name;
    $('thread').replaceChildren();
    for (const message of result.messages) renderMessage(message);
    for (const button of $('chats').querySelectorAll('button[data-id]')) button.classList.toggle('active', button.dataset.id === id);
    renderAttachments(result.attachments);
    state.run = result.runs[0] || null;
    if (state.run && state.connections.some(c => c.id === state.run.connection_id)) {
      $('connection').value = state.run.connection_id;
      refreshModels(state.run.model);
    }
    state.cursor = 0; state.events.clear();
    $('events').replaceChildren(); $('stream').textContent = ''; $('approvals').replaceChildren();
    renderPending([]);
    updateControls(); remember();
    closeMobileSidebar();
    if (state.run) await pollRun();
    $('conversation-scroll').scrollTop = $('conversation-scroll').scrollHeight;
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
  function refreshModels(preferred) {
    const changed = state.currentConnection !== $('connection').value;
    if (state.currentConnection && changed) {
      state.modelByConnection.set(state.currentConnection, $('model').value);
    }
    const selected = preferred ?? (changed ? state.modelByConnection.get($('connection').value) || '' : $('model').value);
    state.currentConnection = $('connection').value;
    const connection = state.connections.find(c => c.id === $('connection').value);
    const models = connection?.models || [];
    const loading = state.modelLoads.has(state.currentConnection);
    $('model').replaceChildren(option('', !connection ? 'Choose a connection first'
      : models.length ? 'Choose a model' : loading ? 'Loading models…' : 'Load models to choose'));
    for (const model of models) $('model').append(option(model.id, model.name && model.name !== model.id ? `${model.name} · ${model.id}` : model.id));
    // Keep an existing conversation's model visible even if discovery no longer lists it.
    if (selected && !models.some(model => model.id === selected)) $('model').append(option(selected, `${selected} (previously selected)`));
    $('model').value = selected || models[0]?.id || '';
    $('model').disabled = !connection || (!models.length && !selected);
    $('models-refresh').disabled = !connection || loading;
    $('models-refresh').textContent = loading ? 'Loading…' : models.length ? 'Refresh' : 'Load models';
    $('model-status').textContent = !connection ? 'Choose a connection to load its models.'
      : loading ? 'Loading available models from this connection…'
      : state.modelErrors.get(connection.id) || (models.length ? `${models.length} models available. Refresh to check for changes.`
        : 'Load this connection’s available models, then choose from the list. No inference request is made.');
    state.caps = null;
    $('verified-tools').checked = false; $('verified-images').checked = false;
    scheduleCapabilities();
  }
  async function loadModels(id) {
    if (!id) throw new Error('Choose a connection first.');
    if (state.modelLoads.has(id)) return state.modelLoads.get(id);
    state.modelErrors.delete(id);
    const pending = api(`/api/connections/${id}/test`, {});
    state.modelLoads.set(id, pending);
    if ($('connection').value === id) refreshModels();
    try {
      const result = await pending;
      const connection = state.connections.find(c => c.id === id);
      if (connection) connection.models = result.models;
      if (!result.models.length) state.modelErrors.set(id, 'This connection returned no models. Check its provider settings and access, then try again.');
      renderConnectionChoices();
      return result;
    } catch (error) {
      state.modelErrors.set(id, error.message);
      throw error;
    } finally {
      state.modelLoads.delete(id);
      if ($('connection').value === id) refreshModels();
    }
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
    $('provider-help').textContent = state.templates.find(t => t.id === provider)?.help || '';
    $('copilot-connect').hidden = provider !== 'copilot';
    $('provider-key-section').hidden = provider === 'copilot';
    $('connection-save').hidden = provider === 'copilot' && !$('connection-form').elements.id.value;
  }
  function applyTemplate(provider) {
    const template = state.templates.find(t => t.id === provider);
    if (!template) return;
    const clientId = $('copilot-client-id').value || state.copilotClientId || '';
    $('connection-form').reset();
    $('copilot-client-id').value = clientId;
    $('connection-form').elements.id.value = '';
    $('connection-edit').value = '';
    $('provider').value = provider;
    const count = state.connections.filter(c => c.provider === provider).length;
    $('connection-form').elements.name.value = template.name + (count ? ` ${count + 1}` : '');
    $('connection-form-title').textContent = `New ${template.name} connection`;
    $('connection-save').textContent = 'Save new connection';
    $('connection-test').disabled = true;
    $('connection-result').textContent = '';
    providerHelp();
  }
  function renderConnectionChoices() {
    $('provider-templates').replaceChildren();
    for (const template of state.templates) {
      const button = node('button', template.name);
      button.type = 'button'; button.dataset.template = template.id;
      button.onclick = () => applyTemplate(template.id);
      $('provider-templates').append(button);
    }
    $('saved-connections').replaceChildren();
    for (const connection of state.connections) {
      const card = node('div', undefined, 'connection-card');
      const description = node('div');
      description.append(node('strong', connection.name));
      const expired = connection.auth_expires && connection.auth_expires * 1000 <= Date.now();
      const template = state.templates.find(t => t.id === connection.provider);
      description.append(node('small', `${template?.name || connection.provider} · ${expired ? 'GitHub sign-in expired' : `${connection.models.length} discovered models`}`, 'muted'));
      const edit = node('button', 'Edit'); edit.type = 'button';
      edit.onclick = () => { $('connection-edit').value = connection.id; $('connection-edit').onchange(); };
      const remove = node('button', 'Remove', 'danger'); remove.type = 'button';
      remove.onclick = () => {
        $('connection-remove-form').elements.id.value = connection.id;
        $('connection-remove-name').textContent = connection.name;
        $('connection-remove-dialog').showModal();
      };
      const buttons = node('div', undefined, 'connection-buttons'); buttons.append(edit, remove);
      card.append(description, buttons); $('saved-connections').append(card);
    }
    if (!state.connections.length) $('saved-connections').append(node('p', 'No connections saved yet. Choose a template below.', 'muted'));
  }
  function renderDeviceLogin(flow) {
    state.deviceLogin = flow;
    clearTimeout(loginTimer);
    $('copilot-login-status').hidden = false;
    const pending = ['pending', 'polling'].includes(flow.state);
    $('copilot-verification').hidden = !pending;
    $('copilot-user-code').textContent = pending ? flow.user_code : '';
    $('copilot-cancel').hidden = !pending;
    $('copilot-login-message').textContent = pending ? 'Open GitHub, enter this code and authorize your OAuth app. Waiting for your confirmation…'
      : flow.state === 'connected' ? 'GitHub connected. Preparing secure Copilot and discovering your models…'
      : `GitHub sign-in ${flow.state.replaceAll('_', ' ')}. Start a new sign-in when ready.`;
    if (pending && $('connections-dialog').open) loginTimer = setTimeout(pollDeviceLogin, Math.max(5, flow.interval) * 1000);
  }
  async function pollDeviceLogin() {
    const flow = state.deviceLogin;
    if (!flow || !$('connections-dialog').open || !['pending', 'polling'].includes(flow.state)) return;
    try {
      const result = await api(`/api/copilot/login/${flow.id}/poll`, {});
      renderDeviceLogin(result);
      if (result.state === 'connected') {
        await loadState(); applyTemplate('copilot');
        $('connection').value = result.connection_id; refreshModels();
        $('connection-result').textContent = 'Preparing Copilot automatically. The first connection may download its official runtime…';
        const models = await loadModels(result.connection_id);
        if (!models.models.length) throw new Error('GitHub connected, but Copilot returned no accessible models. Check subscription access and retry Load models.');
        $('copilot-login-message').textContent = 'GitHub connected. Copilot is ready; select a model in your conversation.';
        $('connection-result').textContent = `${models.models.length} Copilot models loaded. No inference request was made.`;
        notice('Copilot is ready. Your other providers are still saved.');
      }
    } catch (error) {
      if (state.deviceLogin?.state === 'connected') {
        $('copilot-login-message').textContent = 'GitHub authorization is saved. Model discovery needs another attempt; use Load models to retry.';
        $('connection-result').textContent = error.message;
      }
      notice(error.message, true);
      loginTimer = setTimeout(pollDeviceLogin, Math.max(5, flow.interval) * 1000);
    }
  }

  function appendEvent(event) {
    // A row represents a finished step; partial deltas stay out of the timeline.
    if (['delta', 'activity', 'approval'].includes(event.kind)) return;
    if (event.kind === 'assistant' && !event.body.text) return;
    const scroll = $('conversation-scroll'), list = $('events');
    const follow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 120;
    const followList = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    const entry = node('details', undefined, 'event');
    let preview = null;
    let title = event.kind.replaceAll('_', ' ');
    if (event.kind === 'tool_result') {
      let result;
      try { result = JSON.parse(event.body.result); } catch { result = {}; }
      if (!result || typeof result !== 'object') result = {};
      if (!result.error && result.ok !== false) preview = result.preview;
      title = result.summary || `${event.body.name.replaceAll('_', ' ')} · ${result.error || result.ok === false || result.exit_code > 0 ? 'Failed' : 'Completed'}`;
    } else if (event.kind === 'assistant') title = event.body.text.slice(0, 160);
    else if (event.body.message) title = event.body.message;
    entry.append(node('summary', title));
    entry.append(node('pre', JSON.stringify(event.body, null, 2)));
    $('events').append(entry);
    if (preview && state.project && typeof preview.path === 'string' && /\.(svg|png)$/i.test(preview.path)
        && /^[a-f0-9]{64}$/.test(preview.revision)) {
      const figure = node('figure', undefined, 'asset-preview');
      const image = node('img'); image.alt = preview.path;
      image.loading = 'lazy'; image.referrerPolicy = 'same-origin';
      image.src = base + `/api/projects/${encodeURIComponent(state.project.id)}/preview?path=${encodeURIComponent(preview.path)}&revision=${preview.revision}`;
      const caption = node('figcaption', preview.path);
      image.onerror = () => { image.hidden = true; caption.textContent = `${preview.path} · Preview unavailable (file changed or unsupported image)`; };
      image.onload = () => { if (follow) scroll.scrollTop = scroll.scrollHeight; };
      figure.append(image, caption); entry.after(figure);
    }
    while ($('events').children.length > 200) $('events').firstChild.remove();
    if (followList) list.scrollTop = list.scrollHeight;
    if (follow) scroll.scrollTop = scroll.scrollHeight;
  }
  function renderPending(pending) {
    state.pending = state.run?.state === 'waiting' ? pending : [];
    $('approval-tray').hidden = !state.pending.length;
    const tools = state.pending.filter(call => call.name !== 'ask_user');
    $('approve-pending').hidden = !tools.length;
    $('approve-pending').disabled = state.deciding;
    $('approve-pending').textContent = `Approve all shown (${tools.length})`;
    $('approval-title').textContent = tools.length ? 'Review requested actions' : 'Your agent has a question';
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
        const args = node('details'); args.append(node('summary', call.args.path || call.args.command || 'View action details'));
        args.append(node('pre', JSON.stringify(call.args, null, 2))); card.append(args);
        if (event?.preview) { const details = node('details'); details.append(node('summary', 'Change preview'));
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
      state.eventBacklog = result.events.length === 100;
      for (const event of result.events) {
        state.cursor = Math.max(state.cursor, event.id);
        if (event.kind === 'approval') state.events.set(event.body.call_id, event.body);
        appendEvent(event);
      }
      renderPending(result.pending); updateControls();
      if (active.has(state.run.state) && Date.now() - state.lastHeartbeat > 10000) {
        await api(`/api/runs/${id}/heartbeat`, {}); state.lastHeartbeat = Date.now();
      }
      if (state.run?.id !== id) return;
      if (previousState !== state.run.state && !active.has(state.run.state)) {
        const projectId = state.project?.id, chatId = state.chat?.id;
        const chat = await api(`/api/chats/${chatId}`);
        if (state.run?.id !== id || state.chat?.id !== chatId) return;
        $('thread').replaceChildren(); chat.messages.forEach(renderMessage);
        const project = await api(`/api/projects/${projectId}`);
        if (state.project?.id !== projectId) return;
        renderFiles(project.files);
      }
      state.heartbeatError = false;
    } catch (error) {
      if (state.run?.id !== id) return;
      if (!state.heartbeatError) notice(error.message + ' Reconnecting…', true);
      state.heartbeatError = true;
    } finally { state.polling = false; }
  }

  for (const button of document.querySelectorAll('[data-close]')) button.onclick = () => button.closest('dialog').close();
  $('new-project').onclick = () => $('project-dialog').showModal();
  $('welcome-create').onclick = () => (state.project ? $('chat-dialog') : $('project-dialog')).showModal();
  $('sidebar-toggle').onclick = () => showSidebar($('sidebar-toggle').getAttribute('aria-expanded') !== 'true');
  $('sidebar-backdrop').onclick = () => { showSidebar(false); $('sidebar-toggle').focus(); };
  narrowLayout.addEventListener('change', event => showSidebar(!event.matches));
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && narrowLayout.matches && document.body.classList.contains('sidebar-open')) {
      showSidebar(false); $('sidebar-toggle').focus();
    }
  });
  showSidebar(!narrowLayout.matches);
  $('new-chat').onclick = () => $('chat-dialog').showModal();
  $('connections-open').onclick = () => { $('connections-dialog').showModal(); if (state.deviceLogin) renderDeviceLogin(state.deviceLogin); };
  $('provider').onchange = () => { if ($('connection-form').elements.id.value) providerHelp(); else applyTemplate($('provider').value); };
  $('connection-new').onclick = () => applyTemplate($('provider').value);
  $('copilot-manual').onclick = () => { $('provider-key-section').hidden = false; $('connection-save').hidden = false; };
  $('copilot-start').onclick = action(async () => {
    if (!$('copilot-client-id').value.trim()) $('copilot-app-settings').open = true;
    const flow = await api('/api/copilot/login', {name: $('connection-form').elements.name.value,
      client_id: $('copilot-client-id').value.trim(), connection_id: $('connection-form').elements.id.value});
    renderDeviceLogin(flow);
  });
  $('copilot-cancel').onclick = action(async () => {
    if (state.deviceLogin) renderDeviceLogin(await api(`/api/copilot/login/${state.deviceLogin.id}/cancel`, {}));
  });
  $('connection').onchange = () => refreshModels();
  $('model').onchange = () => {
    state.modelByConnection.set($('connection').value, $('model').value);
    $('verified-tools').checked = false; $('verified-images').checked = false;
    scheduleCapabilities();
  };
  $('models-refresh').onclick = action(() => loadModels($('connection').value));
  $('approve-pending').onclick = action(async () => {
    if (state.deciding || !state.run) return;
    const ids = state.pending.filter(call => call.name !== 'ask_user').map(call => call.id);
    if (!ids.length) return;
    state.deciding = true; $('approve-pending').disabled = true;
    try { await api(`/api/runs/${state.run.id}/approve-pending`, {call_ids: ids}); await pollRun(); }
    finally { state.deciding = false; $('approve-pending').disabled = false; }
  });
  function resizePrompt() {
    $('prompt').style.height = 'auto';
    $('prompt').style.height = `${Math.min(112, Math.max(38, $('prompt').scrollHeight))}px`;
    $('prompt-count').textContent = `${$('prompt').value.length.toLocaleString()} / 32,000`;
    updateControls();
  }
  $('prompt').addEventListener('input', resizePrompt);
  $('prompt').addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      if (!$('send').disabled) $('composer').requestSubmit($('send'));
    }
  });
  $('approval').onchange = () => {
    $('approval-policy').textContent = $('approval').value === 'auto'
      ? 'All tool actions run automatically within this project. Questions still wait for your answer.'
      : $('approval').value === 'all' ? 'Every tool action needs your approval.'
      : 'Reads run automatically. Changes and checks need approval.';
  };
  $('connection-remove-form').onsubmit = action(async () => {
    const id = $('connection-remove-form').elements.id.value;
    const result = await api(`/api/connections/${id}/remove`, {confirmed: true});
    state.modelByConnection.delete(id); state.modelErrors.delete(id);
    if ($('connection-form').elements.id.value === id) applyTemplate($('provider').value);
    $('connection-remove-dialog').close();
    await loadState();
    notice(result.message);
  });
  $('delete-form').onsubmit = action(async () => {
    if (!deletion) return;
    const target = deletion;
    const projectId = state.project?.id, chatId = state.chat?.id;
    await api(`/api/${target.kind === 'project' ? 'projects' : 'chats'}/${target.id}/remove`, {confirmed: true});
    $('delete-dialog').close(); deletion = null;
    if (target.kind === 'project' && projectId === target.id) clearProject();
    if (target.kind === 'conversation' && chatId === target.id) clearConversation();
    await loadState();
    if (target.kind === 'project' && projectId === target.id) {
      if (state.projects.length) await selectProject(state.projects[0].id);
    } else if (target.kind === 'conversation' && state.project?.id === projectId) {
      await selectProject(projectId, target.kind === 'conversation' && chatId === target.id ? undefined : chatId);
    }
    notice(target.kind === 'project' ? 'Project deleted.' : 'Conversation deleted.');
  });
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
    const connection = state.connections.find(c => c.id === $('connection-edit').value);
    if (connection) {
      $('connection-form').reset();
      $('copilot-client-id').value = connection.auth_client_id || state.copilotClientId || '';
      for (const key of ['id', 'name', 'provider', 'endpoint']) $('connection-form').elements[key].value = connection[key];
      providerHelp(); $('provider-endpoint').value = connection.endpoint;
      $('connection-form-title').textContent = `Editing ${connection.name}`;
      $('connection-save').textContent = 'Save changes';
    } else applyTemplate($('provider').value);
    $('connection-test').disabled = !connection;
    $('connection-result').textContent = '';
  };
  $('connection-form').onsubmit = action(async () => {
    const data = Object.fromEntries(new FormData($('connection-form')));
    $('connection-form').elements.key.value = '';
    const result = await api('/api/connections', data);
    await loadState(); applyTemplate(data.provider);
    $('connection').value = result.id; refreshModels(); notice('Connection saved. Use Load models beside the model picker to choose a model, or add another provider.');
  });
  $('connection-test').onclick = action(async () => {
    $('connection-result').textContent = 'Checking model access…';
    try {
      const result = await loadModels($('connection-edit').value);
      $('connection-result').textContent = result.message + '\n\n' + result.models.map(m => m.id).join('\n');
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
    if (!state.chat || busy()) throw new Error('Finish or cancel the current job before sending this draft.');
    const result = await api(`/api/chats/${state.chat.id}/runs`, {
      connection_id: $('connection').value, model: $('model').value.trim(), prompt: $('prompt').value,
      approval: $('approval').value, attachments: [...state.attachments],
      verified: $('verified-tools').checked ? {images: $('verified-images').checked} : null
    });
    $('prompt').value = '';
    resizePrompt();
    $('welcome').hidden = true;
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
  setInterval(() => { if (state.run && (active.has(state.run.state) || state.eventBacklog)) pollRun(); }, 1200);
  action(async () => {
    await loadState();
    let saved;
    try { saved = JSON.parse(sessionStorage.getItem('vibe-selection')); } catch {}
    if (state.activeRun) await selectProject(state.activeRun.project_id, state.activeRun.chat_id);
    else if (state.projects.some(p => p.id === saved?.project)) await selectProject(saved.project, saved.chat);
    else if (state.projects.length) await selectProject(state.projects[0].id);
  })();
})();
