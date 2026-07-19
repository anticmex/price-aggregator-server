import re, logging
from typing import Tuple, Optional, Dict, Set

logger = logging.getLogger(__name__)

try:
    from transliterate import translit
    _HAS_TRANSLIT = True
except ImportError:
    _HAS_TRANSLIT = False

_QTY_PATTERNS = [
    re.compile(r'(\d+[\.,]?\d*)\s*(мл|ml)\b', re.IGNORECASE),
    re.compile(r'(\d+[\.,]?\d*)\s*(л|l)\b', re.IGNORECASE),
    re.compile(r'(\d+[\.,]?\d*)\s*(кг|kg)\b', re.IGNORECASE),
    re.compile(r'(\d+[\.,]?\d*)\s*(г|g)\b', re.IGNORECASE),
    re.compile(r'(\d+[\.,]?\d*)\s*(фунт|lb|lbs)\b', re.IGNORECASE),
    re.compile(r'(\d+[\.,]?\d*)\s*(унци[яй]|oz)\b', re.IGNORECASE),
]
_UNIT_TO_BASE = {
    'г':1.0,'g':1.0,'кг':1000.0,'kg':1000.0,'фунт':453.592,'lb':453.592,'lbs':453.592,
    'мл':1.0,'ml':1.0,'л':1000.0,'l':1000.0,'унция':29.5735,'oz':29.5735,'унций':29.5735,'унции':29.5735,
}

def _to_cyrillic(text:str)->str:
    if not _HAS_TRANSLIT: return text
    try: return translit(text, reversed=True)
    except: return text

class ProductNormalizer:
    def __init__(self):
        self._stop_words: Set[str] = set()
        self._brand_synonyms: Dict[str, str] = {}   # вариант -> канонический
        self._liquid_keywords: Set[str] = set()
        self._loaded = False

    async def initialize(self, db_session_factory):
        from app.models.retail import NormalizationRule
        from sqlalchemy import select
        async with db_session_factory() as session:
            result = await session.execute(select(NormalizationRule))
            rules = result.scalars().all()
        stop_words = set()
        brand_map = {}
        liquid_kw = set()
        for rule in rules:
            if rule.rule_type == 'stop_word':
                stop_words.add(rule.key.lower().strip())
            elif rule.rule_type == 'brand_synonym':
                canonical = rule.key
                if rule.value and isinstance(rule.value, list):
                    for variant in rule.value:
                        brand_map[variant.lower().strip()] = canonical
                brand_map[canonical.lower().strip()] = canonical
            elif rule.rule_type == 'liquid_keyword':
                liquid_kw.add(rule.key.lower().strip())
        self._stop_words = stop_words
        self._brand_synonyms = brand_map
        self._liquid_keywords = liquid_kw
        self._loaded = True
        logger.info(f"Normalizer loaded: {len(stop_words)} stop words, {len(brand_map)} brand mappings, {len(liquid_kw)} liquid keywords")

    async def reload_rules(self, db_session_factory):
        self._loaded = False
        await self.initialize(db_session_factory)
    def invalidate_cache(self): self._loaded = False
    def _ensure_loaded(self):
        if not self._loaded: raise RuntimeError("Not initialized")

    def _is_liquid_product(self, raw_name: str) -> bool:
        name_lower = raw_name.lower()
        return any(kw in name_lower for kw in self._liquid_keywords)

    def clean_string(self, raw: str) -> str:
        self._ensure_loaded()
        if not raw: return ""
        s = raw.lower().strip()
        s = re.sub(r'<[^>]+>', '', s)
        s = re.sub(r'[^\w\s\-]', ' ', s, flags=re.UNICODE)
        s = re.sub(r'\s+', ' ', s).strip()
        words = s.split()
        words = [w for w in words if w not in self._stop_words]
        s = ' '.join(words)
        s = _to_cyrillic(s)
        return s

    def extract_quantity(self, text: str) -> Tuple[Optional[float], Optional[str], int, int]:
        if not text: return None, None, -1, -1
        text_lower = text.lower()
        for pattern in _QTY_PATTERNS:
            match = pattern.search(text_lower)
            if match:
                value_str = match.group(1).replace(',', '.')
                try: value = float(value_str)
                except ValueError: continue
                unit = match.group(2).lower()
                factor = _UNIT_TO_BASE.get(unit)
                if not factor: continue
                base = round(value * factor, 2)
                if unit in ('г','g','кг','kg','фунт','lb','lbs'):
                    return base, 'g', match.start(), match.end()
                else:
                    return base, 'ml', match.start(), match.end()
        return None, None, -1, -1

    def remove_quantity(self, text: str) -> str:
        if not text: return text
        cleaned = text
        matches = [(m.start(), m.end()) for pat in _QTY_PATTERNS for m in pat.finditer(cleaned.lower())]
        for start, end in sorted(matches, reverse=True):
            cleaned = cleaned[:start] + cleaned[end:]
        return re.sub(r'\s+', ' ', cleaned).strip()

    def extract_brand(self, text: str) -> Tuple[str, str]:
        """Возвращает (канонический бренд, совпавший синоним). Если не найдено — ("", "")."""
        self._ensure_loaded()
        if not text: return "", ""
        text_lower = text.lower()
        best_canonical, best_synonym = "", ""
        max_len = 0
        for synonym, canonical in self._brand_synonyms.items():
            if synonym in text_lower and len(synonym) > max_len:
                best_canonical = canonical
                best_synonym = synonym
                max_len = len(synonym)
        return best_canonical, best_synonym

    def remove_brand(self, text: str, matched_synonym: str) -> str:
        """Удаляет из текста найденный синоним бренда (регистр букв игнорируется)."""
        if not matched_synonym or not text:
            return text
        # Удаляем все вхождения синонима как отдельного слова (с учётом регистра)
        pattern = re.compile(re.escape(matched_synonym), re.IGNORECASE)
        return pattern.sub('', text).strip()

    def compute_product_key(self, raw_name: str) -> Tuple[str, dict]:
        self._ensure_loaded()
        if not raw_name:
            return "no_name|no_brand|no_qty", {
                "normalized_name": "", "normalized_brand": None,
                "normalized_quantity_value": None, "normalized_quantity_unit": None,
            }
        # 1. Количество
        qty_val, qty_unit, _, _ = self.extract_quantity(raw_name)
        name_without_qty = self.remove_quantity(raw_name)
        # 2. Бренд
        brand_canonical, brand_synonym = self.extract_brand(raw_name)
        # 3. Удаляем бренд из названия перед очисткой
        if brand_synonym:
            name_without_brand = self.remove_brand(name_without_qty, brand_synonym)
        else:
            name_without_brand = name_without_qty
        # 4. Очистка оставшегося названия
        clean_n = self.clean_string(name_without_brand)
        # 5. Обработка единиц жидкости
        if qty_val is not None and qty_unit is not None:
            if self._is_liquid_product(raw_name) and qty_unit == 'g':
                qty_unit = 'ml'
            rounded = round(qty_val / 10) * 10
            qty_part = f"{qty_unit}:{rounded}"
        else:
            qty_part = "no_qty"
        product_key = f"{clean_n}|{brand_canonical.lower()}|{qty_part}"
        normalized_fields = {
            "normalized_name": clean_n,
            "normalized_brand": brand_canonical if brand_canonical else None,
            "normalized_quantity_value": qty_val,
            "normalized_quantity_unit": qty_unit,
        }
        return product_key, normalized_fields

normalizer = ProductNormalizer()