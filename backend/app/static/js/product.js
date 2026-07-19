/**
 * Product Page — загрузка цен по ключу группировки или названию товара
 */
(async () => {
    const params = new URLSearchParams(window.location.search);
    const productKey = params.get('key');
    const productName = params.get('name');

    if (!productKey && !productName) {
        document.getElementById('productName').textContent = 'Товар не указан';
        return;
    }

    try {
        let url;
        if (productKey) {
            url = `/api/product/by-key?product_key=${encodeURIComponent(productKey)}`;
        } else {
            url = `/api/product/by-name?name=${encodeURIComponent(productName)}`;
        }
        const res = await fetch(url);
        if (!res.ok) throw new Error('Товар не найден');
        const data = await res.json();

        // Заголовок (предпочитаем name из ответа, либо из параметров)
        document.getElementById('productName').textContent = data.product.name || productName || 'Без названия';

        // Фото
        const imageEl = document.getElementById('productImage');
        if (data.product.image_url) {
            imageEl.src = data.product.image_url;
            imageEl.style.display = '';
        } else {
            imageEl.style.display = 'none';
        }

        // Таблица цен (теперь может быть несколько магазинов)
        const tbody = document.getElementById('pricesBody');
        if (!data.prices || !data.prices.length) {
            tbody.innerHTML = '<tr><td colspan="4" class="no-tasks">Нет данных о ценах</td></tr>';
            return;
        }
        tbody.innerHTML = '';
        data.prices.forEach(p => {
            const row = document.createElement('tr');
            const priceDisplay = p.price ? p.price.toLocaleString('ru-RU', { minimumFractionDigits: 2 }) : '—';
            const link = p.source_url
                ? `<a href="${escapeHtml(p.source_url)}" target="_blank" rel="noopener noreferrer">Открыть</a>`
                : '—';
            const scanned = p.scanned_at ? new Date(p.scanned_at).toLocaleString('ru-RU') : '—';
            row.innerHTML = `
                <td>${escapeHtml(p.chain_name)}</td>
                <td><strong>${priceDisplay} ₽</strong></td>
                <td>${link}</td>
                <td>${scanned}</td>
            `;
            tbody.appendChild(row);
        });
    } catch (err) {
        document.getElementById('productName').textContent = 'Ошибка загрузки';
        document.getElementById('pricesBody').innerHTML = '<tr><td colspan="4" class="no-tasks">Не удалось загрузить данные</td></tr>';
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }
})();