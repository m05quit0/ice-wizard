"""Отчёт в markdown (FR-30): то же, что в консоли, плюс подробности FR-32.

Консольный отчёт показывает главное — рейтинг и причины; ``md`` добавляет то, без
чего прогон нельзя проверить: параметры модели, происхождение начального
состояния, координаты и среднюю глубину водоёма, целевой момент с толщиной льда в
нём (таблица суток несёт их полдень, а карточка зовёт момент цели, FR-24), хроники
полевых замеров, разбивку по суткам (толщина, снег, температура, ATDD) и качество
ряда (1.10, FR-32). Координаты водоёма ведут на карты: рядом со значениями стоят
ссылки на Яндекс.Карты и OpenStreetMap (FR-02), а ``pdf`` делает их кликабельными.
Источники данных названы в подвале, и там же один раз
(FR-37, ICE-91): в карточке локации стоит её точка данных, а лицензия
источника — в сводке. Файл пишется в UTF-8 (NFR-5) — это забота доставки
(ICE-44), здесь только текст.

Рейтинг в ``md`` — картинки мест по суткам (ICE-79, ICE-80), по одной на группу
средней глубины водоёмов (ICE-119): ссылка адресуется ключом группы, а не
``location_id`` — своего идентификатора у таблицы нет, — и весь раздел «Рейтинг»
состоит из подразделов с именами групп, по картинке в каждом. Отдельной таблицы мест
в файле нет: печатать рейтинг дважды, таблицей и картинкой, значит заставлять читателя
сверять две записи одного и того же. Таблица осталась у текстовых каналов (консоль,
``csv``, ``json`` — FR-27), а числа каждой локации — в её карточке ниже (FR-32).
Сквозной рейтинг прогона (FR-26) остаётся у карточек и выгрузок, а места таблиц
считаются внутри группы — об этом говорит подвал картинки (ICE-119).

Раздел «НЕ ВОШЛИ В ОТЧЁТ» называет локации, по которым прогон не состоялся
(ICE-83): строки у них нет, и без этой секции пропажа водоёма читалась бы как
«его и не было» (FR-32, FR-35).

Раздел «НЕТ ДАННЫХ» называет то, по чему считать нечего вовсе (нет ряда или
покрытие ниже ``data.min_coverage``): места по толщине такой локации не поставить,
и без раздела причина пропала бы. Непригодность к целевому моменту — не этот
случай: лёд ниже порога, отсутствие льда, глубокий снег, таяние и оттепель стоят
пометками в карточке водоёма, а место и строка у водоёма остаются (ICE-116).

Раздела «Предупреждения» в ``md`` и ``pdf`` нет — ни сводкой на прогон, ни
отдельным списком (ICE-117, решение владельца): пометка стоит пунктом карточки
своего водоёма, рядом с числами, которых она касается, а сводка на прогон
повторяла бы те же слова второй раз. Отчуждают файл целиком, и на листе с
карточками повторов было бы ровно столько, сколько водоёмов. Сводный список на
прогон печатает консоль (1.10): карточек у неё нет, а в столбце «Статус» стоит
лишь первая пометка короткой подписью.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from .. import __version__
from .model import (
    DASH,
    DailyBreakdown,
    LocationReport,
    Report,
    cm_text,
    cm_value,
    moment_pair,
    number_text,
    thresholds_line,
)
from .ranking_chart import ranking_tables
from .texts import CORRIDOR_NOTE, DISCLAIMER

__all__ = ["day_table", "map_links", "md_table", "render_markdown"]


def md_table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """Таблица markdown с выравниванием по правому краю для чисел (1.10)."""
    body = [tuple(_cell(cell) for cell in row) for row in rows]
    widths = [len(cell) for cell in header]
    for row in body:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], len(cell))
    align = tuple(index == 0 or 2 <= index < len(header) - 1 for index in range(len(header)))
    divider = (
        "| "
        + " | ".join(
            ("---:" if right else ":---").ljust(width, "-")
            for right, width in zip(align, widths, strict=True)
        )
        + " |"
    )
    lines = [_line(header, widths, align), divider]
    lines.extend(_line(row, widths, align, strict=False) for row in body)
    return "\n".join(lines)


def _line(
    cells: Sequence[str],
    widths: Sequence[int],
    align: Sequence[bool],
    *,
    strict: bool = True,
) -> str:
    """Строка таблицы: ячейки добиваются до ширины столбца.

    Шапка сверяется по длине строго (её ширины и выравнивание считаются по ней
    самой), строки — нет: лишние ячейки отбрасываются, чтобы одна разъехавшаяся
    строка не ломала таблицу целиком.
    """
    padded = (
        _pad(cell, width, right) for cell, width, right in zip(cells, widths, align, strict=strict)
    )
    return "| " + " | ".join(padded) + " |"


def render_markdown(report: Report, *, images: Mapping[str, str] | None = None) -> str:
    """Полный ``md``-отчёт: шапка, рейтинг, подробности и подвал.

    ``images`` — картинки-спутники: ``location_id`` → путь относительно самого
    ``md`` (ICE-73), а картинка мест — по зарезервированному ключу (ICE-79). Путь
    относительный, потому что отчёт с картинками пересылают целиком, каталогом:
    абсолютный путь у чужого читателя сломался бы, а картинки живут рядом с
    отчётом в подкаталоге ``img``.
    """
    links = images or {}
    blocks = [_title(report)]
    rating = _rating(report, links)
    if rating:
        blocks.append(rating)
    details = _details(report, links)
    if details:
        blocks.append(details)
    no_data = _section("НЕТ ДАННЫХ", report.no_data_lines)
    if no_data:
        blocks.append(no_data)
    dropped = _section("НЕ ВОШЛИ В ОТЧЁТ", report.dropped_lines)
    if dropped:
        blocks.append(dropped)
    # Раздела «Предупреждения» здесь нет намеренно (ICE-117): пометки стоят
    # пунктами карточек выше, а сводный список прогона печатает консоль (1.10).
    blocks.append(_footer(report))
    return "\n\n".join(blocks) + "\n"


def _title(report: Report) -> str:
    """Шапка отчёта: что посчитано, чем, по какой сборке и по каким порогам (FR-32, FR-39).

    Сборка — пункт, а не число в самом заголовке: заголовок PDF рисуется одной
    строкой без переноса (ICE-128), а номер растёт на каждом коммите и однажды
    вышел бы за ширину набора. Число берётся из :data:`icewizard.__version__` —
    то же, что печатает ``icewizard --version``, — а не из настроек прогона (P2).

    Целевого дня здесь нет: цель — полдень ближайших суток (FR-24), и день называть нечего.
    """
    tz_name = report.common_timezone()
    lines = [
        f"# Бюллетень ледовой обстановки Ice Wizard ({report.generated_at.date().isoformat()})",
        "",
        _bullet("Расчёт", moment_pair(report.generated_at, tz_name)),
        _bullet("Модель", f"{report.model}, шаг {report.step_hours:g} ч"),
        _bullet("Сборка", __version__),
        _bullet("Пороги", thresholds_line(report.thresholds)),
    ]
    window = report.window_text()
    if window is not None:
        lines.append(_bullet("Окно прогноза", window))
    start = _common_initial_state(report)
    if start:
        lines.append(_bullet("Начальное состояние", start))
    params = _params_text(report)
    if params:
        lines.append(_bullet("Параметры модели", params))
    return "\n".join(lines)


def _params_text(report: Report) -> str:
    """Параметры модели одной строкой (FR-32); пусто — заданы умолчания модели."""
    return ", ".join(
        f"{name} = {number_text(value)}" for name, value in sorted(report.model_params.items())
    )


def _common_initial_state(report: Report) -> str:
    """Общее происхождение начального состояния; пусто — у локаций оно разное."""
    states = {item.meta.initial_state for item in report.locations if item.meta.initial_state}
    return states.pop() if len(states) == 1 else ""


def _rating(report: Report, images: Mapping[str, str]) -> str:
    """Раздел «Рейтинг»: таблицы мест по группам глубины, а не таблица (ICE-80, ICE-119).

    Рейтинг в ``md`` — это картинки и есть (ICE-79): отдельной таблицы мест в файле
    нет, чтобы один и тот же рейтинг не печатался дважды; таблица осталась у
    текстовых каналов (консоль, ``csv``, ``json``), а числа локации — в её карточке
    ниже (FR-32).

    Таблиц столько, сколько групп по средней глубине (:func:`ranking_tables`): у каждой
    своя картинка и свой подраздел с именем группы. Места считаются внутри группы,
    поэтому место в подписи карточки (FR-26) и место строки таблицы — разные числа, и об
    этом сказано подвалом самой картинки: её отчуждают от отчёта (P1). Ссылки
    адресуются ключами групп (``ranking-shallow``), а не ``location_id``: у таблицы
    своего идентификатора нет (ICE-79). Подраздела нет, если картинки нет (в группе нет
    суток): пустая таблица сказала бы «мест нет» вместо «данных нет» (P7), а подраздел
    без картинки — что рейтинг группы есть.
    """
    blocks: list[str] = []
    for table in ranking_tables(report):
        link = images.get(table.key, "")
        if not link:
            continue
        blocks.append(
            "\n".join(
                (
                    f"### {table.heading}",
                    "",
                    f"![Рейтинг: места водоёмов по суткам — {table.heading.lower()}]({link})",
                )
            )
        )
    if not blocks:
        return ""
    return "\n\n".join(("## Рейтинг", *blocks))


def _details(report: Report, images: Mapping[str, str]) -> str:
    """Раздел «Водоёмы»: карточка каждой локации с графиком и сутками (FR-32, 1.10)."""
    if not report.locations:
        return ""
    cards = (
        _location(item, images.get(item.location_id, "")) for item in report.locations
    )
    return "\n\n".join(("## Водоёмы", *cards))


def _location(item: LocationReport, image: str) -> str:
    """Карточка локации: место, величины, картинка, провайдер, данные и атрибуция (FR-32)."""
    meta = item.meta
    entry = item.entry
    title = f"### {item.rank_text}. {item.name} (`{item.location_id}`)"
    if entry.rank is None:
        title = f"### {item.name} (`{item.location_id}`) — нет данных"
    lines = [title, "", *_location_facts(item), ""]
    if image:
        lines.extend((f"![График: {item.name}]({image})", ""))
    lines.append(f"#### Сутки окна ({meta.timezone})")
    lines.append("")
    lines.append(day_table(item.daily))
    return "\n".join(lines)


def map_links(lat: float, lon: float) -> str:
    """Ссылки на карты по координатам водоёма: Яндекс.Карты и OpenStreetMap (FR-02).

    По координатам видно, где водоём, но проверить это глазами можно лишь на карте,
    поэтому рядом со значениями стоят ссылки на обе. У Яндекса точка задаётся
    ``pt=долгота,широта`` — вместе с масштабом 15 и слоем карты; у OpenStreetMap —
    метка ``mlat``/``mlon`` и центр ``#map=масштаб/широта/долгота``. Порядок величин
    в адресах разный, и это не опечатка: каждый сервис читает свои параметры сам.
    """
    yandex = f"https://yandex.ru/maps/?pt={lon:.5f},{lat:.5f}&z=15&l=map"
    osm = (
        "https://www.openstreetmap.org/"
        f"?mlat={lat:.5f}&mlon={lon:.5f}#map=15/{lat:.5f}/{lon:.5f}"
    )
    return f"[Яндекс.Карты]({yandex}), [OpenStreetMap]({osm})"


def _location_facts(item: LocationReport) -> list[str]:
    """Список подробностей локации: по одному факту в пункте (FR-32).

    Точка данных (станция или пункт) у локации своя и стоит здесь — по ней ищут
    архив (FR-03, FR-37). Координаты и средняя глубина — из паспорта локации
    (FR-02): по ним видно, где водоём и по какой глубине считалось остывание
    воды, а рядом с координатами стоят ссылки на Яндекс.Карты и OpenStreetMap
    (:func:`map_links`) — по ним место и проверяют глазами. У паспорта без записи
    конфига координат и глубины нет — пункт тогда не печатается (P7). Лицензия и
    условия источника — одни на прогон, поэтому стоят в сводке подвала, а не в
    карточке каждого водоёма (ICE-91). Причина
    отсутствия прогноза — не атрибуция, а факт локации (FR-16), и она остаётся
    здесь: без неё читатель карточки не знает, почему окно кончилось архивом.
    Замеры идут одним пунктом «Замеры» со списком (1.6, 1.10): их у локации бывает
    несколько, и каждый сделал с расчётом своё, а слово «Замер» на каждой записи
    повторяло бы само себя.
    """
    meta, entry = item.meta, item.entry
    lines = [_bullet("Место", "нет данных" if entry.rank is None else str(entry.rank))]
    if meta.lat is not None and meta.lon is not None:
        place = f"{meta.lat:.5f}, {meta.lon:.5f} — {map_links(meta.lat, meta.lon)}"
        lines.append(_bullet("Координаты", place))
    if meta.depth_m is not None:
        lines.append(_bullet("Глубина", f"{meta.depth_m:g} м"))
    if entry.h_ice_start_m is not None:
        lines.append(_bullet("Лёд сегодня", cm_text(entry.h_ice_start_m)))
    if entry.target_time is None:
        lines.append(_bullet("Целевой момент", f"нет данных ({DASH})"))
    else:
        lines.append(_bullet("Целевой момент", item.target_text))
        ice = f"{cm_text(entry.h_ice_m)} ({_delta_text(entry.dh_24h_m)})"
        lines.append(_bullet("Лёд в целевом моменте", ice))
        snow = f"{cm_text(entry.h_snow_m)}, масса {entry.m_snow_kg_m2:.2f} кг/м²"
        lines.append(_bullet("Снег", snow))
        corridor = item.corridor_text
        if corridor:
            lines.append(_bullet("Коридор эмпирических методов", corridor))
    if meta.provider_id or meta.point:
        provider = meta.provider_id or meta.provider_type
        kind = "" if meta.provider_type in ("", provider) else f" ({meta.provider_type})"
        point = f", точка: {meta.point}" if meta.point else ""
        lines.append(_bullet("Провайдер", f"{provider}{kind}{point}"))
    if item.forecast_from is None and meta.forecast_attribution:
        # Прогноза в окне нет, и причина названа строкой паспорта (FR-16): это факт
        # локации, а не атрибуция источника, — сама атрибуция стоит в сводке (ICE-91).
        lines.append(_bullet("Прогноз", meta.forecast_attribution))
    if meta.initial_state:
        lines.append(_bullet("Начальное состояние", meta.initial_state))
    if item.measurements:
        # Хроника замеров — один пункт «Замеры» со списком наблюдений (1.6, 1.10):
        # по ней видно, чем ряд подтверждён и чего в нём не хватает, а не только
        # то, что сказал замер, задавший старт (P7). Замеров у локации бывает
        # несколько, и слово «Замер» на каждой записи повторяло бы само себя,
        # поэтому подпись здесь одна, а моменты показаны по часам локации.
        lines.append(_group("Замеры"))
        lines.extend(f"  - {record.text(meta.timezone)}" for record in item.measurements)
    lines.append(_bullet("Данные", item.data_text))
    if item.seam_text:
        seam = item.seam_text.split(": ", 1)[1] + " — стык архива и прогноза"
        lines.append(_bullet("Стык", seam))
    if entry.hazards:
        lines.append(_bullet("Риск-флаги", ", ".join(entry.hazards)))
    for note in entry.exclusions:
        lines.append(_bullet("Нет данных", f"{note.text} (`{note.code}`)"))
    for note in entry.warnings:
        lines.append(_bullet("Предупреждение", f"{note.text} (`{note.code}`)"))
    return lines


def _delta_text(delta_m: float | None) -> str:
    """Прирост льда за сутки: ``+0.7 см`` / ``-0.3 см``; ``None`` — ряда не хватило."""
    if delta_m is None:
        return f"прирост за сутки {DASH}"
    sign = "+" if delta_m >= 0 else "−"
    return f"прирост за сутки {sign}{cm_text(abs(delta_m))}"


def _pad(cell: str, width: int, right: bool) -> str:
    """Добить ячейку до ширины столбца: числа — слева пробелы, текст — справа."""
    return cell.rjust(width) if right else cell.ljust(width)


def _cell(value: str) -> str:
    """Экранировать ячейку: ``|`` и переводы строк ломают таблицу markdown."""
    return value.replace("|", "\\|").replace("\n", " ")


def _bullet(label: str, value: str) -> str:
    """Список подробностей локации: пункт только с непустым значением."""
    return f"- **{label}:** {value}"


def _group(label: str) -> str:
    """Пункт карточки без значения: значения несут его подпункты (1.10)."""
    return f"- **{label}:**"


def day_table(days: Sequence[DailyBreakdown]) -> str:
    """Разбивка по суткам (FR-32, 1.10): лёд, снег, температура и ATDD.

    Пропуск температуры показывается прочерком, а не нулём (P7), а ``Часов``
    показывает, сколько часов суток было в ряду: ``24`` — сутки полные.
    """
    if not days:
        return f"Данных по суткам нет ({DASH})."
    header = (
        "Сутки",
        "Лёд, см",
        "Прирост, см",
        "Снег, см",
        "Снег, кг/м²",
        "T мин, °C",
        "T сред, °C",
        "T макс, °C",
        "ATDD, °C·сут",
        "Часов",
    )
    rows = [
        (
            day.day.isoformat(),
            cm_value(day.h_ice_m),
            DASH if day.dh_m is None else f"{day.dh_m * 100:+.1f}",
            cm_value(day.h_snow_m),
            f"{day.m_snow_kg_m2:.2f}",
            DASH if day.temp_min_c is None else f"{day.temp_min_c:.1f}",
            DASH if day.temp_avg_c is None else f"{day.temp_avg_c:.1f}",
            DASH if day.temp_max_c is None else f"{day.temp_max_c:.1f}",
            f"{day.atdd_c_day:.2f}",
            f"{day.hours} из 24",
        )
        for day in days
    ]
    return md_table(header, rows)


def _section(title: str, lines: Iterable[str]) -> str:
    """Раздел-список: заголовок и пункты (разделы 1.10)."""
    items = tuple(lines)
    if not items:
        return ""
    return "\n".join((f"## {title}", "", *(f"- {line}" for line in items)))


def _footer(report: Report) -> str:
    """Подвал отчёта: дисклеймер FR-38, оговорка о коридоре и сводка источников.

    Источники называются здесь, и здесь же один раз (ICE-91): атрибуции у локаций
    нет — её заменила сводка «имя источника — лицензия и условия (точки данных: …)»
    (FR-37), иначе лицензия повторялась бы в карточке каждого водоёма.
    """
    lines = ["---", "", DISCLAIMER]
    if any(item.corridor is not None for item in report.locations):
        lines.extend(("", CORRIDOR_NOTE))
    sources = report.source_summary
    if sources:
        lines.extend(("", "**Источники данных (FR-37):**", ""))
        lines.extend(f"- {text}" for text in sources)
    return "\n".join(lines)
