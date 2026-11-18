"""Настоящий TrueType для PDF: разбор шрифта и подмножество (ICE-74, FR-30, Q17).

Текст отчёта — русский, а у стандартных шрифтов PDF (Type1 Base-14, они же «шрифты
просмотрщика») кириллицы нет: печать ими даёт кракозябры или пустые прямоугольники.
Решение Q17 — вкладывать в файл подмножество настоящего TrueType-шрифта с системной
кириллицей. Здесь делается ровно это и ничего сверх:

* :func:`load_font` находит файл шрифта (по заданному пути или системным поиском) и
  разбирает те таблицы, без которых нельзя ни нарезать подмножество, ни узнать
  ширины знаков: ``cmap``, ``glyf``/``loca``, ``hmtx``/``hhea``, ``head``/``maxp``,
  ``name`` и ``OS/2`` (последние две — ради имени шрифта и вертикальных метрик);
* :func:`subset` собирает подмножество: использованные знаки плюс, для составных
  глифов, их компоненты; таблицы ``glyf``/``loca``/``hmtx``/``cmap`` переписываются,
  ``head`` получает верную контрольную сумму.

Сторонние библиотеки для этого не берутся (1.5): разбор занимает сотню строк
структур, а зависимости на рендер PDF у проекта нет.

Номера кодов в подмножестве — номера глифов (CID = GID), поэтому в PDF достаточно
``/CIDToGIDMap /Identity``, а обратное отображение для копирования текста даёт поток
``ToUnicode`` (:meth:`EmbeddedFont.to_unicode`).

У знака, которого в шрифте нет, берётся оговорённый ASCII-двойник из
:data:`SUBSTITUTES` (``≥`` → ``>=``, ``−`` → ``-``). Если двойника нет, поднимается
:class:`FontError`: нарисовать на месте величины пустое место или ромбик нельзя —
отчёт должен честно сказать, что шрифт не годится.
"""

from __future__ import annotations

import os
import struct
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

__all__ = [
    "CYRILLIC_PROBE",
    "SUBSTITUTES",
    "EmbeddedFont",
    "FontError",
    "TrueTypeFont",
    "candidate_fonts",
    "load_font",
    "subset",
]

#: Знаки, которыми проверяется «в шрифте есть кириллица»: без них отчёт не набрать.
CYRILLIC_PROBE = "АБВГДЕЁЖЗабвгдеёжз0123456789"

#: Типографский знак → его ASCII-двойник: у шрифта без знака берётся двойник, а не
#: пустое место. Двойники только у тех знаков, чей смысл при замене сохраняется.
SUBSTITUTES: Mapping[str, str] = {
    "\u2212": "-",     # MINUS SIGN («−0.3 см»)
    "\u2013": "-",     # EN DASH
    "\u2014": "--",    # EM DASH
    "\u2265": ">=",    # ≥
    "\u2264": "<=",    # ≤
    "\u2026": "...",   # …
    "\u00b7": "*",     # ·
    "\u00d7": "x",     # ×
}

#: Тег подмножества в имени шрифта PDF: ровно шесть букв (ISO 32000-1, 9.6.4).
#: Сами буквы произвольны, взяты от имени проекта: ``ICEWIZ`` = ``ice-wizard``.
SUBSET_TAG = "ICEWIZ"

#: Хэш-сумма всей шрифтовой программы при обнулённом ``head.checkSumAdjustment``.
_CHECKSUM_MAGIC = 0xB1B0AFBA

_WINDOWS_FONTS = (
    "segoeui.ttf",   # Segoe UI — шрифт интерфейса Windows, кириллица есть с 2006 года
    "arial.ttf",
    "tahoma.ttf",
    "verdana.ttf",
    "calibri.ttf",
    "times.ttf",
)
_LINUX_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
)
_MACOS_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Verdana.ttf",
    "/Library/Fonts/Arial.ttf",
)

