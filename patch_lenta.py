import sys
FILE = "/opt/price-aggregator/backend/app/parsers/lenta_hybrid.py"
with open(FILE) as f:
    content = f.read()

content = content.replace(
    "const priceEl = card.querySelector('.product-position-price');",
    'const priceEl = card.querySelector(\'[automation-id="product-price"]\');'
)

content = content.replace(
    'price_text = item["priceText"].replace("\\xa0", " ").replace("₽", "").replace(",", ".")',
    'price_text = item["priceText"].split("\\n")[0].replace("\\xa0", " ").replace("₽", "").replace(",", ".")'
)

with open(FILE, 'w') as f:
    f.write(content)
print("OK")
