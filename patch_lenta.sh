#!/bin/bash
set -euo pipefail

FILE="/opt/price-aggregator/backend/app/parsers/lenta_hybrid.py"

cp "$FILE" "$FILE.bak.$(date +%s)"
echo "[OK] Backup created"

python3 /opt/price-aggregator/patch_lenta.py

echo ""
echo "=== Git diff ==="
cd /opt/price-aggregator
git diff backend/app/parsers/lenta_hybrid.py

read -r -p "Commit and push? [Y/n]: " ans
if [[ "$ans" =~ ^[Nn]$ ]]; then
    echo "Aborted. Restore from backup if needed: cp $FILE.bak.* $FILE"
    exit 0
fi

git add backend/app/parsers/lenta_hybrid.py
git commit -m "Fix lenta_hybrid: click parent button instead of nested DIV"
git push origin master

echo "[OK] Done"
