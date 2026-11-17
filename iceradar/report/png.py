"""Запись PNG: свой кодек на стандартной библиотеке (NFR-2, NFR-8).

Картинка отчёта — обычный ``png``-файл с настоящими пикселями: он открывается
чем угодно (просмотрщик, мессенджер, презентация) и не требует ни сети, ни
сторонних библиотек. Поэтому здесь только ``zlib`` и ``struct`` из stdlib: ни
Pillow, ни внешнего конвертера (NFR-2).

Что пишется:

* подпись PNG и три обязательных чанка — ``IHDR``, ``IDAT``, ``IEND``;
* truecolor без альфы (``color type 2``), 8 бит на канал, без чересстрочности:
  прозрачность отчёту не нужна, а цветовые таблицы усложнили бы чтение;
* строки пикселей жмутся ``zlib`` целиком, без разбиения на несколько ``IDAT``.

Фильтрация строк (типы 0…4 PNG) выбрана по факту содержимого, но без
попиксельной арифметики: у картинки отчёта строки либо повторяют предыдущую,
либо залиты одним цветом, поэтому двух частных случаев хватает, а полный
перебор фильтров на Python был бы дороже самого рисования (NFR-3). Проверка
результата — :func:`read_png`, он же нужен тестам: размеры берутся из ``IHDR``,
а восстановленные пиксели — из ``IDAT``.
"""

from __future__ import annotations

import struct
import zlib

__all__ = ["PNG_SIGNATURE", "encode_png", "read_png"]

#: Первые восемь байт любого PNG (RFC 2083, 3.1).
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: Байт на пиксель: truecolor 8 бит без альфы.
_BYTES_PER_PIXEL = 3

#: Тип цвета ``IHDR``: truecolor (RFC 2083, 4.1.1.1).
_COLOR_TYPE_RGB = 2

#: Фильтры строк PNG: ``None`` (0), ``Sub`` (1), ``Up`` (2). Другие не пишем.
_FILTER_NONE = 0
_FILTER_SUB = 1
_FILTER_UP = 2


def encode_png(
    width: int, height: int, pixels: bytes, *, level: int = 9, source: str = ""
) -> bytes:
    """Собрать PNG из готовых пикселей: ``width × height`` по три байта на точку.

    ``pixels`` — строки сверху вниз, в строке по три байта (R, G, B) на точку;
    длина обязана совпадать с размерами, иначе это ошибка сборки картинки, а не
    повод записать битый файл (P7). ``source`` попадает в текстовый чанк ``tEXt``
    — по нему видно, чем нарисован файл (NFR-8: воспроизводимость).
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"размер картинки должен быть положительным: {width}×{height}")
    row_bytes = width * _BYTES_PER_PIXEL
    expected = row_bytes * height
    if len(pixels) != expected:
        raise ValueError(
            f"пикселей {len(pixels)} байт, ожидалось {expected} ({width}×{height}×3)"
        )
    raw = bytearray()
    previous = bytes(row_bytes)
    for index in range(height):
        row = pixels[index * row_bytes : (index + 1) * row_bytes]
        kind, payload = _filter_row(row, previous)
        raw.append(kind)
        raw += payload
        previous = row
    header = struct.pack(">IIBBBBB", width, height, 8, _COLOR_TYPE_RGB, 0, 0, 0)
    body = bytearray(PNG_SIGNATURE)
    body += _chunk(b"IHDR", header)
    if source:
        body += _chunk(b"tEXt", b"Software\x00" + source.encode("utf-8"))
    body += _chunk(b"IDAT", zlib.compress(bytes(raw), level))
    body += _chunk(b"IEND", b"")
    return bytes(body)


def _filter_row(row: bytes, previous: bytes) -> tuple[int, bytes]:
    """Выбрать фильтр строки: повтор предыдущей, одноцветная заливка или без фильтра.

    ``Up`` обнуляет строку, совпавшую с предыдущей, ``Sub`` — одноцветную (дальше
    первого пикселя разности нулевые), всё прочее пишется как есть. Результат —
    тот же, что дал бы полный перебор фильтров по минимуму суммы: у картинки
    отчёта нет градиентов, где фильтрация выигрывает в размере.
    """
    if row == previous:
        return _FILTER_UP, bytes(len(row))
    if row[:3] * (len(row) // 3) == row:
        return _FILTER_SUB, row[:3] + bytes(len(row) - 3)
    return _FILTER_NONE, row


def _chunk(tag: bytes, payload: bytes) -> bytes:
    """Чанк PNG: длина, имя, данные и CRC по имени и данным (RFC 2083, 3.2)."""
    return (
        struct.pack(">I", len(payload))
        + tag
        + payload
        + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    )


def read_png(data: bytes) -> tuple[int, int, bytes]:
    """Прочитать PNG обратно: ``(ширина, высота, пиксели)`` — проверка записи.

    Читается ровно то, что пишет :func:`encode_png` (truecolor, фильтры 0…2, один
    ``IDAT``); каждый чанк сверяется по CRC, а несоответствие размеров — ошибка.
    Нужен тестам и разбору сохранённого файла: молча вернуть «похожие» пиксели
    хуже, чем сказать, что файл испорчен (P7).
    """
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("файл не начинается с подписи PNG")
    position = len(PNG_SIGNATURE)
    width = height = 0
    compressed = bytearray()
    while position + 12 <= len(data):
        (length,) = struct.unpack(">I", data[position : position + 4])
        tag = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        stored = struct.unpack(">I", data[position + 8 + length : position + 12 + length])[0]
        if len(payload) != length or (zlib.crc32(tag + payload) & 0xFFFFFFFF) != stored:
            raise ValueError(f"чанк {tag!r} испорчен: CRC не совпал")
        position += 12 + length
        if tag == b"IHDR":
            width, height = struct.unpack(">II", payload[:8])
            depth, color, interlace = struct.unpack(">BBB", payload[8:11])
            if (depth, color, interlace) != (8, _COLOR_TYPE_RGB, 0):
                raise ValueError("ожидается truecolor 8 бит без чересстрочности")
        elif tag == b"IDAT":
            compressed += payload
        elif tag == b"IEND":
            break
    if not width or not height:
        raise ValueError("в файле нет IHDR")
    row_bytes = width * _BYTES_PER_PIXEL
    raw = zlib.decompress(bytes(compressed))
    if len(raw) != (row_bytes + 1) * height:
        raise ValueError("в IDAT не тот объём данных, что обещал IHDR")
    pixels = bytearray()
    previous = bytes(row_bytes)
    for index in range(height):
        start = index * (row_bytes + 1)
        row = _unfilter(raw[start], raw[start + 1 : start + 1 + row_bytes], previous)
        pixels += row
        previous = row
    return width, height, bytes(pixels)


def _unfilter(kind: int, payload: bytes, previous: bytes) -> bytes:
    """Восстановить строку: обратные операции фильтров 0…2 (RFC 2083, 6)."""
    if kind == _FILTER_NONE:
        return payload
    if kind == _FILTER_UP:
        return bytes((value + previous[index]) & 0xFF for index, value in enumerate(payload))
    if kind == _FILTER_SUB:
        result = bytearray(payload)
        for index in range(_BYTES_PER_PIXEL, len(result)):
            result[index] = (result[index] + result[index - _BYTES_PER_PIXEL]) & 0xFF
        return bytes(result)
    raise ValueError(f"фильтр строки {kind} не поддержан")

