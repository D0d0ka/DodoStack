(() => {
  const file = document.querySelector('input[name="file"]');
  const status = document.getElementById('metadata-status');
  if (!file || !status) return;
  const form = file.form;
  const fields = ['title', 'author', 'description'];
  const automatic = new Map();
  let controller;
  let revision = 0;
  file.addEventListener('change', async () => {
    controller?.abort();
    const current = ++revision;
    if (!file.files.length) return;
    const selected = file.files[0];
    for (const name of fields) {
      const input = form.elements[name];
      if (automatic.has(name) && input.value === automatic.get(name)) input.value = '';
    }
    automatic.clear();
    status.textContent = 'Reading book details… You can continue entering your own details.';
    if (selected.size > 64 * 1024 * 1024) {
      status.textContent = 'This file exceeds the 64 MB upload limit.';
      return;
    }
    controller = new AbortController();
    const body = new FormData();
    body.append('file', selected);
    body.append('csrf_token', form.elements.csrf_token.value);
    try {
      const response = await fetch(status.dataset.inspectUrl, {method: 'POST', body, signal: controller.signal});
      if (!response.ok) throw new Error('inspection');
      const result = await response.json();
      if (current !== revision) return;
      for (const name of fields) {
        const input = form.elements[name];
        if (!input.value.trim() && result.metadata?.[name]) {
          input.value = result.metadata[name].slice(0, input.maxLength);
          automatic.set(name, input.value);
        }
      }
      status.textContent = result.error
        ? 'Available details filled in. You can add or change details before uploading.'
        : 'Book details filled in. Review or change them before uploading.';
    } catch (error) {
      if (error.name === 'AbortError' || current !== revision) return;
      status.textContent = 'Details could not be detected. You can still upload; the filename will be used if the title is blank.';
    }
  });
})();
