/* Persistent controls stay mounted while service navigation replaces main. */
(() => {
  const button = document.getElementById('music-push-toggle');
  if (!button || !window.DodoNotifications) return;
  window.DodoNotifications.mount({
    button,
    testButton: document.getElementById('music-push-test'),
    status: document.getElementById('music-push-status'),
    csrfToken: document.querySelector('meta[name=csrf-token]').content,
    name: 'Dodo Music'
  });
})();
