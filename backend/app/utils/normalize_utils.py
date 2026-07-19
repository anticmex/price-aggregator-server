"""
Утилиты для нормализации названий товаров.
"""
import re
from typing import Optional, Tuple
from rapidfuzz import fuzz

BRAND_DICT = {
    "простоквашино": "Простоквашино",
    "kinder pingui": "Kinder Pingui",
    "kinder": "Kinder",
    "милкамилк": "Milka Milk",
    "milka": "Milka",
    "alpen gold": "Alpen Gold",
    "бабаевский": "Бабаевский",
    "рот фронт": "Рот Фронт",
    "сладко": "Сладко",
}

def extract_brand(raw_name: str) -> Optional[str]:
    name_lower = raw_name.lower()
    for key, brand in BRAND_DICT.items():
        if key in name_lower:
            return brand
    return None

def extract_weight(raw_name: str) -> Optional[Tuple[float, str]]:
    patterns = [
        r'(\d+(?:[.,]\d+)?)\s*(г|гр|грамм|мл|л|кг|шт|штук|г\.|мл\.|кг\.)',
        r'(\d+(?:[.,]\d+)?)\s*г\)?',
        r'(\d+(?:[.,]\d+)?)(?:г|гр|мл|л|кг|шт)',
    ]
    for pattern in patterns:
        m = re.search(pattern, raw_name.lower())
        if m:
            num = float(m.group(1).replace(',', '.'))
            unit = m.group(2) if len(m.groups()) > 1 else 'г'
            if unit.startswith('г'):
                unit = 'г'
            elif unit.startswith('мл'):
                unit = 'мл'
            elif unit.startswith('л'):
                unit = 'л'
            elif unit.startswith('кг'):
                unit = 'кг'
            elif unit.startswith('шт'):
                unit = 'шт'
            return (num, unit)
    return None

def normalize_name(raw_name: str) -> str:
    name = raw_name.lower()
    for key, _ in BRAND_DICT.items():
        name = name.replace(key, '')
    name = re.sub(r'\d+(?:[.,]\d+)?\s*(г|мл|л|кг|шт|гр|грамм|\%|процентов?)?', '', name)
    name = re.sub(r'[^\w\s]|(?:охлажд[её]нн?|пастеризованн?|бзмж|германия|россия|беларусь)', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name

def are_same_product(name1: str, name2: str) -> bool:
    w1 = extract_weight(name1)
    w2 = extract_weight(name2)
    if w1 and w2:
        num1, unit1 = w1
        num2, unit2 = w2
        if unit1 != unit2:
            return False
        if abs(num1 - num2) / max(num1, num2) > 0.05:
            return False
    b1 = extract_brand(name1)
    b2 = extract_brand(name2)
    if b1 and b2 and b1.lower() != b2.lower():
        return False
    n1 = normalize_name(name1)
    n2 = normalize_name(name2)
    similarity = fuzz.ratio(n1, n2)
    return similarity >= 80