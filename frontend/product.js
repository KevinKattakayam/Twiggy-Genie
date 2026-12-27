(() => {
  const $ = id => document.getElementById(id);
  const paths = {
    sparkle: '<path d="M12 2c.8 6.2 3.8 9.2 10 10-6.2.8-9.2 3.8-10 10-.8-6.2-3.8-9.2-10-10 6.2-.8 9.2-3.8 10-10Z"/>',
    pin: '<path d="M20 10c0 5-8 11-8 11S4 15 4 10a8 8 0 1 1 16 0Z"/><circle cx="12" cy="10" r="2.5"/>',
    down: '<path d="m6 9 6 6 6-6"/>',
    user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
    bag: '<path d="M4 8h16l1 13H3L4 8Zm4 2V6a4 4 0 0 1 8 0v4"/>',
    arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
    search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>',
    receipt: '<path d="M5 3h14v18l-3.5-2-3.5 2-3.5-2L5 21V3Zm4 5h6m-6 4h6"/>',
    menu: '<path d="M4 3v6a3 3 0 0 0 6 0V3M7 3v18m13-8h-5V8a5 5 0 0 1 5-5v18"/>'
  };

  function icon(name) {
    const element = document.createElement('span');
    element.className = 'icon';
    element.setAttribute('aria-hidden', 'true');
    element.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + paths[name] + '</svg>';
    return element;
  }

  for (const target of document.querySelectorAll('[data-icon]')) target.replaceChildren(icon(target.dataset.icon));

  const views = new Map([...document.querySelectorAll('[data-page]')].map(view => [view.dataset.page, view]));
  const bank = $('component-bank');
  const reviewIds = ['cart-recovery', 'journal-recovery', 'contract-recovery', 'proposal', 'preview'];
  const sharedIds = ['chat-panel', 'cart-panel', 'account', 'settings', 'preference-memory', 'onboarding', 'group-planning', 'order'];
  const routeNames = {
    '/': 'home', '/restaurants': 'restaurants', '/genie': 'genie', '/cart': 'cart',
    '/checkout': 'checkout', '/orders': 'orders', '/group': 'group', '/profile': 'profile',
    '/login': 'login', '/register': 'register', '/start': 'start'
  };
  const titles = {
    home: 'Twiggy Genie', restaurants: 'Restaurants', menu: 'Restaurant menu', genie: 'Genie workspace',
    cart: 'Cart', checkout: 'Checkout', orders: 'Order history', tracking: 'Track order',
    confirmation: 'Order confirmation', group: 'Group order', profile: 'Profile', login: 'Sign in',
    register: 'Create an account', start: 'Guest setup', 'not-found': 'Page not found'
  };
  const accountPages = new Set(['group', 'profile', 'orders']);
  const sessionPages = new Set(['genie', 'cart', 'checkout', 'tracking', 'confirmation']);
  const cuisines = [
    ['Indian', 'indian'], ['South Indian', 'southern'], ['Asian', 'asian'],
    ['Bowls & salads', 'bowls', 'bowl'], ['Italian', 'italian'], ['Desserts', 'dessert', 'dessert']
  ];
  let session;
  let controls;
  let generation = 0;
  let announceNavigation = false;
  let sessionFailed = false;

  function el(tag, value, className) {
    const item = document.createElement(tag);
    if (value != null) item.textContent = value;
    if (className) item.className = className;
    return item;
  }

  function link(value, href, className = 'text-link') {
    const item = el('a', value, className);
    item.href = href;
    return item;
  }

  function route() {
    const path = location.pathname.replace(/\/$/, '') || '/';
    const parts = path.split('/');
    const menu = parts.length === 3 && parts[1] === 'restaurants';
    const order = (parts.length === 3 || (parts.length === 4 && parts[3] === 'confirmation')) && parts[1] === 'orders';
    if (menu || order) {
      try {
        return {page: menu ? 'menu' : parts[3] ? 'confirmation' : 'tracking', id: decodeURIComponent(parts[2])};
      } catch (_) { return {page: 'not-found'}; }
    }
    return {page: Object.hasOwn(routeNames, path) ? routeNames[path] : 'not-found'};
  }

  function here() {
    return location.pathname + location.search;
  }

  function nextPath(fallback) {
    const target = new URLSearchParams(location.search).get('next');
    if (!target || !target.startsWith('/') || target.startsWith('//') || target.includes('\\')) return fallback;
    const url = new URL(target, location.origin);
    if (url.origin !== location.origin || ['/login', '/register', '/start'].includes(url.pathname)) return fallback;
    return url.pathname + url.search;
  }

  function authPath(path, target = here()) {
    return path + '?' + new URLSearchParams({next: target});
  }

  function go(href, {replace = false, focus = true} = {}) {
    const url = new URL(href, location.origin);
    if (url.origin !== location.origin) return;
    if (url.href !== location.href) history[replace ? 'replaceState' : 'pushState'](null, '', url);
    announceNavigation = focus;
    render();
  }

  document.addEventListener('click', event => {
    const anchor = event.target.closest('a[href]');
    if (!anchor || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey || anchor.target || anchor.hasAttribute('download')) return;
    const url = new URL(anchor.href);
    if (url.origin !== location.origin || (!Object.hasOwn(routeNames, url.pathname) && !/^\/(restaurants|orders)\/[^/]+(?:\/confirmation)?$/.test(url.pathname))) return;
    event.preventDefault();
    go(url.href);
  });
  window.addEventListener('popstate', () => { announceNavigation = true; render(); });

  function preferredCity() {
    try { return sessionStorage.getItem('twiggy-browse-city') ?? session?.profile.city ?? ''; }
    catch (_) { return session?.profile.city || ''; }
  }

  function selectedCity(params) {
    return params.has('city') ? params.get('city') : preferredCity();
  }

  function art(name, large = false) {
    const type = name?.toLowerCase() || '';
    const category = /south indian/.test(type) ? 'southern'
      : /indian|punjabi|mughlai/.test(type) ? 'indian'
      : /chinese|asian|thai|korean|japanese/.test(type) ? 'asian'
      : /italian|pizza/.test(type) ? 'italian'
      : /dessert|bakery/.test(type) ? 'dessert'
      : /salad|bowl/.test(type) ? 'bowls' : null;
    const wrap = el('div', null, large ? 'catalog-art menu-art' : 'catalog-art');
    if (!category) {
      wrap.classList.add('art-fallback');
      wrap.append(icon('menu'));
      return wrap;
    }
    const image = el('img');
    image.src = '/assets/images/' + category + '.webp';
    image.alt = '';
    image.loading = large ? 'eager' : 'lazy';
    image.width = 384;
    image.height = 384;
    image.addEventListener('error', () => {
      wrap.classList.add('art-fallback');
      wrap.replaceChildren(icon('menu'));
    }, {once: true});
    wrap.append(image, el('span', 'Cuisine illustration', 'art-caption'));
    return wrap;
  }

  function browseLink(params = {}, hash = '') {
    const query = new URLSearchParams(params).toString();
    return '/restaurants' + (query ? '?' + query : '') + hash;
  }

  for (const [label, category, query] of cuisines) {
    const card = link('', browseLink({q: query || label}), 'cuisine-card');
    const image = el('img');
    image.src = '/assets/images/' + category + '.webp';
    image.alt = '';
    image.width = 384;
    image.height = 384;
    card.append(image, el('strong', label), icon('arrow'));
    $('cuisine-grid').append(card);
  }

  function highlight(dish, restaurant) {
    const result = el('li');
    result.append(link(dish.name, menuPath(restaurant) + '#dish-' + encodeURIComponent(dish.id)), el('span', money(dish.price_paise)));
    return result;
  }

  function money(paise) {
    return Number.isInteger(paise) && paise >= 0
      ? new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR', minimumFractionDigits: paise % 100 ? 2 : 0}).format(paise / 100)
      : 'Price unavailable';
  }

  function menuPath(restaurant) {
    return '/restaurants/' + encodeURIComponent(restaurant.id);
  }

  function venueCard(restaurant) {
    const card = el('article', null, 'venue-card');
    const visual = link('', menuPath(restaurant), 'venue-visual');
    visual.setAttribute('aria-label', 'See the menu for ' + restaurant.name);
    visual.append(art(restaurant.cuisine));
    const content = el('div', null, 'venue-content');
    const meta = [restaurant.cuisine, restaurant.city].filter(Boolean);
    if (Number.isFinite(restaurant.rating) && restaurant.rating > 0) meta.push('★ ' + restaurant.rating + ' listed');
    const heading = el('h3');
    heading.append(link(restaurant.name, menuPath(restaurant)));
    content.append(heading, el('p', meta.join(' · '), 'fine'));
    if (restaurant.highlights.length) {
      const dishes = el('ul', null, 'menu-highlights');
      for (const dish of restaurant.highlights) dishes.append(highlight(dish, restaurant));
      content.append(dishes);
    }
    card.append(visual, content);
    return card;
  }

  async function catalog(url, signal) {
    const response = await fetch('/api/catalog/restaurants' + url, {signal});
    if (!response.ok) {
      const error = new Error(response.status === 404 ? 'This restaurant is no longer listed.' : 'The catalog could not load.');
      throw error;
    }
    return response.json();
  }

  const filters = $('catalog-filters');
  function fillSelect(select, values, label, value) {
    const options = [...new Set([...values, ...(value ? [value] : [])])];
    select.replaceChildren(new Option(label, ''), ...options.map(item => new Option(item, item)));
    select.value = value;
  }

  filters.onsubmit = event => {
    event.preventDefault();
    const values = new FormData(filters);
    const query = new URLSearchParams({city: values.get('city')});
    for (const key of ['cuisine', 'q']) if (values.get(key).trim()) query.set(key, values.get(key).trim());
    try { sessionStorage.setItem('twiggy-browse-city', values.get('city')); } catch (_) {}
    go(browseLink(query));
  };
  filters.elements.city.onchange = () => {
    filters.elements.cuisine.value = '';
    filters.requestSubmit();
  };
  filters.elements.cuisine.onchange = () => filters.requestSubmit();

  function loadError(root, error) {
    root.replaceChildren(el('p', error.message, 'empty-state'));
    const retry = el('button', 'Try again', 'secondary');
    retry.onclick = render;
    root.append(retry);
  }

  async function renderCatalog(page, signal) {
    const params = new URLSearchParams(location.search);
    const city = selectedCity(params);
    const search = new URLSearchParams({city});
    const home = page === 'home';
    const root = $(home ? 'home-results' : 'browse-results');
    root.replaceChildren(el('p', 'Loading restaurants…', 'empty-state'));
    if (!home) {
      $('catalog-pages').replaceChildren();
      $('browse-summary').textContent = '';
      filters.elements.q.value = params.get('q') || '';
      for (const key of ['cuisine', 'q', 'offset']) if (params.get(key)) search.set(key, params.get(key));
    }
    try {
      const data = await catalog('?' + search, signal);
      if (signal.aborted) return;
      $('catalog-cities').replaceChildren(...data.cities.map(city => new Option(city, city)));
      if (!home) {
        fillSelect(filters.elements.city, data.cities, 'All catalog cities', city);
        fillSelect(filters.elements.cuisine, data.cuisines, 'All cuisines', params.get('cuisine') || '');
        $('browse-summary').textContent = city ? 'Listed restaurants in ' + city : 'Showing all catalog cities';
        const offset = Number(search.get('offset') || 0);
        if (offset > 0) {
          search.set('offset', Math.max(0, offset - 18));
          $('catalog-pages').append(link('← Previous page', browseLink(search), 'secondary'));
        }
        if (data.next_offset != null) {
          search.set('offset', data.next_offset);
          $('catalog-pages').append(link('Next page →', browseLink(search), 'secondary'));
        }
      } else {
        $('local-caption').textContent = city ? 'Listed restaurants and dishes in ' + city + '.' : 'Discover listed restaurants and dishes.';
      }
      const matches = home ? data.restaurants.slice(0, 3) : data.restaurants;
      root.replaceChildren(...matches.map(venueCard));
      if (!matches.length) root.append(el('p', 'No restaurants match these filters. Try another city, cuisine, or search.', 'empty-state'));
    } catch (error) {
      if (!signal.aborted) loadError(root, error);
    }
  }

  async function renderPersonalDiscovery(signal) {
    const root = $('personal-discovery');
    root.hidden = true;
    if (!session?.account) return;
    try {
      const usual = await controls.readUsual();
      if (signal.aborted || !usual) return;
      const copy = el('div');
      copy.append(el('h2', 'Your usual'), el('p', usual.quantity + ' × ' + usual.name + ' · From your simulated order history'));
      root.replaceChildren(icon('receipt'), copy, link('View order history', '/orders', 'secondary'));
      root.hidden = false;
    } catch (_) { /* Personalized discovery is optional. */ }
  }

  function dishCard(dish, restaurant) {
    const card = el('article', null, 'menu-dish');
    card.id = 'dish-' + dish.id;
    const body = el('div');
    const diet = {veg: 'Vegetarian', egg: 'Egg', meat: 'Non-vegetarian'}[dish.kind] || 'Diet unknown';
    body.append(el('p', dish.jain_friendly === true ? diet + ' · Jain listed' : diet, 'dish-label'),
      el('h3', dish.name), el('p', money(dish.price_paise), 'dish-price'));
    body.append(el('p', !Array.isArray(dish.allergens) ? 'Allergen information unavailable'
      : (dish.allergens.length ? 'Listed allergens: ' + dish.allergens.join(', ') : 'No allergens listed'), 'fine'));
    if (Number.isInteger(dish.spice_level) && dish.spice_level >= 1 && dish.spice_level <= 5)
      body.append(el('p', 'Listed spice ' + dish.spice_level + '/5', 'fine'));
    card.append(body);
    const actions = el('div', null, 'menu-actions');
    if (dish.available === true && restaurant.open === true && Number.isInteger(dish.price_paise) && dish.price_paise >= 0) {
      if (session) {
        const add = el('button', 'Add to cart', 'secondary');
        add.type = 'button';
        add.setAttribute('aria-label', 'Add ' + dish.name + ' to cart');
        add.onclick = async () => {
          add.disabled = true;
          try { await controls.addDish(dish.id); }
          finally { add.disabled = false; }
        };
        actions.append(add);
        if (session.account && controls.hasGroup()) {
          const group = el('button', 'Add to group', 'text-button');
          group.type = 'button';
          group.onclick = async () => {
            group.disabled = true;
            try { await controls.addGroupDish(dish.id); }
            finally { group.disabled = false; }
          };
          actions.append(group);
        }
      } else actions.append(link('Set up to order', authPath('/start'), 'secondary'));
    } else actions.append(el('span', dish.available === false || restaurant.open === false ? 'Listed unavailable' : 'Ordering unavailable', 'fine'));
    card.append(actions);
    return card;
  }

  async function renderMenu(id, signal, focus) {
    const root = $('menu-results');
    root.replaceChildren(el('p', 'Loading menu…', 'empty-state'));
    try {
      const restaurant = await catalog('/' + encodeURIComponent(id), signal);
      if (signal.aborted) return;
      const head = el('div', null, 'menu-heading');
      const copy = el('div', null, 'page-heading');
      const heading = el('h1', restaurant.name);
      heading.tabIndex = -1;
      const details = [restaurant.cuisine, restaurant.city].filter(Boolean);
      if (Number.isFinite(restaurant.rating) && restaurant.rating > 0) details.push('★ ' + restaurant.rating + ' listed');
      copy.append(heading, el('p', details.join(' · ')));
      const ask = link('Find a meal with Genie', '/genie', 'secondary');
      copy.append(ask);
      head.append(copy, art(restaurant.cuisine, true));
      const dishes = el('div', null, 'menu-grid');
      for (const dish of restaurant.dishes) {
        controls?.rememberDish(dish);
        dishes.append(dishCard(dish, restaurant));
      }
      if (!restaurant.dishes.length) dishes.append(el('p', 'No dishes are listed for this restaurant.', 'empty-state'));
      root.replaceChildren(head, el('h2', 'Menu'), el('p', 'Prices and availability come from the catalog. Live stock is unknown. Cross-contact cannot be ruled out.', 'fine'), dishes);
      if (focus) heading.focus({preventScroll: true});
      if (location.hash.startsWith('#dish-')) {
        try { $(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView({block: 'center'}); } catch (_) {}
      }
    } catch (error) {
      if (!signal.aborted) loadError(root, error);
    }
  }

  const chat = $('chat-panel');
  const composer = $('composer');
  const tools = el('details', null, 'chat-tools');
  tools.append(el('summary', 'Search tools & decision evidence'));
  for (const activity of chat.querySelectorAll(':scope > .activity')) {
    if (!['preference-memory', 'group-planning', 'voice-controls'].includes(activity.id)) tools.append(activity);
  }
  $('chat-tools').append(tools);
  const chatFooter = el('div', null, 'chat-footer');
  chatFooter.append(chat.querySelector('.quick-prompts'), composer, $('voice-controls'), chat.lastElementChild);
  $('recommendations').before(chatFooter);

  function mount(view) {
    for (const id of sharedIds) {
      const current = $(id);
      const slot = view?.querySelector('[data-slot="' + id + '"]');
      const destination = slot || bank;
      if (current.parentElement !== destination) destination.append(current);
    }
    if (view?.dataset.page === 'genie') $('session-context').append($('location-mode'));
    else bank.append($('location-mode'));
    const reviews = view?.querySelector('[data-slot="reviews"]');
    for (const id of reviewIds) {
      if ($(id).parentElement !== (reviews || bank)) (reviews || bank).append($(id));
    }
    if (!reviews) {
      for (const id of reviewIds.slice(0, 3)) $('recovery-slot').append($(id));
    }
    if (controls?.recovering()) $('recovery-slot').append($('order'));
    else if (view?.dataset.page !== 'tracking') bank.append($('order'));
  }

  function gate(page) {
    const root = $('route-gate');
    root.hidden = false;
    if (session === undefined) {
      root.replaceChildren(el('p', 'Checking your session…', 'empty-state'));
      return;
    }
    const needsAccount = accountPages.has(page);
    const title = sessionFailed ? 'Your session could not load' : needsAccount
      ? (page === 'group' ? 'Order together' : titles[page]) : titles[page];
    const heading = el('h1', title);
    heading.tabIndex = -1;
    const top = el('div', null, 'page-heading');
    top.append(heading);
    const panel = el('div', null, 'panel gate-panel');
    panel.append(icon(page === 'genie' ? 'sparkle' : 'user'), el('h2', sessionFailed ? 'Try connecting again' : needsAccount ? 'Sign in to continue' : 'Set up your first meal'));
    panel.append(el('p', needsAccount ? 'Use an account to save preferences, view order history, and collaborate on group orders.'
      : 'Choose your city, diet, and budget to explore with Genie and try a simulated order.'));
    const actions = el('div', null, 'actions');
    if (sessionFailed) {
      const retry = el('button', 'Retry session', 'primary');
      retry.onclick = () => location.reload();
      actions.append(retry);
    } else {
      if (!needsAccount) actions.append(link('Continue as a guest', authPath('/start'), 'primary'));
      actions.append(link('Sign in', authPath('/login'), needsAccount ? 'primary' : 'secondary'),
        link('Create account', authPath('/register')));
    }
    panel.append(actions);
    root.replaceChildren(top, panel);
  }

  let activePage;
  let activeLoad;
  function render() {
    const current = route();
    const {page, id} = current;
    const focus = announceNavigation;
    announceNavigation = false;
    if (session?.account && (page === 'login' || page === 'register')) return go(nextPath('/profile'), {replace: true, focus});
    if (session && page === 'start') return go(nextPath('/genie'), {replace: true, focus});
    const view = views.get(page);
    const blocked = (accountPages.has(page) && !session?.account) || (sessionPages.has(page) && !session);
    const version = ++generation;
    activeLoad?.abort();
    activeLoad = new AbortController();
    const signal = activeLoad.signal;
    if (activePage === 'tracking' && page !== 'tracking') controls?.stopTracking();
    activePage = page;
    for (const item of views.values()) item.hidden = item !== view || blocked;
    $('route-gate').hidden = !blocked;
    mount(blocked ? null : view);
    for (const nav of document.querySelectorAll('.top-nav a, .top-actions a')) {
      if (nav.pathname === location.pathname || (page === 'menu' && nav.pathname === '/restaurants')) nav.setAttribute('aria-current', 'page');
      else nav.removeAttribute('aria-current');
    }
    document.title = page === 'home' ? titles.home : titles[page] + ' · Twiggy Genie';
    document.body.dataset.route = page;
    document.body.classList.toggle('signed-in', Boolean(session?.account));
    $('profile-link').hidden = !session?.account;
    const latest = $('latest-order');
    latest.hidden = !session?.order_id;
    if (session?.order_id) latest.href = '/orders/' + encodeURIComponent(session.order_id);
    const params = new URLSearchParams(location.search);
    $('header-city').textContent = (page === 'restaurants' ? selectedCity(params) : preferredCity()) || 'Choose a city';

    if (blocked) gate(page);
    else if (page === 'home' || page === 'restaurants') {
      void renderCatalog(page, signal);
      if (page === 'home') void renderPersonalDiscovery(signal);
    }
    else if (page === 'menu') void renderMenu(id, signal, focus);
    else if (page === 'start' && !filters.elements.city.options.length) void loadCities();
    else if (page === 'orders') controls?.loadHistory();
    else if (page === 'profile') {
      populateProfile(false);
      controls?.loadPreferences();
    } else if (page === 'register') {
      populateProfile(true);
      $('signup-toggle').href = authPath('/register', nextPath('/genie'));
      view.querySelector('.auth-alt a').href = authPath('/login', nextPath('/genie'));
    } else if (page === 'login') {
      $('signup-toggle').href = authPath('/register', nextPath('/genie'));
      view.querySelector('.auth-alt a').href = authPath('/start', nextPath('/genie'));
    } else if (page === 'group') {
      const groupId = params.get('id');
      controls?.openGroup(groupId);
    } else if (page === 'tracking' || page === 'confirmation') {
      const root = $(page === 'tracking' ? 'tracking-status' : 'confirmation-result');
      if (page === 'tracking' && !controls.recovering()) {
        controls.stopTracking();
        $('order').hidden = true;
      }
      root.hidden = false;
      root.replaceChildren(el('p', 'Checking order status…'));
      controls?.readOrder(id).then(order => {
        if (version !== generation) return;
        if (page === 'tracking') {
          root.hidden = true;
          controls.showTrackedOrder(order);
        } else {
          const tracking = link('Track this order', '/orders/' + encodeURIComponent(order.order_id), 'primary');
          root.replaceChildren(icon('receipt'), el('h2', 'Simulated order ' + order.state.toLowerCase().replaceAll('_', ' ')),
            el('p', 'No payment was taken and no food will be delivered.'), tracking);
        }
      }).catch(error => {
        if (version === generation) loadError(root, error);
      });
    }
    if (page === 'start') {
      const city = $('entry').elements.city;
      if (!city.value) city.value = preferredCity();
      void loadCities();
    }
    syncCheckout();
    if (focus) {
      window.scrollTo(0, 0);
      if (location.hash === '#location') $('browse-city').focus();
      else (blocked ? $('route-gate') : view)?.querySelector('h1')?.focus({preventScroll: true});
    }
  }

  const profileForm = $('profile-form');
  function populateProfile(register) {
    const fields = $('registration-fields');
    fields.hidden = !register;
    for (const input of fields.querySelectorAll('input')) input.disabled = !register;
    $('settings-heading').textContent = register ? 'Account and meal preferences' : 'Location and dietary preferences';
    $('profile-submit').textContent = register ? 'Create account' : 'Save profile';
    if (register && !profileForm.elements.city.value) profileForm.elements.city.value = preferredCity();
    if (register) void loadCities();
  }

  let cityRequest;
  function loadCities() {
    if (cityRequest || $('catalog-cities').children.length) return cityRequest;
    cityRequest = catalog('?', undefined).then(data => {
      $('catalog-cities').replaceChildren(...data.cities.map(city => new Option(city, city)));
    }).catch(() => {}).finally(() => { cityRequest = null; });
    return cityRequest;
  }

  function syncCheckout() {
    $('checkout-placeholder').hidden = reviewIds.some(id => !$(id).hidden);
  }
  const observer = new MutationObserver(syncCheckout);
  for (const id of reviewIds) observer.observe($(id), {attributes: true, attributeFilter: ['hidden']});

  window.twiggyProduct = {
    go, route, art, link, nextPath, authPath,
    revealTool(panel) {
      panel.open = true;
      tools.open = true;
      if (route().page === 'genie') panel.scrollIntoView({block: 'nearest'});
    },
    mountRecovery() { $('recovery-slot').append($('order')); },
    connect(actions) { controls = actions; },
    setSession(data, failed = false) { session = data; sessionFailed = failed; render(); },
    openCheckout() { if (route().page === 'cart') go('/checkout'); },
    completedOrder(order) {
      if (session) session.order_id = order.order_id;
      go('/orders/' + encodeURIComponent(order.order_id) + '/confirmation');
    }
  };
  render();
})();
