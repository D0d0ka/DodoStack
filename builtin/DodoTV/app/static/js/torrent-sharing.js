document.querySelectorAll('[data-copy-magnet]').forEach((button) => {
  button.addEventListener('click', async () => {
    const input = document.getElementById(button.dataset.copyMagnet);
    try {
      await navigator.clipboard.writeText(input.value);
      button.textContent = 'Copied';
    } catch (_) {
      input.focus();
      input.select();
      button.textContent = 'Select Copy to copy the highlighted magnet';
    }
  });
});
