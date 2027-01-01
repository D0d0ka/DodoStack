/* Refresh the administration job list without replacing an unfinished form. */
(() => {
  'use strict';
  const jobs = () => document.getElementById('import-jobs');
  async function refresh() {
    if (!jobs()) return;
    if (!document.hidden) {
      try {
        const response = await fetch(location.href, {credentials: 'same-origin', cache: 'no-store'});
        if (!response.ok || response.redirected) return;
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        const replacement = page.getElementById('import-jobs');
        if (replacement && jobs()) jobs().replaceWith(replacement);
      } catch { /* The native Refresh link remains available. */ }
    }
    schedule();
  }
  function schedule() {
    if (jobs()?.dataset.pending === 'yes') setTimeout(refresh, 4000);
  }
  schedule();
})();
