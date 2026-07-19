# СВОДКА ПО ПРОЕКТУ: price-aggregator (v5)
Для переноса в новый чат

## 1. АРХИТЕКТУРА

FastAPI + SQLAlchemy async + PostgreSQL + Redis + Playwright.
Парсеры (5 ритейлеров):

| ID | Ритейлер | Тип | Парсер | Latency | Статус |
|---|---|---|---|---|---|
| 1 | Перекрёсток | Гибрид Chrome+API JSON | perekrestok_hybrid.py | ~5-10с | ✅ Стабилен |
| 2 | Ашан | API-first | auchan_api.py | ~3с | ✅ Стабилен |
| 3 | О'КЕЙ | Гибрид Chrome+DOM | okey_hybrid.py | ~8-10с | ✅ Стабилен |
| 4 | Лента | Chrome CDP | lenta_chrome.py | ~10-15с | ⚠️ Иногда падает prepare_delivery |
| 5 | ВкусВилл | **Гибрид Chrome+MCP** | vkusvill_hybrid.py | **~35-40с** | ✅ MVP работает |

**Ключевое изменение в этом чате:** ВкусВилл переведён с API-first (vkusvill_api.py) на гибрид Chrome+MCP (vkusvill_hybrid.py).
- Причина: MCP API возвращает базовые цены без учёта региона, а сайт фильтрует по адресу.
- Решение: Chrome CDP — смена адреса + извлечение IDs/цен/названий из DOM → MCP API — только фото (vkusvill_product_details).
- Результат: 100% coverage фото, цены точные по региону. Latency ~35-40с (цель ~15-20с).

## 2. СТРУКТУРА ФАЙЛОВ (актуальная)

```
backend/
├── app/
│   ├── api/
│   │   └── search.py              # On-demand ветка, has_attempt_for_session (дедуп)
│   │                                # + /api/proxy-image endpoint для фото ВкусВилла
│   ├── core/
│   │   ├── database.py
│   │   └── product_normalizer.py  # Требует initialize(async_session) для standalone
│   ├── models/
│   │   └── retail.py
│   ├── parsers/
│   │   ├── base.py                # BaseParser, ParsedPrice
│   │   ├── browser_manager.py     # Chrome CDP management (singleton per parser)
│   │   ├── perekrestok_hybrid.py  # Гибрид Chrome + API JSON-перехват
│   │   ├── perekrestok_chrome.py  # Fallback DOM-парсер
│   │   ├── okey_hybrid.py         # Гибрид Chrome + DOM
│   │   ├── okey_chrome.py         # Fallback DOM-парсер О'КЕЙ (УСТАРЕЛ)
│   │   ├── auchan_api.py          # API-first парсер Ашана
│   │   ├── auchan_chrome.py       # Fallback Ашана
│   │   ├── lenta_chrome.py        # Chrome CDP — иногда падает prepare_delivery
│   │   ├── vkusvill_hybrid.py     # **НОВЫЙ** Гибрид Chrome+MCP (цены из DOM, фото из API)
│   │   ├── vkusvill_api.py        # API-only парсер (МЁРТВЫЙ КОД — заменён гибридом)
│   │   └── vkusvill_chrome.py     # Fallback Chrome-парсер ВкусВилла (DOM-парсинг всего)
│   └── services/
│       └── orchestrator.py        # Singleton, PARSER_REGISTRY, dedup retailer_id
│                                    # parse_catalog вызывается с address только для retailer_id=5
└── chrome_profiles/
    ├── perekrestok/               # Постоянный профиль
    ├── okey/                      # Постоянный профиль
    └── vkusvill/                  # Не используется (гибрид использует incognito)

frontend/
└── static/
    └── js/
        └── search.js              # polling без force=true
                                   # + PLACEHOLDER_SVG для битых фото
                                   # + getProxiedImageUrl() для ВкусВилла
                                   # + логотип ВкусВилла в STORE_LOGOS
```

## 3. ЛИШНИЕ ФАЙЛЫ (можно удалить)

| Файл | Почему лишний |
|---|---|
| backend/app/parsers/vkusvill_api.py | Заменён на vkusvill_hybrid.py — MCP API без фильтрации по городу |
| backend/app/parsers/perekrestok_api.py | Мёртвый код, заменён на perekrestok_hybrid.py |
| backend/app/parsers/sync_auchan.py | Рудимент, scheduled парсер отключён |
| backend/app/parsers/okey_chrome.py | Устарел, заменён на okey_hybrid.py |
| backend/find_kinder_pingvi*.py | Отладочные скрипты |
| backend/auchan_category_tree.py | Отладочный скрипт |
| backend/run_workers.py | Возможно рудимент, проверить использование |
| backend/chrome_profiles/vkusvill/ | Гибрид использует incognito, не постоянный профиль |

## 4. ЧТО СДЕЛАНО В ЭТОМ ЧАТЕ

