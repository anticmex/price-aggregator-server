(function () {
    'use strict';

    const logoLink = document.querySelector('.header__logo');
    if (logoLink) {
        logoLink.addEventListener('click', (e) => {
            e.preventDefault();
            sessionStorage.clear();
            localStorage.clear();
            window.location.href = '/';
        });
    }

    const citySection = document.getElementById('citySection');
    const addressSection = document.getElementById('addressSection');
    const searchSection = document.getElementById('searchSection');
    const citySelect = document.getElementById('citySelect');
    const cityConfirm = document.getElementById('cityConfirm');
    const addressInput = document.getElementById('addressInput');
    const addressSuggestions = document.getElementById('addressSuggestions');
    const houseNumberGroup = document.getElementById('houseNumberGroup');
    const houseInput = document.getElementById('houseInput');
    const addressConfirm = document.getElementById('addressConfirm');
    const currentCity = document.getElementById('currentCity');
    const changeCity = document.getElementById('changeCity');
    const searchForm = document.getElementById('searchForm');
    const searchInput = document.getElementById('searchInput');
    const resultsHeader = document.getElementById('resultsHeader');
    const resultsCount = document.getElementById('resultsCount');
    const productsGrid = document.getElementById('productsGrid');
    const emptyState = document.getElementById('emptyState');
    const progressContainer = document.getElementById('progressContainer');
    const progressText = document.getElementById('progressText');
    const warningContainer = document.getElementById('warningContainer');
    const scrollToTopBtn = document.querySelector('.scroll-to-top');
    const localOnlyCheckbox = document.getElementById('localOnlyCheckbox');

    const SESSION_KEY = 'lastSearch';
    const ADDRESS_KEY = 'selectedAddress';
    const POLL_INTERVAL = 2000;
    const TIMEOUT_SEC = 300;
    const CAPTCHA_WAIT_SEC = 30;

    let selectedCity = localStorage.getItem('selectedCity') || '';
    let selectedAddress = localStorage.getItem(ADDRESS_KEY) || '';
    let suggestTimer = null;
    let currentSuggestionIndex = -1;
    let pollingIntervalId = null;
    let searchInProgress = false;

    // --- ЛОГОТИПЫ РИТЕЙЛЕРОВ (с fallback'ами на разный регистр) ---
    const STORE_LOGOS_RAW = {
        'Перекрёсток': '/static/img/perekrestok.svg',
        'Ашан': '/static/img/auchan.svg',
        "О'КЕЙ": '/static/img/okmarket.svg',
        'Лента': '/static/img/lenta.svg',
        'ВкусВилл': '/static/img/vkusvill.svg',
    };

    // Нормализованный маппинг: lowercase + оригинал
    const STORE_LOGOS = {};
    for (const [k, v] of Object.entries(STORE_LOGOS_RAW)) {
        STORE_LOGOS[k.toLowerCase()] = v;
        STORE_LOGOS[k] = v;
    }

    function getLogoUrl(chainName) {
        if (!chainName) return '';
        // Сначала точное совпадение, потом lowercase
        return STORE_LOGOS_RAW[chainName]
            || STORE_LOGOS[chainName.toLowerCase()]
            || '';
    }

    const PLACEHOLDER_SVG = 'data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 width=%27120%27 height=%27120%27 viewBox=%270 0 120 120%27%3E%3Crect width=%27120%27 height=%27120%27 fill=%27%23f0f0f0%27/%3E%3Ctext x=%2750%25%27 y=%2750%25%27 dominant-baseline=%27middle%27 text-anchor=%27middle%27 font-size=%2740%27 fill=%27%23ccc%27%3E%F0%9F%9B%92%3C/text%3E%3C/svg%3E';

    function showWarning(message) {
        if (warningContainer) {
            warningContainer.textContent = message;
            warningContainer.style.setProperty('display', 'flex', 'important');
        }
    }
    function hideWarning() {
        if (warningContainer) {
            warningContainer.style.setProperty('display', 'none', 'important');
        }
    }

    function hasHouseNumber(address) {
        const patterns = [/\b[дД]\s*[\.]?\s*\d+/, /\b[дД][оО][мМ]\s*\d+/, /\b\d+[кК]?\d*$/, /\b\d+[\/\-]\d+/];
        return patterns.some(pattern => pattern.test(address));
    }

    function saveSearchState(query, city, results, total) {
        try { sessionStorage.setItem(SESSION_KEY, JSON.stringify({ query, city, results, total })); } catch(e) {}
    }

    function tryRestoreSearch() {
        try {
            const saved = sessionStorage.getItem(SESSION_KEY);
            if (saved) {
                const state = JSON.parse(saved);
                if (state.query && state.results && state.city) {
                    if (!selectedCity) {
                        selectedCity = state.city;
                        localStorage.setItem('selectedCity', selectedCity);
                    }
                    if (selectedAddress) {
                        searchInput.value = state.query;
                        showSearch(selectedCity);
                        renderResults({ results: state.results, total: state.total });
                        const savedAnchor = sessionStorage.getItem('searchAnchor');
                        if (savedAnchor) {
                            sessionStorage.removeItem('searchAnchor');
                            setTimeout(() => {
                                const el = document.getElementById(savedAnchor);
                                if (el) el.scrollIntoView({ behavior: 'auto', block: 'center' });
                            }, 50);
                        }
                        const savedScroll = sessionStorage.getItem('scrollPosition');
                        if (savedScroll) {
                            setTimeout(() => {
                                window.scrollTo({ top: parseInt(savedScroll), behavior: 'auto' });
                                sessionStorage.removeItem('scrollPosition');
                            }, 100);
                        }
                        return true;
                    }
                }
            }
        } catch(e) {}
        return false;
    }

    function suggestAddress(query) {
        clearTimeout(suggestTimer);
        if (query.length < 2) { addressSuggestions.style.display = 'none'; return; }
        suggestTimer = setTimeout(async () => {
            try {
                const url = `/api/address/suggest?city=${encodeURIComponent(selectedCity)}&q=${encodeURIComponent(query)}`;
                const resp = await fetch(url);
                if (!resp.ok) throw new Error();
                const data = await resp.json();
                renderSuggestions(data.suggestions);
            } catch(e) { addressSuggestions.style.display = 'none'; }
        }, 300);
    }

    function renderSuggestions(suggestions) {
        addressSuggestions.innerHTML = '';
        if (!suggestions || suggestions.length === 0) { addressSuggestions.style.display = 'none'; return; }
        suggestions.forEach((item, idx) => {
            const li = document.createElement('li');
            li.textContent = item.value;
            li.dataset.index = idx;
            li.addEventListener('click', () => selectSuggestion(item));
            addressSuggestions.appendChild(li);
        });
        addressSuggestions.style.display = 'block';
        currentSuggestionIndex = -1;
    }

    function selectSuggestion(item) {
        addressInput.value = item.value;
        selectedAddress = item.value;
        localStorage.setItem(ADDRESS_KEY, item.value);
        addressSuggestions.style.display = 'none';
        if (!hasHouseNumber(item.value)) {
            houseNumberGroup.style.display = 'block';
            houseInput.focus();
        } else {
            houseNumberGroup.style.display = 'none';
            houseInput.value = '';
        }
    }

    addressInput.addEventListener('input', (e) => suggestAddress(e.target.value));
    addressInput.addEventListener('keydown', (e) => {
        const items = addressSuggestions.querySelectorAll('li');
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            if (items.length === 0) return;
            currentSuggestionIndex = Math.min(currentSuggestionIndex + 1, items.length - 1);
            updateActiveItem(items);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            if (items.length === 0) return;
            currentSuggestionIndex = Math.max(currentSuggestionIndex - 1, 0);
            updateActiveItem(items);
        } else if (e.key === 'Enter') {
            e.preventDefault();
            if (currentSuggestionIndex >= 0 && items.length > 0) {
                const active = items[currentSuggestionIndex];
                if (active) active.click();
            } else if (addressInput.value.trim()) {
                const rawAddr = addressInput.value.trim();
                if (!hasHouseNumber(rawAddr)) {
                    houseNumberGroup.style.display = 'block';
                    houseInput.focus();
                } else {
                    selectedAddress = rawAddr;
                    localStorage.setItem(ADDRESS_KEY, rawAddr);
                    addressSection.style.display = 'none';
                    showSearch(selectedCity);
                }
            }
        }
    });

    houseInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            addressConfirm.click();
        }
    });

    function updateActiveItem(items) {
        items.forEach((li, i) => { li.classList.toggle('active', i === currentSuggestionIndex); });
    }

    document.addEventListener('click', (e) => {
        if (!addressSection.contains(e.target)) addressSuggestions.style.display = 'none';
    });

    async function loadCities() {
        try {
            const res = await fetch('/api/cities');
            const data = await res.json();
            citySelect.innerHTML = '<option value="">Выберите город...</option>';
            data.cities.forEach(city => {
                const opt = document.createElement('option');
                opt.value = city;
                opt.textContent = city;
                if (city === selectedCity) opt.selected = true;
                citySelect.appendChild(opt);
            });
        } catch(e) { citySelect.innerHTML = '<option value="">Ошибка загрузки</option>'; }
    }
    loadCities();

    cityConfirm.addEventListener('click', () => {
        const city = citySelect.value;
        if (!city) return;
        selectedCity = city;
        localStorage.setItem('selectedCity', city);
        selectedAddress = '';
        localStorage.removeItem(ADDRESS_KEY);
        addressInput.value = '';
        houseInput.value = '';
        houseNumberGroup.style.display = 'none';
        citySection.style.display = 'none';
        addressSection.style.display = '';
        hideWarning();
        addressInput.focus();
    });

    addressConfirm.addEventListener('click', () => {
        let addr = addressInput.value.trim();
        const house = houseInput.value.trim();
        if (!addr) return;
        if (house && !hasHouseNumber(addr)) { addr += ', д. ' + house; }
        selectedAddress = addr;
        localStorage.setItem(ADDRESS_KEY, addr);
        addressSection.style.display = 'none';
        houseNumberGroup.style.display = 'none';
        hideWarning();
        showSearch(selectedCity);
    });

    function showSearch(city) {
        citySection.style.display = 'none';
        addressSection.style.display = 'none';
        searchSection.style.display = '';
        currentCity.textContent = city;
        searchInput.focus();
    }

    changeCity.addEventListener('click', () => {
        localStorage.removeItem('selectedCity');
        localStorage.removeItem(ADDRESS_KEY);
        sessionStorage.removeItem(SESSION_KEY);
        selectedCity = '';
        selectedAddress = '';
        searchSection.style.display = 'none';
        addressSection.style.display = 'none';
        citySection.style.display = '';
        houseNumberGroup.style.display = 'none';
        houseInput.value = '';
        productsGrid.innerHTML = '';
        resultsHeader.style.display = 'none';
        emptyState.style.display = '';
        searchInput.value = '';
        emptyState.querySelector('.empty-state__text').textContent = 'Введите запрос для поиска товаров';
        emptyState.querySelector('.empty-state__hint').textContent = 'Например: молоко, хлеб, сыр';
        hideProgress();
        stopPolling();
        hideWarning();
    });

    searchForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const query = searchInput.value.trim();
        if (query.length < 2) return;
        await performSearch(query);
    });

    async function performSearch(query) {
        if (searchInProgress) return;
        searchInProgress = true;

        productsGrid.innerHTML = '';
        resultsHeader.style.display = 'none';
        emptyState.style.display = 'none';
        stopPolling();
        hideWarning();
        showProgress('Поиск...');

        const localOnly = localOnlyCheckbox ? localOnlyCheckbox.checked : false;

        try {
            let url = `/api/search?q=${encodeURIComponent(query)}&city=${encodeURIComponent(selectedCity)}&local_only=${localOnly}&address=${encodeURIComponent(selectedAddress)}`;
            let resp = await fetch(url);
            let data = await resp.json();

            if (localOnly) {
                hideProgress();
                if (data.results && data.results.length > 0) {
                    renderResults(data);
                    saveSearchState(query, selectedCity, data.results, data.total);
                } else {
                    emptyState.style.display = '';
                    emptyState.querySelector('.empty-state__text').textContent = 'Ничего не найдено в сохранённых данных';
                    emptyState.querySelector('.empty-state__hint').textContent = 'Снимите галочку для поиска с парсингом';
                }
                searchInProgress = false;
                return;
            }

            // Показываем результаты сразу (если есть)
            if (data.results && data.results.length > 0) {
                renderResults(data);
                saveSearchState(query, selectedCity, data.results, data.total);
            }

            if (data.status === 'no_data' && data.search_session_id) {
                // Есть pending парсеры — запускаем polling
                updateProgress('Запускаем парсинг...');
                startPolling(data.search_session_id, data.pending_retailers || [], query, selectedCity);
                searchInProgress = false;
                return;
            }

            hideProgress();
            if (!data.results || data.results.length === 0) {
                emptyState.style.display = '';
                emptyState.querySelector('.empty-state__text').textContent = 'Ничего не найдено';
            }
        } catch(err) {
            console.error(err);
            hideProgress();
            showError('Ошибка поиска');
        } finally {
            searchInProgress = false;
        }
    }

    function startPolling(sessionId, pendingRetailers, query, city) {
        const startTime = Date.now();
        const retailerTypeMap = { 1: 'perekrestok', 2: 'auchan', 3: 'okey', 4: 'lenta', 5: 'vkusvill' };
        const resolvedRetailers = new Set();
        let isFetchingResults = false;
        let lastResolvedCount = 0;

        const poll = async () => {
            try {
                const statusRes = await fetch(`/api/search/session/${sessionId}/status`);
                if (!statusRes.ok) return;
                const statusData = await statusRes.json();
                const attempts = statusData.attempts || [];

                const attemptMap = {};
                attempts.forEach(att => {
                    const type = retailerTypeMap[att.retailer_id];
                    if (type) attemptMap[type] = att;
                });

                let progressMsg = 'Парсинг: ';
                for (const retailer of pendingRetailers) {
                    const att = attemptMap[retailer];
                    if (!att) {
                        progressMsg += `${retailer}=ожидание... `;
                        continue;
                    }
                    const status = att.status;
                    const updatedAt = new Date(att.updated_at);
                    const secondsSinceUpdate = (Date.now() - updatedAt.getTime()) / 1000;

                    if (status === 'success') {
                        progressMsg += `${retailer}=готово `;
                        resolvedRetailers.add(retailer);
                    } else if (status === 'failed') {
                        let hint = '';
                        switch (att.error_type) {
                            case 'delivery_not_available':
                                hint = ' (доставка недоступна, смените адрес)';
                                break;
                            case 'captcha':
                                hint = ' (капча, попробуйте позже)';
                                break;
                            default:
                                hint = att.error_message ? ` (${att.error_message})` : '';
                        }
                        progressMsg += `${retailer}=ошибка${hint} `;
                        resolvedRetailers.add(retailer);
                    } else if (status === 'captcha') {
                        if (secondsSinceUpdate < CAPTCHA_WAIT_SEC) {
                            progressMsg += `${retailer}=капча (ждём ${Math.ceil(CAPTCHA_WAIT_SEC - secondsSinceUpdate)}с) `;
                        } else {
                            progressMsg += `${retailer}=капча (пропускаем) `;
                            resolvedRetailers.add(retailer);
                        }
                    } else if (status === 'pending' || status === 'running') {
                        progressMsg += `${retailer}=идёт... `;
                    } else {
                        progressMsg += `${retailer}=неизвестно `;
                    }
                }
                updateProgress(progressMsg);

                // --- Промежуточная подгрузка: ТОЛЬКО когда кто-то только что завершился ---
                const currentResolvedCount = resolvedRetailers.size;
                const hasNewResolved = currentResolvedCount > lastResolvedCount;
                lastResolvedCount = currentResolvedCount;

                if (!isFetchingResults && hasNewResolved) {
                    isFetchingResults = true;
                    try {
                        const interimUrl = `/api/search?q=${encodeURIComponent(query)}&city=${encodeURIComponent(city)}&local_only=false&address=${encodeURIComponent(selectedAddress)}`;
                        const interimResp = await fetch(interimUrl);
                        if (interimResp.ok) {
                            const interimData = await interimResp.json();
                            if (interimData.results && interimData.results.length > 0) {
                                productsGrid.innerHTML = '';
                                renderResults(interimData);
                                saveSearchState(query, city, interimData.results, interimData.total);
                                emptyState.style.display = 'none';
                            }
                        }
                    } catch (err) {
                        console.warn('Ошибка промежуточного запроса:', err);
                    } finally {
                        isFetchingResults = false;
                    }
                }

                const backendAllDone = statusData.all_done;
                const elapsed = (Date.now() - startTime) / 1000;
                if (backendAllDone) {
                    stopPolling();
                    const finalUrl = `/api/search?q=${encodeURIComponent(query)}&city=${encodeURIComponent(city)}&local_only=false&address=${encodeURIComponent(selectedAddress)}`;
                    const finalResp = await fetch(finalUrl);
                    const finalData = await finalResp.json();
                    productsGrid.innerHTML = '';
                    if (finalData.results && finalData.results.length > 0) {
                        renderResults(finalData);
                        saveSearchState(query, city, finalData.results, finalData.total);
                        emptyState.style.display = 'none';
                    } else {
                        const deliveryErrors = attempts.filter(a => a.status === 'failed' && a.error_type === 'delivery_not_available');
                        if (deliveryErrors.length === 0) {
                            emptyState.style.display = '';
                            emptyState.querySelector('.empty-state__text').textContent = 'Ничего не найдено';
                        }
                    }

                    const deliveryErrors = attempts.filter(a => a.status === 'failed' && a.error_type === 'delivery_not_available');
                    if (deliveryErrors.length > 0) {
                        const stores = [...new Set(deliveryErrors.map(a => retailerTypeMap[a.retailer_id] || 'магазин'))].join(', ');
                        showWarning(`⚠️ Доставка недоступна для: ${stores}. Попробуйте сменить адрес.`);
                    } else {
                        hideWarning();
                    }
                } else if (elapsed >= TIMEOUT_SEC) {
                    stopPolling();
                    showWarning('⏳ Некоторые магазины не ответили вовремя. Показаны результаты по готовым магазинам.');
                }
            } catch (err) {
                console.warn('Ошибка опроса:', err);
            }
        };

        poll();
        pollingIntervalId = setInterval(poll, POLL_INTERVAL);
    }

    function stopPolling() {
        if (pollingIntervalId) {
            clearInterval(pollingIntervalId);
            pollingIntervalId = null;
        }
        hideProgress();
    }

    function renderResults(data) {
        resultsHeader.style.display = 'flex';
        resultsCount.textContent = data.total;
        emptyState.style.display = 'none';
        const fragment = document.createDocumentFragment();
        data.results.forEach(product => {
            const card = createProductCard(product);
            fragment.appendChild(card);
        });
        productsGrid.appendChild(fragment);
    }

    function getProxiedImageUrl(url, chainName) {
        if (!url) return PLACEHOLDER_SVG;
        if (chainName === 'ВкусВилл' && url.includes('img.vkusvill.ru')) {
            return `/api/proxy-image?url=${encodeURIComponent(url)}`;
        }
        return url;
    }

    function createProductCard(product) {
        const card = document.createElement('div');
        card.className = 'product-card';
        const anchorId = 'product-' + escapeHtml(product.name).replace(/\s+/g, '-').replace(/[^a-zA-Zа-яА-ЯёЁ0-9\-]/g, '').toLowerCase();
        card.id = anchorId;
        const priceDisplay = product.min_price != null ? formatPrice(product.min_price) : '—';
        const firstShop = product.shops && product.shops.length > 0 ? product.shops[0] : null;
        const chainName = firstShop ? firstShop.chain_name : '';
        const proxiedUrl = getProxiedImageUrl(product.image_url, chainName);
        const imageHtml = proxiedUrl !== PLACEHOLDER_SVG
            ? `<img src="${escapeHtml(proxiedUrl)}" alt="${escapeHtml(product.name)}" class="product-card__image" onerror="this.onerror=null;this.src='${PLACEHOLDER_SVG}';">`
            : `<img src="${PLACEHOLDER_SVG}" alt="${escapeHtml(product.name)}" class="product-card__image">`;

        // --- РЕНДЕР ЛОГОТИПОВ С НОРМАЛИЗАЦИЕЙ ---
        const shopsHtml = product.shops && product.shops.length > 0
            ? `<div class="product-card__shops">${product.shops.map(shop => {
                const logoUrl = getLogoUrl(shop.chain_name);
                if (logoUrl) {
                    return `<img src="${logoUrl}" alt="${escapeHtml(shop.chain_name)}" class="shop-logo" 
                             onerror="this.outerHTML='<span class=\\'shop-badge\\'>${escapeHtml(shop.chain_name)}</span>'">`;
                }
                return `<span class="shop-badge">${escapeHtml(shop.chain_name)}</span>`;
            }).join('')}</div>`
            : '';

        const detailUrl = product.product_key
            ? `/static/product.html?key=${encodeURIComponent(product.product_key)}&name=${encodeURIComponent(product.name)}`
            : `/static/product.html?name=${encodeURIComponent(product.name)}`;

        card.addEventListener('click', (e) => {
            if (e.target.tagName === 'A') return;
            sessionStorage.setItem('searchAnchor', anchorId);
            sessionStorage.setItem('scrollPosition', window.scrollY.toString());
            window.location.href = detailUrl;
        });

        card.innerHTML = `
            <a href="${detailUrl}" style="text-decoration: none; color: inherit; display: block;">
                ${imageHtml}
                <div class="product-card__name">${escapeHtml(product.name)}</div>
            </a>
            <div class="product-card__price-row">
                <span class="product-card__price">${priceDisplay} ₽</span>
            </div>
            ${shopsHtml}
        `;
        return card;
    }

    function formatPrice(price) { return Number(price).toFixed(2); }
    function escapeHtml(str) { return str.replace(/[&<>]/g, m => m === '&' ? '&amp;' : m === '<' ? '&lt;' : '&gt;'); }

    function showProgress(msg) { progressContainer.style.display = 'block'; progressText.textContent = msg || 'Загрузка...'; }
    function updateProgress(msg) { progressText.textContent = msg; }
    function hideProgress() { progressContainer.style.display = 'none'; }
    function showError(msg) { emptyState.style.display = ''; emptyState.querySelector('.empty-state__text').textContent = msg; emptyState.querySelector('.empty-state__hint').textContent = 'Проверьте соединение или попробуйте позже'; }

    function initScrollToTop() {
        if (!scrollToTopBtn) return;
        window.addEventListener('scroll', () => {
            scrollToTopBtn.style.setProperty('display', window.scrollY > 300 ? 'flex' : 'none', 'important');
        });
        scrollToTopBtn.addEventListener('click', () => { window.scrollTo({ top: 0, behavior: 'smooth' }); });
    }

    function restoreScrollFromStorage() {
        const savedAnchor = sessionStorage.getItem('searchAnchor');
        const savedScroll = sessionStorage.getItem('scrollPosition');
        if (savedAnchor) {
            setTimeout(() => {
                const element = document.getElementById(savedAnchor);
                if (element) {
                    if (savedScroll) {
                        window.scrollTo({ top: parseInt(savedScroll), behavior: 'auto' });
                        sessionStorage.removeItem('scrollPosition');
                    } else {
                        element.scrollIntoView({ behavior: 'auto', block: 'center' });
                    }
                }
                sessionStorage.removeItem('searchAnchor');
            }, 100);
        }
    }

    if (!tryRestoreSearch()) {
        if (selectedCity && selectedAddress) {
            showSearch(selectedCity);
            addressInput.value = selectedAddress;
        } else if (selectedCity) {
            citySection.style.display = 'none';
            addressSection.style.display = '';
        }
    }
    restoreScrollFromStorage();
    initScrollToTop();
})();