#: Таблицы, без которых подмножество не собрать (и которые обязаны быть в FontFile2).
_REQUIRED_TABLES = (b"cmap", b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp")


class FontError(ValueError):
    """Шрифт не найден, не разобран или в нём нет нужного знака (FR-30, Q17)."""


def candidate_fonts() -> tuple[Path, ...]:
    """Где искать шрифт с кириллицей: сперва своя система, потом остальные.

    Порядок задан списком, а не обходом каталога шрифтов: при одном и том же наборе
    файлов результат обязан быть одним и тем же (NFR-8), а обход каталога зависел бы
    от количества файлов в нём.
    """
    root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    windows = tuple(root / name for name in _WINDOWS_FONTS)
    linux = tuple(Path(name) for name in _LINUX_FONTS)
    macos = tuple(Path(name) for name in _MACOS_FONTS)
    if sys.platform == "win32":
        groups = (windows, linux, macos)
    elif sys.platform == "darwin":
        groups = (macos, linux, windows)
    else:
        groups = (linux, windows, macos)
    seen: set[Path] = set()
    found: list[Path] = []
    for group in groups:
        for path in group:
            if path not in seen:
                seen.add(path)
                found.append(path)
    return tuple(found)


@dataclass(frozen=True)
class TrueTypeFont:
    """Разобранный TrueType: метрики, карта знаков и данные глифов.

    Объект неизменяемый и целиком описывает файл шрифта: подмножество собирается из
    него, а сам он не меняется — один разобранный шрифт годится для нескольких
    отчётов подряд (:func:`load_font` помнит разобранные файлы).
    """

    path: Path
    units_per_em: int
    num_glyphs: int
    cmap: Mapping[int, int]
    advances: tuple[int, ...]
    lsb: tuple[int, ...]
    loca: tuple[int, ...]
    glyf: bytes
    tables: Mapping[bytes, bytes]
    ascent: int
    descent: int
    cap_height: int
    bbox: tuple[int, int, int, int]
    postscript_name: str

    def glyph(self, char: str) -> int:
        """Номер глифа знака; :class:`FontError`, если знака в шрифте нет."""
        try:
            return self.cmap[ord(char)]
        except KeyError:
            raise FontError(
                f"в шрифте {self.path} нет знака {char!r} (U+{ord(char):04X})"
            ) from None

    def has(self, char: str) -> bool:
        """Есть ли знак в карте шрифта."""
        return ord(char) in self.cmap

    def missing(self, text: str) -> tuple[str, ...]:
        """Знаки текста, которых в шрифте нет, — по одному разу, в порядке появления."""
        absent: list[str] = []
        for char in text:
            if not self.has(char) and char not in absent:
                absent.append(char)
        return tuple(absent)

    def covers(self, text: str) -> bool:
        """Все ли знаки текста есть в шрифте."""
        return not self.missing(text)

    def advance(self, gid: int) -> int:
        """Ширина глифа в единицах шрифта.

        В ``hmtx`` ширина одна на все последние глифы: таблица держит
        ``numberOfHMetrics`` записей, остальные глифы наследуют последнюю.
        """
        if not 0 <= gid < self.num_glyphs:
            raise FontError(f"глиф {gid} вне шрифта {self.path}")
        if not self.advances:
            return 0
        return self.advances[gid] if gid < len(self.advances) else self.advances[-1]

    def left_side_bearing(self, gid: int) -> int:
        """Левый отступ глифа в единицах шрифта (для ``hmtx`` подмножества)."""
        if not 0 <= gid < self.num_glyphs:
            raise FontError(f"глиф {gid} вне шрифта {self.path}")
        if not self.lsb:
            return 0
        return self.lsb[gid] if gid < len(self.lsb) else self.lsb[-1]

    def glyph_data(self, gid: int) -> bytes:
        """Данные глифа из ``glyf`` (пусто — у глифа без контуров, это законно)."""
        if not 0 <= gid < self.num_glyphs:
            raise FontError(f"глиф {gid} вне шрифта {self.path}")
        return self.glyf[self.loca[gid] : self.loca[gid + 1]]

    def scale(self, value: int) -> float:
        """Единицы шрифта → единицы PDF (1000 на кегль)."""
        return value * 1000.0 / self.units_per_em

    def base_font(self) -> str:
        """Имя шрифта в PDF: тег подмножества плюс имя из ``name`` (9.6.4)."""
        return f"{SUBSET_TAG}+{self.postscript_name}"


#: Сколько разобранных шрифтов держать в памяти: обычно он один, но прогон
#: нескольких отчётов подряд (или тесты) не должен разбирать файл заново.
DEFAULT_FONT_CACHE = 4


@lru_cache(maxsize=DEFAULT_FONT_CACHE)
def _load_cached(path: str) -> TrueTypeFont:
    """Разобрать файл шрифта и запомнить разобранное: разбор — сотни структур."""
    return _parse(Path(path))


def load_font(path: str | Path | None = None) -> TrueTypeFont:
    """Найти и разобрать шрифт с кириллицей (FR-30, Q17).

    ``path`` — явный путь (``delivery.file.font``); без него берётся первый годный
    файл из :func:`candidate_fonts`. Годным считается шрифт, который разбирается и
    покрывает :data:`CYRILLIC_PROBE`: шрифт без кириллицы отчёта не наберёт, и
    сказать об этом надо здесь, а не пустыми прямоугольниками на странице.
    """
    if path is not None:
        face = _load_cached(str(_checked_path(path)))
        absent = face.missing(CYRILLIC_PROBE)
        if absent:
            raise FontError(
                f"шрифт {face.path} без кириллицы: нет знаков {' '.join(absent)}; "
                "укажите другой файл в delivery.file.font"
            )
        return face
    tried: list[str] = []
    for candidate in candidate_fonts():
        if not candidate.is_file():
            continue
        tried.append(str(candidate))
        try:
            face = _load_cached(str(candidate))
        except FontError:
            continue  # битый или не TrueType файл в списке поиска — просто пропускаем
        if face.covers(CYRILLIC_PROBE):
            return face
    checked = f"проверены {', '.join(tried)}; " if tried else ""
    raise FontError(
        f"не найден шрифт TrueType с кириллицей для pdf: {checked}"
        "укажите путь в delivery.file.font"
    )


def _checked_path(path: str | Path) -> Path:
    """Путь к файлу шрифта: файл обязан существовать, иначе понятная ошибка."""
    file = Path(path)
    if not file.is_file():
        raise FontError(f"файл шрифта не найден: {file}")
    return file


def _parse(path: Path) -> TrueTypeFont:
    """Разобрать TTF: таблицы, метрики, карту знаков и данные глифов."""
    data = path.read_bytes()
    if data[:4] == b"ttcf":
        raise FontError(f"{path}: коллекция шрифтов (ttc) не поддержана, нужен ttf")
    if len(data) < 12:
        raise FontError(f"{path}: файл короче заголовка шрифта")
    tables = _tables(path, data)
    absent = [tag.decode() for tag in _REQUIRED_TABLES if tag not in tables]
    if absent:
        hint = "; у otf кривые CFF — нужен ttf" if b"glyf" not in tables else ""
        raise FontError(f"{path}: нет таблиц {', '.join(absent)}{hint}")
    head, hhea = tables[b"head"], tables[b"hhea"]
    units_per_em = _u16(head, 18)
    if units_per_em == 0:
        raise FontError(f"{path}: unitsPerEm шрифта равен нулю")
    num_glyphs = _u16(tables[b"maxp"], 4)
    if num_glyphs == 0:
        raise FontError(f"{path}: в шрифте нет глифов")
    advances, lsb = _hmtx(hhea, tables[b"hmtx"], num_glyphs)
    os2 = tables.get(b"OS/2", b"")
    ascent, descent = _vertical(hhea, os2)
    return TrueTypeFont(
        path=path,
        units_per_em=units_per_em,
        num_glyphs=num_glyphs,
        cmap=_cmap(path, tables[b"cmap"]),
        advances=advances,
        lsb=lsb,
        loca=_loca(head, num_glyphs, tables[b"loca"]),
        glyf=tables[b"glyf"],
        tables=tables,
        ascent=ascent,
        descent=descent,
        cap_height=_cap_height(os2, ascent),
        bbox=(_i16(head, 36), _i16(head, 38), _i16(head, 40), _i16(head, 42)),
        postscript_name=_postscript_name(path, tables.get(b"name", b"")),
    )


def _u16(data: bytes, at: int) -> int:
    """Двухбайтное беззнаковое по смещению: все числа шрифта — big-endian."""
    try:
        return int(struct.unpack_from(">H", data, at)[0])
    except struct.error as error:
        raise FontError(f"шрифт оборван: нет двух байт по смещению {at}") from error


def _i16(data: bytes, at: int) -> int:
    """Двухбайтное знаковое по смещению (``loca``, ``hmtx``, координаты)."""
    try:
        return int(struct.unpack_from(">h", data, at)[0])
    except struct.error as error:
        raise FontError(f"шрифт оборван: нет двух байт по смещению {at}") from error


def _u32(data: bytes, at: int) -> int:
    """Четырёхбайтное беззнаковое по смещению (``loca`` в длинном формате, ``cmap`` 12)."""
    try:
        return int(struct.unpack_from(">I", data, at)[0])
    except struct.error as error:
        raise FontError(f"шрифт оборван: нет четырёх байт по смещению {at}") from error


def _tables(path: Path, data: bytes) -> dict[bytes, bytes]:
    """Таблицы шрифта по тегам: каждая берётся по смещению и длине из каталога."""
    count = _u16(data, 4)
    found: dict[bytes, bytes] = {}
    for index in range(count):
        base = 12 + 16 * index
        if base + 16 > len(data):
            raise FontError(f"{path}: оборванный каталог таблиц шрифта")
        tag, _checksum, offset, length = struct.unpack_from(">4sIII", data, base)
        if offset + length > len(data):
            raise FontError(f"{path}: таблица {bytes(tag)!r} выходит за файл")
        found[bytes(tag)] = data[offset : offset + length]
    return found


def _loca(head: bytes, num_glyphs: int, table: bytes) -> tuple[int, ...]:
    """Смещения глифов в ``glyf``: ``short`` — по два байта с шагом 2, ``long`` — по четыре."""
    long_format = _i16(head, 50) == 1
    step = 4 if long_format else 2
    need = (num_glyphs + 1) * step
    if len(table) < need:
        raise FontError(f"loca короче {need} байт на {num_glyphs} глифов")
    if long_format:
        return tuple(_u32(table, step * index) for index in range(num_glyphs + 1))
    return tuple(2 * _u16(table, step * index) for index in range(num_glyphs + 1))


def _hmtx(
    hhea: bytes, hmtx: bytes, num_glyphs: int
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Ширины и левые отступы глифов из ``hhea``/``hmtx``.

    ``hmtx`` держит ``numberOfHMetrics`` пар «ширина + отступ» и по одному отступу на
    остальные глифы; ширина остальных наследуется от последней пары — так устроен формат.
    """
    metrics = max(1, _u16(hhea, 34))
    if len(hmtx) < 4 * metrics:
        raise FontError(f"hmtx короче {4 * metrics} байт на {metrics} записей ширины")
    advances = [_u16(hmtx, 4 * index) for index in range(metrics)]
    bearings = [_i16(hmtx, 4 * index + 2) for index in range(metrics)]
    tail = min((len(hmtx) - 4 * metrics) // 2, num_glyphs - metrics)
    bearings.extend(_i16(hmtx, 4 * metrics + 2 * index) for index in range(tail))
    return tuple(advances), tuple(bearings)


def _vertical(hhea: bytes, os2: bytes) -> tuple[int, int]:
    """Вертикальные метрики шрифта: ``usWinAscent``/``usWinDescent`` из ``OS/2``.

    У ``OS/2`` метрики описывают весь шрифт (включая диакритику), у ``hhea`` — строку
    шрифта; для PDF годится любая, но ``OS/2`` надёжнее: ``hhea`` в некоторых шрифтах
    описывает строку без запаса.
    """
    if len(os2) >= 78:
        return _u16(os2, 74), -_u16(os2, 76)
    return _i16(hhea, 4), _i16(hhea, 6)


def _cap_height(os2: bytes, ascent: int) -> int:
    """Высота прописной буквы: ``sCapHeight`` версии 2 и выше, иначе — высота подъёма."""
    if len(os2) >= 90 and _u16(os2, 0) >= 2:
        height = _i16(os2, 88)
        if height > 0:
            return height
    return ascent


def _name_records(name: bytes) -> tuple[tuple[int, int, int, bytes], ...]:
    """Записи таблицы ``name``: (платформа, кодировка, номер, строка)."""
    if len(name) < 6:
        return ()
    count, strings = _u16(name, 2), _u16(name, 4)
    records: list[tuple[int, int, int, bytes]] = []
    for index in range(count):
        base = 6 + 12 * index
        if base + 12 > len(name):
            break
        platform, encoding, _language, name_id, length, offset = struct.unpack_from(
            ">6H", name, base
        )
        raw = name[strings + offset : strings + offset + length]
        if len(raw) == length:
            records.append((int(platform), int(encoding), int(name_id), raw))
    return tuple(records)


def _decode_name(platform: int, encoding: int, raw: bytes) -> str:
    """Строка ``name``: у Windows и Unicode — UTF-16BE, у Macintosh — Latin-1."""
    codec = "latin-1" if platform == 1 and encoding == 0 else "utf-16-be"
    try:
        return raw.decode(codec).strip()
    except UnicodeDecodeError:
        return ""


def _pdf_name(text: str) -> str:
    """Имя для PDF: буквы, цифры и дефис — всё прочее там разделитель или пробел."""
    return "".join(char for char in text if char.isalnum() or char == "-")


def _postscript_name(path: Path, name: bytes) -> str:
    """Имя шрифта из ``name`` (PostScript name, затем семейство), иначе — имя файла."""
    records = _name_records(name)
    for name_id in (6, 1):
        for platform in (3, 0, 1):
            for platform_id, encoding_id, found_id, raw in records:
                if found_id != name_id or platform_id != platform:
                    continue
                text = _pdf_name(_decode_name(platform_id, encoding_id, raw))
                if text:
                    return text
    return _pdf_name(path.stem) or "Font"


def _cmap(path: Path, table: bytes) -> dict[int, int]:
    """Карта «код знака → номер глифа» из таблицы ``cmap``.

    Подтаблиц бывает несколько (Mac, Windows, Unicode); берётся самая понятная:
    Windows Unicode BMP (3, 1) формата 4, затем Windows Unicode (3, 10) или
    Unicode (0, 4) формата 12, затем любая разобранная. Формат 4 — основной в ttf,
    формат 12 нужен шрифтам со знаками вне BMP.
    """
    records = _cmap_records(table)
    for wanted in ((3, 1), (3, 10), (0, 4), (0, 3), (0, 6), (3, 0)):
        for platform, encoding, offset in records:
            if (platform, encoding) != wanted:
                continue
            parsed = _cmap_subtable(table, offset)
            if parsed:
                return parsed
    for _platform, _encoding, offset in records:
        parsed = _cmap_subtable(table, offset)
        if parsed:
            return parsed
    raise FontError(f"{path}: карта знаков не разобрана (нет подтаблицы формата 4 или 12)")


def _cmap_records(table: bytes) -> tuple[tuple[int, int, int], ...]:
    """Подтаблицы ``cmap``: (платформа, кодировка, смещение от начала таблицы)."""
    count = _u16(table, 2)
    records: list[tuple[int, int, int]] = []
    for index in range(count):
        base = 4 + 8 * index
        if base + 8 > len(table):
            raise FontError("cmap: оборванная запись подтаблицы")
        records.append((_u16(table, base), _u16(table, base + 2), _u32(table, base + 4)))
    return tuple(records)


def _cmap_subtable(table: bytes, offset: int) -> dict[int, int]:
    """Разобрать подтаблицу ``cmap``: форматы 4 и 12, прочие — пустая карта."""
    if offset + 2 > len(table):
        return {}
    fmt = _u16(table, offset)
    if fmt == 4:
        return _cmap_format4(table, offset)
    if fmt == 12:
        return _cmap_format12(table, offset)
    return {}


def _cmap_format4(table: bytes, at: int) -> dict[int, int]:
    """Формат 4: отрезки кодов BMP, номера глифов — со сдвигом или из массива.

    Код ``0xFFFF`` пропускается: в этом формате он означает конец таблицы, а не знак.
    """
    seg_count = _u16(table, at + 6) // 2
    ends = at + 14
    starts = ends + 2 * seg_count + 2  # +2: зарезервированный ноль между массивами
    deltas = starts + 2 * seg_count
    ranges = deltas + 2 * seg_count
    found: dict[int, int] = {}
    for index in range(seg_count):
        end = _u16(table, ends + 2 * index)
        start = _u16(table, starts + 2 * index)
        delta = _i16(table, deltas + 2 * index)
        range_offset = _u16(table, ranges + 2 * index)
        for code in range(start, min(end, 0xFFFE) + 1):
            if range_offset == 0:
                gid = (code + delta) & 0xFFFF
            else:
                address = ranges + 2 * index + range_offset + 2 * (code - start)
                gid = _u16(table, address) if address + 2 <= len(table) else 0
                if gid:
                    gid = (gid + delta) & 0xFFFF
            if gid:
                found[code] = gid
    return found


def _cmap_format12(table: bytes, at: int) -> dict[int, int]:
    """Формат 12: группы кодов подряд (знаки вне BMP)."""
    groups = _u32(table, at + 12)
    found: dict[int, int] = {}
    for index in range(groups):
        base = at + 16 + 12 * index
        if base + 12 > len(table):
            break
        start, end, gid = _u32(table, base), _u32(table, base + 4), _u32(table, base + 8)
        if end < start or end - start > 0x10000:  # битая таблица: группа необъятна
            break
        for code in range(start, end + 1):
            found[code] = gid + (code - start)
    return found


@dataclass(frozen=True)
class EmbeddedFont:
    """Подмножество шрифта, готовое к вложению в PDF (FR-30, Q17).

    Номера кодов (CID) — номера глифов подмножества, поэтому ``/CIDToGIDMap`` в PDF
    можно объявить как ``/Identity``, а :meth:`encode` отдаёт готовые двухбайтные коды
    для ``/Identity-H``.
    """

    name: str
    program: bytes
    units_per_em: int
    ascent: int
    descent: int
    cap_height: int
    bbox: tuple[int, int, int, int]
    widths: Mapping[int, int]
    codes: Mapping[str, int]
    replacements: Mapping[str, str]
    unicodes: Mapping[int, str]

    def encode(self, text: str) -> bytes:
        """Текст → двухбайтные коды ``Identity-H`` (в этом кодировании код и есть CID)."""
        out = bytearray()
        for char in text:
            for part in self.replacements.get(char, char):
                code = self.codes.get(part)
                if code is None:
                    raise FontError(
                        f"в подмножестве шрифта {self.name} нет знака {part!r}: "
                        "подмножество собрано не под этот текст"
                    )
                out += struct.pack(">H", code)
        return bytes(out)

    def width(self, text: str, size: float) -> float:
        """Ширина текста в пунктах: ширины знаков (1000 на кегль) на кегль ``size``."""
        total = 0
        for char in text:
            for part in self.replacements.get(char, char):
                total += self.widths.get(self.codes.get(part, 0), 0)
        return total * size / 1000.0

    def to_unicode(self) -> bytes:
        """Поток ``ToUnicode``: по коду виден знак, текст из PDF копируется читаемым.

        Без него из файла с ``Identity-H`` копировались бы номера глифов, а не слова.
        """
        items = sorted(self.unicodes.items())
        lines = [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin",
            "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def",
            "/CMapType 2 def",
            "1 begincodespacerange",
            "<0000> <FFFF>",
            "endcodespacerange",
        ]
        for at in range(0, len(items), 100):  # в блоке bfchar не больше 100 записей
            block = items[at : at + 100]
            lines.append(f"{len(block)} beginbfchar")
            lines.extend(
                f"<{code:04X}> <{char.encode('utf-16-be').hex().upper()}>"
                for code, char in block
            )
            lines.append("endbfchar")
        lines.extend(("endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"))
        return ("\n".join(lines) + "\n").encode("ascii")


def subset(face: TrueTypeFont, text: str) -> EmbeddedFont:
    """Подмножество шрифта ровно под знаки ``text`` (FR-30, Q17).

    В подмножество попадают использованные знаки и, у составных глифов, их
    компоненты: без компонентов составные буквы (например, «ё» в части шрифтов)
    поехали бы или исчезли. Знак, которого в шрифте нет, заменяется ASCII-двойником
    из :data:`SUBSTITUTES`; если двойника нет — :class:`FontError` с именем знака,
    чтобы о непригодности шрифта было сказано текстом, а не ромбиками на странице.
    """
    if not text:
        raise FontError("подмножество шрифта собирается под текст, а он пуст")
    drawn = _drawn_chars(face, text)
    # Двойник типографского знака может состоять из нескольких знаков («≥» → «>=»),
    # поэтому рисуемые знаки разворачиваются по одному.
    drawn_chars = {char for value in drawn.values() for char in value}
    # Глиф 0 (.notdef) обязан остаться первым и в подмножестве: с него начинается
    # ``loca``, и код 0 в PDF — это он же.
    wanted = {0, *(face.glyph(char) for char in drawn_chars)}
    glyphs = _glyph_closure(face, wanted)
    order = sorted(glyphs)
    position = {gid: index for index, gid in enumerate(order)}
    codes = {char: position[face.glyph(char)] for char in drawn_chars}
    widths = {position[gid]: round(face.scale(face.advance(gid))) for gid in order}
    unicode_to_code = {ord(char): code for char, code in codes.items()}
    return EmbeddedFont(
        name=face.base_font(),
        program=_font_file(face, order, position, unicode_to_code),
        units_per_em=face.units_per_em,
        ascent=round(face.scale(face.ascent)),
        descent=-round(face.scale(-face.descent)),
        cap_height=round(face.scale(face.cap_height)),
        bbox=tuple(round(face.scale(value)) for value in face.bbox),  # type: ignore[arg-type]
        widths=widths,
        codes=codes,
        replacements={char: value for char, value in drawn.items() if value != char},
        unicodes={code: char for char, code in codes.items()},
    )


def _drawn_chars(face: TrueTypeFont, text: str) -> dict[str, str]:
    """Что рисовать вместо каждого знака текста: сам знак или его ASCII-двойник."""
    drawn: dict[str, str] = {}
    absent: list[str] = []
    for char in text:
        if char in drawn:
            continue
        if face.has(char):
            drawn[char] = char
            continue
        twin = SUBSTITUTES.get(char)
        if twin is None or not face.covers(twin):
            absent.append(char)
            continue
        drawn[char] = twin
    if absent:
        listed = ", ".join(f"{char!r} (U+{ord(char):04X})" for char in absent)
        raise FontError(
            f"в шрифте {face.path} нет знаков {listed} и нет их ASCII-двойников; "
            "укажите другой файл в delivery.file.font"
        )
    return drawn


def _font_file(
    face: TrueTypeFont,
    order: Sequence[int],
    position: Mapping[int, int],
    unicode_to_code: Mapping[int, int],
) -> bytes:
    """Собрать подмножество: каталог таблиц, выровненные данные и сумма в ``head``.

    Состав таблиц минимальный, но достаточный для вложения в PDF (ISO 32000-1, 9.9):
    ``glyf``, ``head``, ``hhea``, ``hmtx``, ``loca``, ``maxp`` плюс ``cmap`` и
    ``post``. Хинты (``cvt ``/``fpgm``/``prep``) не переносятся: растеризатор PDF их
    не использует, а файл отчёта они увеличили бы в разы.
    """
    glyphs: list[bytes] = []
    for gid in order:
        data = face.glyph_data(gid)
        if len(data) >= 2 and _i16(data, 0) < 0:
            data = _remap_composite(data, position)
        glyphs.append(data)
    records = (
        (b"cmap", _cmap_table(unicode_to_code)),
        (b"glyf", b"".join(glyphs)),
        (b"head", _head_table(face)),
        (b"hhea", _hhea_table(face, len(order))),
        (b"hmtx", _hmtx_table(face, order)),
        (b"loca", _loca_table(glyphs)),
        (b"maxp", _maxp_table(face, len(order))),
        (b"post", _post_table()),
    )
    tables = sorted(records, key=lambda record: record[0])
    count = len(tables)
    selector = max(0, count.bit_length() - 1)
    search = 16 * (1 << selector)
    header = struct.pack(
        ">4sHHHH", b"\x00\x01\x00\x00", count, search, selector, count * 16 - search
    )
    offset = 12 + 16 * count
    directory = bytearray()
    body = bytearray()
    head_at = 0
    for tag, blob in tables:
        directory += struct.pack(">4sIII", tag, _checksum(blob), offset, len(blob))
        if tag == b"head":
            head_at = offset
        padded = blob + b"\x00" * (-len(blob) % 4)  # таблицы выровнены по 4 байта
        body += padded
        offset += len(padded)
    program = bytearray(header + bytes(directory) + bytes(body))
    adjustment = (_CHECKSUM_MAGIC - _checksum(bytes(program))) & 0xFFFFFFFF
    struct.pack_into(">I", program, head_at + 8, adjustment)
    return bytes(program)


def _checksum(data: bytes) -> int:
    """Контрольная сумма TrueType: сумма 32-битных слов, хвост добит нулями."""
    padded = data + b"\x00" * (-len(data) % 4)
    total = 0
    for at in range(0, len(padded), 4):
        total += int.from_bytes(padded[at : at + 4], "big")
    return total & 0xFFFFFFFF


def _cmap_table(unicode_to_code: Mapping[int, int]) -> bytes:
    """``cmap`` подмножества: формат 4, по отрезку на знак плюс конец таблицы.

    Отрезок на каждый знак — простая и верная запись: подмножество маленькое, а
    склеивать соседние коды в один отрезок незачем. Последний отрезок ``0xFFFF``
    ведёт на ``.notdef``: так требует формат.
    """
    codes = sorted(unicode_to_code)
    ends = [*codes, 0xFFFF]
    starts = [*codes, 0xFFFF]
    deltas = [(unicode_to_code[code] - code) & 0xFFFF for code in codes]
    deltas.append(1)  # 0xFFFF + 1 = 0: конец таблицы ведёт на .notdef
    seg_count = len(ends)
    selector = max(0, seg_count.bit_length() - 1)
    search = 2 * (1 << selector)
    subtable = (
        struct.pack(
            ">HHHHHHH",
            4,
            16 + 8 * seg_count,
            0,
            2 * seg_count,
            search,
            selector,
            2 * seg_count - search,
        )
        + _halves(ends)
        + b"\x00\x00"  # reservedPad между массивами отрезков
        + _halves(starts)
        + _halves(deltas)
        + _halves([0] * seg_count)
    )
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + subtable


def _halves(values: Iterable[int]) -> bytes:
    """Массив 16-битных чисел: так записаны почти все массивы ``cmap``."""
    return b"".join(struct.pack(">H", value) for value in values)


def _loca_table(glyphs: Sequence[bytes]) -> bytes:
    """``loca`` подмножества в длинном формате: смещения глифов в ``glyf``."""
    offsets = [0]
    for glyph in glyphs:
        offsets.append(offsets[-1] + len(glyph))
    return b"".join(struct.pack(">I", value) for value in offsets)


def _hmtx_table(face: TrueTypeFont, order: Sequence[int]) -> bytes:
    """``hmtx`` подмножества: на каждый глиф пара «ширина + левый отступ»."""
    return b"".join(
        struct.pack(">Hh", face.advance(gid), face.left_side_bearing(gid)) for gid in order
    )


def _head_table(face: TrueTypeFont) -> bytes:
    """``head`` подмножества: длинный ``loca`` и обнулённая сумма для пересчёта."""
    table = bytearray(face.tables[b"head"])
    struct.pack_into(">I", table, 8, 0)   # checkSumAdjustment считает _font_file
    struct.pack_into(">h", table, 50, 1)  # indexToLocFormat: 1 — длинный loca
    return bytes(table)


def _hhea_table(face: TrueTypeFont, count: int) -> bytes:
    """``hhea`` подмножества: ширина есть у каждого глифа подмножества."""
    table = bytearray(face.tables[b"hhea"])
    struct.pack_into(">H", table, 34, count)  # numberOfHMetrics
    return bytes(table)


def _maxp_table(face: TrueTypeFont, count: int) -> bytes:
    """``maxp`` подмножества: число глифов; прочие максимумы остаются от шрифта."""
    table = bytearray(face.tables[b"maxp"])
    struct.pack_into(">H", table, 4, count)  # numGlyphs
    return bytes(table)


def _post_table() -> bytes:
    """``post`` версии 3: без имён глифов — в подмножестве они не нужны."""
    return struct.pack(">I", 0x00030000) + b"\x00" * 28


def _glyph_closure(face: TrueTypeFont, gids: Iterable[int]) -> set[int]:
    """Замкнуть набор глифов по компонентам составных глифов.

    Составной глиф (``numberOfContours < 0``) ссылается на другие глифы: если их не
    перенести, буква нарисуется без части или исчезнет совсем.
    """
    found = set(gids)
    pending = list(found)
    while pending:
        data = face.glyph_data(pending.pop())
        if len(data) >= 2 and _i16(data, 0) < 0:
            for component in _components(data):
                if component not in found:
                    found.add(component)
                    pending.append(component)
    return found


def _component_steps(glyph: bytes) -> tuple[tuple[int, int], ...]:
    """Компоненты составного глифа: (номер глифа, смещение записи номера).

    Флаги компонента говорят, какой длины аргументы и матрица преобразования; шагать
    по глифу можно только разобрав их (ISO/IEC 14496-22, «glyf», составные глифы).
    """
    steps: list[tuple[int, int]] = []
    at = 10  # numberOfContours (2 байта) и рамка глифа (8 байт)
    while True:
        flags = _u16(glyph, at)
        steps.append((_u16(glyph, at + 2), at + 2))
        at += 4
        at += 4 if flags & 0x0001 else 2  # ARG_1_AND_2_ARE_WORDS: две пары по 2 байта
        if flags & 0x0008:                # WE_HAVE_A_SCALE
            at += 2
        elif flags & 0x0040:              # WE_HAVE_AN_X_AND_Y_SCALE
            at += 4
        elif flags & 0x0080:              # WE_HAVE_A_TWO_BY_TWO
            at += 8
        if not flags & 0x0020:            # MORE_COMPONENTS
            break
    return tuple(steps)


def _components(glyph: bytes) -> tuple[int, ...]:
    """Номера глифов-компонентов составного глифа."""
    return tuple(gid for gid, _at in _component_steps(glyph))


def _remap_composite(glyph: bytes, position: Mapping[int, int]) -> bytes:
    """Переписать номера компонентов составного глифа на номера подмножества."""
    patched = bytearray(glyph)
    for gid, at in _component_steps(glyph):
        if gid not in position:
            raise FontError(f"компонент {gid} не попал в подмножество шрифта")
        struct.pack_into(">H", patched, at, position[gid])
    return bytes(patched)
