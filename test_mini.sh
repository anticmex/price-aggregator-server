#!/bin/bash
set -euo pipefail

echo "[1/3] Запуск поиска..."
SESSION_JSON=$(curl -s -m 10 -G "http://localhost:8000/api/search" \
    --data-urlencode "q=молоко" \
    --data-urlencode "city=Москва" \
    --data-urlencode "address=Москва, Ленинский проспект, 15")
SESSION_ID=$(echo "$SESSION_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null || echo "")

if [ -z "$SESSION_ID" ]; then
    echo "[FAIL] Нет session_id"
    exit 1
fi

echo "Session: $SESSION_ID"
echo "[2/3] Ждём 90 сек..."
sleep 90

echo "[3/3] Результаты:"
curl -s -m 10 "http://localhost:8000/api/search/session/${SESSION_ID}/status" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for a in d.get('attempts', []):
    name = a.get('retailer_name', '?')
    status = a.get('status', '?')
    saved = a.get('products_saved', 0)
    err = a.get('error_message', '')
    icon = 'OK' if status == 'SUCCESS' else 'FAIL'
    print(f'{icon}: {name} — {saved} товаров' + (f' ({err[:50]})' if err else ''))
pending = d.get('pending_retailers', [])
if pending:
    print('WAIT: ' + ', '.join(pending))
"