### 4.1. Гибрид VkusvillHybridParser (НОВОЕ)
- **Файл:** backend/app/parsers/vkusvill_hybrid.py
- **Суть:** Chrome CDP — смена адреса + извлечение IDs/цен/названий из DOM → MCP API — только фото
- **Почему:** MCP API (vkusvill_product_details) возвращает базовые цены без учёта региона. Сайт фильтрует по адресу.
- **DOM-извлечение:** Пагинация через скролл + «Показать ещё», до 50 товаров. Цены точные по региону.
- **API-обогащение:** vkusvill_product_details для фото высокого качества. Fallback на DOM-фото если API пусто.
- **Фильтрация:** Отсекаются no-image.svg, placeholder, stub через regex.
- **Результат теста:** 50 товаров, ~35-40с. 100% с фото. Цены из DOM = точные по региону.

### 4.2. Подключение гибрида в продакшен
- **orchestrator.py:** PARSER_REGISTRY[5] = VkusvillHybridParser
- **search.py:** Retailer_id=5 через orchestrator.run_search() (браузерный путь), inline API-вызов удалён
- **orchestrator.py:** Условный вызов parse_catalog с address только для retailer_id=5 (остальные парсеры не принимают address)

### 4.3. Frontend: фото ВкусВилла
- **search.js:** PLACEHOLDER_SVG для товаров без фото. onerror → placeholder вместо display:none.
- **search.js:** getProxiedImageUrl() — для ВкусВилла подменяет URL на /api/proxy-image?url=...
- **search.py:** /api/proxy-image endpoint — проксирует фото через сервер с правильным Referer (обход hotlink protection CDN).
- **search.js:** Добавлен логотип ВкусВилла в STORE_LOGOS.

### 4.4. Тестовый скрипт
- **test_vkusvill_hybrid.py:** Standalone runner для тестирования гибрида без фронтенда. Инициализирует ProductNormalizer, чистит старые данные, выводит статистику (с фото/без, средняя цена, проверка URL).

## 5. НА ЧЁМ ОСТАНОВИЛИСЬ

**ВкусВилл гибрид:** MVP работает, но latency ~35-40с (цель ~15-20с). Нужна оптимизация:
- **Главное бутылочное горло:** prepare_delivery через UI (смена адреса) занимает ~20-25с.
- Варианты ускорения:
  1. Постоянный профиль chrome_profiles/vkusvill/ — сохранить авторизацию/адрес, убрать инкогнито
  2. Cookie-based адрес — установить адрес через Cookie/API вместо UI-кликов
  3. Prefetch — прогревать браузер заранее, держать страницу открытой
  4. Batch API — если MCP поддерживает bulk product_details
- **Адрес:** Сейчас prepare_delivery вызывается из orchestrator._prepare_parser (1 раз), не из search_products (убрано чтобы избежать дублирования).

**Лента:** Иногда падает prepare_delivery (поле квартиры не появилось). Retry работает, но добавляет latency.

**Перекрёсток:** IMAGE URL: NO_URL — фото не извлекаются из API JSON. Не критично, но можно улучшить.

**О'КЕЙ / Ашан:** Стабильны, без изменений.

## 6. ИЗВЕСТНЫЕ ПРОБЛЕМЫ

| Ритейлер | Проблема | Статус |
|---|---|---|
| ВкусВилл (retailer_id=5) | Latency ~35-40с, цель ~15-20с | MVP работает, нужна оптимизация |
| Лента (retailer_id=4) | Иногда prepare_delivery падает (поле квартиры) | Retry помогает, но медленно |
| Перекрёсток (retailer_id=1) | Фото не извлекаются (IMAGE URL: NO_URL) | Некритично |

## 7. ВАЖНЫЕ ДОГОВОРЁННОСТИ

1. **Архитектура прежде кода** — сначала анализ, потом решение.
2. **Перед написанием кода** — убедиться, что есть все файлы проекта. Если нет — запросить у пользователя.
3. **ProductNormalizer требует initialize(async_session)** для standalone скриптов.
4. **IPython поддерживает HTTP-запросы** — проверять API перед написанием Chrome-парсера.
5. **Vkusvill MCP API не фильтрует по городу** — это архитектурное ограничение, не баг. Гибрид — единственное решение.
6. **Минимализм** — без воды, по сути.
7. **Право вето** — указывать на субоптимальные решения с цифрами (latency, стоимость, сложность поддержки).

## 8. СЛЕДУЮЩИЕ ШАГИ (приоритет)

1. **Оптимизация VkusvillHybridParser** — снизить latency с ~35-40с до ~15-20с
   - Постоянный профиль вместо инкогнито
   - Cookie-based смена адреса (если возможно)
   - Prefetch браузера
2. **Удаление лишних файлов** — см. таблицу в п.3
3. **Фикс Лента** — стабилизировать prepare_delivery
4. **End-to-end тест** — Все 5 ритейлеров через фронтенд с проверкой фото
5. **Перекрёсток фото** — разобраться почему IMAGE URL: NO_URL
