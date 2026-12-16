"""Tìm kiếm tiếng Việt không dấu trực tiếp trong truy vấn Catalog."""

from sqlalchemy import String, event, func, or_
from sqlalchemy.engine import Engine

from app.models.catalog import Product


_VIETNAMESE = {
    "a": "àáảãạăằắẳẵặâầấẩẫậ",
    "d": "đ",
    "e": "èéẻẽẹêềếểễệ",
    "i": "ìíỉĩị",
    "o": "òóỏõọôồốổỗộơờớởỡợ",
    "u": "ùúủũụưừứửữự",
    "y": "ỳýỷỹỵ",
}
_ACCENTED = "".join(_VIETNAMESE.values())
_PLAIN = "".join(letter * len(variants) for letter, variants in _VIETNAMESE.items())
_COMBINING = "".join(chr(codepoint) for codepoint in range(0x300, 0x370))
_SOURCE = _ACCENTED + _ACCENTED.upper() + _COMBINING
_TARGET = _PLAIN + _PLAIN
_TRANSLATION = str.maketrans({**dict(zip(_SOURCE, _TARGET)), **dict.fromkeys(_COMBINING)})


def _normalize(text: str | None) -> str | None:
    return text.translate(_TRANSLATION).lower() if text is not None else None


@event.listens_for(Engine, "connect")
def _register_sqlite_normalizer(connection, _record) -> None:
    if hasattr(connection, "create_function"):
        connection.create_function("normalize_vietnamese", 1, _normalize, deterministic=True)


def product_matches_keyword(query: str, dialect: str):
    keyword = _normalize(query)
    columns = (Product.name, Product.sku, Product.origin)
    if dialect == "sqlite":
        normalized = [func.normalize_vietnamese(column, type_=String()) for column in columns]
    else:
        normalized = [func.lower(func.translate(column, _SOURCE, _TARGET), type_=String()) for column in columns]
    return or_(*(column.contains(keyword, autoescape=True) for column in normalized))
