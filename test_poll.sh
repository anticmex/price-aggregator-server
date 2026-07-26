#!/bin/bash

echo "[1/3] Запуск поиска..."
JSON=$(curl -s -G "http://localhost:8000/api/search" \
    --data-urlencode "q=молоко" \
    --data-urlencode "city=Москва" \
    --data-urlencode "address=Москва, Ленинский проспект, 15")
SID=$(echo "$JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('search_session_id',''))")
if [ -z "$SID" ]; then
    echo "[FAIL] Нет session_id"
    exit 1
fi
echo "Session: $SID"

echo "[2/3] Polling статуса (каждые 15 сек, макс 3 мин)..."
for i in {1..12}; do
    sleep 15
    STATUS=$(curl -s "http://localhost:8000/api/search/session/${SID}/status")
    PENDING=$(echo "$STATUS" | python3 -c "import sys,json; print(','.join(json.load(sys.stdin).get('pending_retailers',[])))")
    DONE=$(echo "$STATUS" | python3 -c "import sys,json; d=json.load(sys.stdin); print('done' if d.get('all_done') else 'wait')")
    
    if [ "$DONE" = "done" ] && [ -z "$PENDING" ]; then
        echo "[OK] Все ритейлеры завершены (попытка $i)"
        break
    fi
    echo "  Попытка $i/12: pending=[$PENDING] done=$DONE"
done

echo ""
echo "[3/3] Итоги:"
curl -s "http://localhost:8000/api/search/session/${SID}/status" | python3 -c "
import sys, json
d = json.load(sys.stdin)

# Map retailer_id to name
names = {1: 'Перекрёсток', 2: 'Ашан', 3: \"О'КЕЙ\", 4: 'Лента', 5: 'ВкусВилл'}

for a in d.get('attempts', []):
    rid = a.get('retailer_id', '?')
    name = names.get(rid, f'ID:{rid}')
    status = a.get('status', '?')
    saved = a.get('products_saved', 0) or 0
    err = (a.get('error_message') or '')[:45]
    icon = '✅' if status == 'success' else '❌'
    print(f'{icon} {name:12s} | {status:7s} | {saved:3d} товаров | {err}')

pending = d.get('pending_retailers', [])
if pending:
    for p in pending:
        name = names.get(int(p), f'ID:{p}') if str(p).isdigit() else str(p)
        print(f'⏳ {name:12s} | pending |     |')
"
