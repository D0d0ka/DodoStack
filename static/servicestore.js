(() => {
  const search = document.querySelector('#store-search');
  if (!search) return;
  const cards = [...document.querySelectorAll('[data-store-tags]')];
  const filters = [...document.querySelectorAll('[data-store-filter]')];
  const touchBrowsing = window.matchMedia('(hover: none), (pointer: coarse)');
  let activeCard = null;
  let scrollFrame = null;
  const updateScrollCard = () => {
    scrollFrame = null;
    let next = null;
    if (touchBrowsing.matches) {
      const height = window.innerHeight;
      const line = height * .4;
      let closest = Infinity;
      cards.forEach(card => {
        if (card.hidden) return;
        const rect = card.getBoundingClientRect();
        if (rect.bottom < height * .15 || rect.top > height * .85) return;
        const distance = Math.max(rect.top - line, line - rect.bottom, 0);
        if (distance < closest) {
          closest = distance;
          next = card;
        }
      });
    }
    if (activeCard !== next) {
      activeCard?.classList.remove('is-scroll-active');
      next?.classList.add('is-scroll-active');
      activeCard = next;
    }
  };
  const scheduleScrollCard = () => {
    if (scrollFrame === null) scrollFrame = window.requestAnimationFrame(updateScrollCard);
  };
  document.querySelectorAll('.store-grid').forEach(grid => grid.classList.add('store-enhanced'));
  window.addEventListener('scroll', scheduleScrollCard, {passive: true});
  window.addEventListener('resize', scheduleScrollCard);
  touchBrowsing.addEventListener('change', scheduleScrollCard);
  scheduleScrollCard();
  let filter = 'all';
  const update = () => {
    const query = search.value.trim().toLocaleLowerCase();
    let visible = 0;
    cards.forEach(card => {
      card.hidden = !(filter === 'all' || card.dataset.storeTags.split(' ').includes(filter)) ||
        !card.dataset.storeSearch.toLocaleLowerCase().includes(query);
      if (!card.hidden) visible++;
    });
    document.querySelector('#store-empty').hidden = visible > 0;
    scheduleScrollCard();
  };
  search.addEventListener('input', update);
  filters.forEach(button => button.addEventListener('click', () => {
    filter = button.dataset.storeFilter;
    filters.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    update();
  }));
  const warning = document.querySelector('#publisher-warning');
  if (warning) warning.scrollIntoView({block: 'center'});
})();
