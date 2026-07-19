/**
 * Price Aggregator — Admin Page
 */
(function () {
    'use strict';

    const parserTasksEl = document.getElementById('parserTasks');
    const parserPausedEl = document.getElementById('parserPaused');
    const lastUpdatedEl = document.getElementById('lastUpdated');
    const refreshBtn = document.getElementById('refreshBtn');
    const pausedTasksTable = document.getElementById('pausedTasksTable');
    const pausedTasksBody = document.getElementById('pausedTasksBody');
    const noTasks = document.getElementById('noTasks');
    const addTaskForm = document.getElementById('addTaskForm');
    const taskQuery = document.getElementById('taskQuery');
    const taskStatus = document.getElementById('taskStatus');
    const normalizeBtn = document.getElementById('normalizeBtn');
    const normalizeStatus = document.getElementById('normalizeStatus');

    let autoRefreshInterval = null;

    document.addEventListener('DOMContentLoaded', () => {
        loadData();
        autoRefreshInterval = setInterval(loadData, 10000);
    });

    refreshBtn.addEventListener('click', () => {
        loadData();
    });

    // Форма добавления задачи
    addTaskForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const query = taskQuery.value.trim();
        if (query.length < 2) return;

        try {
            const response = await fetch('/api/admin/add-task', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    parser_type: 'perekrestok',
                    search_query: query,
                    chain_id: 13,
                    store_id: 1,
                    url: `https://www.perekrestok.ru/cat/search?search=${query}`,
                }),
            });

            if (response.ok) {
                taskStatus.style.display = '';
                taskStatus.textContent = `Задача "${query}" добавлена в очередь`;
                taskQuery.value = '';
                setTimeout(() => { taskStatus.style.display = 'none'; }, 3000);
                loadData();
            }
        } catch (err) {
            console.error('Ошибка:', err);
        }
    });

    // Нормализация
    normalizeBtn.addEventListener('click', async () => {
        normalizeBtn.disabled = true;
        normalizeBtn.textContent = 'Нормализация...';
        try {
            const response = await fetch('/api/admin/normalize', { method: 'POST' });
            if (response.ok) {
                const data = await response.json();
                normalizeStatus.style.display = '';
                normalizeStatus.textContent = `Создано: ${data.canonical_products_created} канонических товаров, связано: ${data.products_linked}`;
                setTimeout(() => { normalizeStatus.style.display = 'none'; }, 5000);
                loadData();
            }
        } catch (err) {
            console.error('Ошибка нормализации:', err);
        }
        normalizeBtn.disabled = false;
        normalizeBtn.textContent = '▶ Запустить нормализацию';
    });

    // Парсинг магазинов
    const parseShopsBtn = document.getElementById('parseShopsBtn');
    const parseShopsStatus = document.getElementById('parseShopsStatus');

    parseShopsBtn.addEventListener('click', async () => {
        parseShopsBtn.disabled = true;
        parseShopsBtn.textContent = 'Парсинг магазинов...';
        try {
            const response = await fetch('/api/admin/parse-shops', { method: 'POST' });
            if (response.ok) {
                const data = await response.json();
                parseShopsStatus.style.display = '';
                parseShopsStatus.textContent = `Задача отправлена`;
                setTimeout(() => { parseShopsStatus.style.display = 'none'; }, 5000);
                loadData();
            }
        } catch (err) {
            console.error('Ошибка парсинга магазинов:', err);
        }
        parseShopsBtn.disabled = false;
        parseShopsBtn.textContent = '▶ Обновить список магазинов';
    });

    // Остановка воркера
    const stopWorkerBtn = document.getElementById('stopWorkerBtn');
    const stopWorkerStatus = document.getElementById('stopWorkerStatus');

    stopWorkerBtn.addEventListener('click', async () => {
        stopWorkerBtn.disabled = true;
        stopWorkerBtn.textContent = 'Останавливаем...';
        try {
            const response = await fetch('/api/admin/stop-worker', { method: 'POST' });
            if (response.ok) {
                stopWorkerStatus.style.display = '';
                stopWorkerStatus.textContent = 'Воркер остановлен, очереди очищены';
                setTimeout(() => { stopWorkerStatus.style.display = 'none'; }, 3000);
                // Принудительно обновить интерфейс
                parserTasksEl.textContent = '0';
                parserPausedEl.textContent = '0';
                document.getElementById('activeTaskSection').style.display = 'none';
                loadData();
            }
        } catch (err) {
            console.error('Ошибка:', err);
        }
        stopWorkerBtn.disabled = false;
        stopWorkerBtn.textContent = '⏩ Остановить воркер';
    });

    async function loadData() {
        try {
            const [statusRes, tasksRes, activeRes, logRes] = await Promise.all([
                fetch('/api/admin/queue-status'),
                fetch('/api/admin/paused-tasks'),
                fetch('/api/admin/active-task'),
                fetch('/api/admin/activity-log'),
            ]);

            if (statusRes.ok) {
                const status = await statusRes.json();
                parserTasksEl.textContent = status.parser_tasks;
                parserPausedEl.textContent = status.parser_paused;
            }

            if (tasksRes.ok) {
                const tasksData = await tasksRes.json();
                renderPausedTasks(tasksData.tasks);
            }

            if (activeRes.ok) {
                const active = await activeRes.json();
                const section = document.getElementById('activeTaskSection');
                if (active.active) {
                    section.style.display = '';
                    document.getElementById('activeParser').textContent = active.parser_type || '—';
                    document.getElementById('activeQuery').textContent = active.search_query || '—';
                    document.getElementById('activeStarted').textContent = active.started_at
                        ? new Date(active.started_at).toLocaleTimeString('ru-RU')
                        : '—';
                    document.getElementById('activePages').textContent = active.pages_parsed || '—';
                    document.getElementById('activeProducts').textContent = active.products_found || '—';
                } else {
                    section.style.display = 'none';
                }
            }

            if (logRes.ok) {
                const logData = await logRes.json();
                const logContainer = document.getElementById('activityLog');
                if (!logContainer) return;
                if (!logData.logs || logData.logs.length === 0) {
                    logContainer.innerHTML = '<span style="opacity: 0.5;">Действий пока нет</span>';
                } else {
                    logContainer.innerHTML = logData.logs.slice(0, 20).map(entry => {
                        const time = new Date(entry.timestamp).toLocaleTimeString('ru-RU');
                        return `<div style="padding: 4px 0; border-bottom: 1px solid var(--border-glass);">
                            <span style="color: var(--accent-secondary);">${time}</span>
                            <strong>${escapeHtml(entry.action)}</strong>
                            ${entry.ip ? `<span style="opacity: 0.5;"> [${escapeHtml(entry.ip)}]</span>` : ''}
                            ${entry.details ? `<span style="opacity: 0.7;"> — ${escapeHtml(entry.details)}</span>` : ''}
                        </div>`;
                    }).join('');
                }
            }

            updateTimestamp();

        } catch (err) {
            console.error('Ошибка загрузки данных админки:', err);
        }
    }

    function renderPausedTasks(tasks) {
        pausedTasksBody.innerHTML = '';

        if (!tasks || tasks.length === 0) {
            pausedTasksTable.style.display = 'none';
            noTasks.style.display = '';
            return;
        }

        pausedTasksTable.style.display = '';
        noTasks.style.display = 'none';

        tasks.forEach(task => {
            const row = document.createElement('tr');

            const pausedDate = task.paused_at
                ? new Date(task.paused_at).toLocaleString('ru-RU')
                : '—';

            row.innerHTML = `
                <td>${escapeHtml(task.parser_type || '—')}</td>
                <td style="max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
                    ${escapeHtml(task.url || '—')}
                </td>
                <td>${escapeHtml(task.captcha_type || '—')}</td>
                <td>${pausedDate}</td>
                <td>
                    <button class="resolve-btn" data-parser="${escapeHtml(task.parser_type || '')}">
                        &#10003; Капча пройдена
                    </button>
                </td>
            `;

            pausedTasksBody.appendChild(row);
        });

        document.querySelectorAll('.resolve-btn').forEach(btn => {
            btn.addEventListener('click', async () => {
                const parserType = btn.getAttribute('data-parser');
                await resolveCaptcha(parserType);
            });
        });
    }

    async function resolveCaptcha(parserType) {
        try {
            const response = await fetch(`/api/admin/resolve-captcha/${encodeURIComponent(parserType)}`, {
                method: 'POST',
            });

            if (response.ok) {
                setTimeout(loadData, 500);
            } else {
                alert('Ошибка при отправке сигнала');
            }
        } catch (err) {
            console.error('Ошибка резолва капчи:', err);
            alert('Ошибка соединения');
        }
    }

    function updateTimestamp() {
        const now = new Date().toLocaleTimeString('ru-RU');
        lastUpdatedEl.textContent = `Последнее обновление: ${now}`;
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    window.addEventListener('beforeunload', () => {
        if (autoRefreshInterval) {
            clearInterval(autoRefreshInterval);
        }
    });
})();