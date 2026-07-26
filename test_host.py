import json, time, sys
import urllib.request, urllib.parse

print('[1/3] Запуск поиска...')
params = urllib.parse.urlencode({
    'q': 'молоко',
    'city': 'Москва',
    'address': 'Москва, Ленинский проспект, 15'
})
req = urllib.request.Request(f'http://localhost:8000/api/search?{params}')
with urllib.request.urlopen(req, timeout=10) as r:
    data = json.loads(r.read().decode())

sid = data.get('search_session_id') or data.get('session_id', '')
if not sid:
    print('[FAIL] Нет session_id')
    sys.exit(1)

print(f'Session: {sid}')
print('[2/3] Ждём 90 сек...')
time.sleep(90)

print('[3/3] Результаты:')
req = urllib.request.Request(f'http://localhost:8000/api/search/session/{sid}/status')
with urllib.request.urlopen(req, timeout=10) as r:
    d = json.loads(r.read().decode())

for a in d.get('attempts', []):
    name = a.get('retailer_name', '?')
    status = a.get('status', '?')
    saved = a.get('products_saved', 0)
    err = (a.get('error_message') or '')[:50]
    icon = 'OK' if status == 'SUCCESS' else 'FAIL'
    msg = f'{icon}: {name} — {saved} товаров'
    if err:
        msg += f' ({err})'
    print(msg)

pending = d.get('pending_retailers', [])
if pending:
    print('WAIT: ' + ', '.join(pending))
