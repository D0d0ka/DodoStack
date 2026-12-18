const mediaTypeInputs = document.querySelectorAll('[name="media_type"]');
const audioSelect = document.querySelector('[data-audio-select]');
const videoSelect = document.querySelector('[data-video-select]');
const audioLabel = document.querySelector('[data-audio-quality]');
const videoLabel = document.querySelector('[data-video-quality]');
const submitLabel = document.querySelector('[data-submit-label]');

function updateFormat() {
  const video = document.querySelector('[name="media_type"]:checked')?.value === 'video';
  if (audioSelect) audioSelect.disabled = video;
  if (videoSelect) videoSelect.disabled = !video;
  if (audioLabel) audioLabel.hidden = video;
  if (videoLabel) videoLabel.hidden = !video;
  if (audioSelect) audioSelect.hidden = video;
  if (videoSelect) videoSelect.hidden = !video;
  if (submitLabel) submitLabel.textContent = video ? 'Convert to MP4' : 'Convert to MP3';
}

for (const input of mediaTypeInputs) input.addEventListener('change', updateFormat);
updateFormat();

for (const form of document.querySelectorAll('[data-converter]')) {
  form.addEventListener('submit', () => {
    if (!form.reportValidity()) return;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    button.textContent = 'Converting…';
    document.querySelector('[data-working]')?.removeAttribute('hidden');
  });
}

for (const form of document.querySelectorAll('[data-confirm-delete]')) {
  form.addEventListener('submit', (event) => {
    if (!window.confirm('Delete this download?')) event.preventDefault();
  });
}
