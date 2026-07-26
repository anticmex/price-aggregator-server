#!/bin/bash
set -euo pipefail
cd /opt/price-aggregator

echo "[1] Проверка прокси..."
for _ in {1..3}; do
    if docker compose exec -T app curl -s -o /dev/null --max-time 5 -w "%{http_code}" \
        -x http://172.18.0.1:18082 https://www.perekrestok.ru | grep -q "200"; then
        echo "[OK] Прокси работает"; break
    fi
    echo "[WARN] Прокси не отвечает..."; sleep 2
done

echo "[2] Очистка lock-файлов..."
for p in perekrestok okey vkusvill lenta; do
    docker compose exec -T app rm -f "/app/chrome_profiles/${p}/SingletonLock" 2>/dev/null || true
done

echo "[3] Запрос /api/search..."
SESSION_JSON=$(curl -s -m 120 -G "http://localhost:8000/api/search" \
    --data-urlencode "q=молоко" \
    --data-urlencode "city=Москва" \
    --data-urlencode "address=Москва")
echo "Response: $SESSION_JSON"

SESSION_ID=$(echo "$SESSION_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_id',''))" 2>/dev/null || echo "")
if [ -n "$SESSION_ID" ]; then
    echo "Session: $SESSION_ID"
    echo "[4] Ждём 60 секунд..."
    sleep 60
    echo "[STATUS]"
    curl -s -m 10 "http://localhost:8000/api/search/session/${SESSION_ID}/status" | python3 -m json.tool
fi

echo "[LOGS]"
docker compose logs app --tail 100
