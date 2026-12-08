(() => {
  const search = document.querySelector('#store-search');
  if (!search) return;
  const cards = [...document.querySelectorAll('[data-store-tags]')];
  const filters = [...document.querySelectorAll('[data-store-filter]')];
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
