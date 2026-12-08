"""Проверки командной строки (1.9): ``run``/``history``/``fetch``, ключи и коды возврата.

Сеть и «сейчас» в проверках не участвуют: источник — заглушка, момент прогона
подменяется (``icewizard.cli.utc_now``), конфиг — пример ``config.example.yaml`` (1.6).
Коды возврата проверяются по FR-35: ``0`` — успех, ``1`` — внутренняя ошибка,
``2`` — ошибка настроек, ``3`` — данных нет, ``4`` — частичный успех.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from icewizard import cli
from icewizard.config import Config, ProviderConfig, tz_database_available
from icewizard.pipeline import RunOutcome, run_pipeline
from icewizard.providers.base import (
    HourlyPoint,
    HourlySeries,
    NoDataError,
    ProviderError,
    ProviderPoint,
    SeriesKind,
    hour_key,
)
from icewizard.report.pdf import PDF_HEADER, page_count
from icewizard.report.png import PNG_SIGNATURE
from icewizard.report.truetype import FontError, load_font

UTC = timezone.utc
#: Момент прогона в проверках: позже даты замера примера конфига (2024-12-01).
NOW = datetime(2025, 1, 10, 9, 30, tzinfo=UTC)
EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.yaml"
FROST_C = -12.0
WIND_MS = 3.0
CLOUD_FRACTION = 0.5
#: Штамп имени файла: момент прогона :data:`NOW` в поясе ``delivery.time_zone`` (FR-30).
#: Пример конфига задаёт UTC, поэтому штамп совпадает с UTC-временем момента расчёта.
RUN_STAMP = "2025-01-10-0930"


# --- Заглушки источника и часов ------------------------------------------------


class _StubProvider:
    """Источник-заглушка: ровный мороз по запрошенному интервалу (FR-06).

    Настоящий источник командам не нужен: проверяется, что они делают с рядом
    (окно, отчёт, файл, код возврата). ``fail`` делает источник «упавшим» — так
    проверяются коды 3 и 4 (FR-32, FR-35).
    """

    type = "stub"

    def __init__(
        self, provider_id: str = "senezh", *, fail: bool = False, now: datetime = NOW
    ) -> None:
        self.id = provider_id
        self.attribution = f"заглушка {provider_id}"
        self.fail = fail
        self.now = now
        self.calls: list[str] = []

    def _series(self, start: datetime, hours: int, kind: SeriesKind) -> HourlySeries:
        """Ряд-константа от ``start`` на ``hours`` часов: пропусков нет (1.6)."""
        if hours < 1:
            raise NoDataError("заглушка: часов нет")
        points = [
            HourlyPoint(
                time_utc=start + timedelta(hours=index),
                temp_c=FROST_C,
                wind_ms=WIND_MS,
                cloud_fraction=CLOUD_FRACTION,
            )
            for index in range(hours)
        ]
        return HourlySeries.from_points(points, source=self.attribution, kind=kind)

    def fetch_archive(self, point: ProviderPoint, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Архив ровно за запрошенный интервал включительно (шаг 1 ч)."""
        self.calls.append("archive")
        if self.fail:
            raise ProviderError("заглушка: архив не отдала")
        start = hour_key(t_from)
        hours = int((hour_key(t_to) - start).total_seconds() // 3600) + 1
        return self._series(start, hours, SeriesKind.ARCHIVE)

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз от часа прогона на запрошенное число часов."""
        self.calls.append("forecast")
        if self.fail:
            raise ProviderError("заглушка: прогноза нет")
        return self._series(hour_key(self.now), hours, SeriesKind.FORECAST)


def _clock(*moments: datetime) -> Callable[[], datetime]:
    """Часы прогона: моменты выдаются по порядку, последний повторяется (NFR-8)."""
    remaining = list(moments)
    state = {"last": moments[-1]}

    def now() -> datetime:
        if remaining:
            state["last"] = remaining.pop(0)
        return state["last"]

    return now


# --- Шрифт для PDF -------------------------------------------------------------


def _system_font() -> str:
    """Путь годного системного шрифта — тот же, что найдёт и сам рендер (ICE-74, Q17)."""
    try:
        return str(load_font().path)
    except FontError:  # в системе нет TrueType с кириллицей — проверять нечего
        pytest.skip("в системе нет TrueType-шрифта с кириллицей")


# --- Конфиг и подстановки -------------------------------------------------------


def _data() -> dict[str, Any]:
    """Пример конфига (1.6) как словарь: варианты собираются правкой полей."""
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _write_config(tmp_path: Path, data: dict[str, Any] | None = None) -> Path:
    """Положить конфиг в файл: команде нужен путь, а не словарь (FR-01)."""
    path = tmp_path / "config.yaml"
    text = yaml.safe_dump(_data() if data is None else data, allow_unicode=True, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    return path


def _extra_provider(data: dict[str, Any], provider_id: str) -> None:
    """Добавить источник-двойник в раздел ``providers``: тот же тип, другой ``id`` (FR-03)."""
    entry = dict(data["locations"][0]["provider"])
    entry["id"] = provider_id
    data.setdefault("providers", []).append(entry)


def _extra_location(data: dict[str, Any], provider: str, *, location_id: str = "second") -> None:
    """Добавить вторую локацию на другой источник: так проверяется сбой одной (FR-32)."""
    location = dict(data["locations"][0])
    location.update(id=location_id, name="Второе озеро", provider=provider)
    data["locations"].append(location)


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> dict[str, _StubProvider]:
    """Источники по ``id`` записи конфига: заглушки вместо сети и фиксированный момент.

    Реестр — обычный словарь: проверка кладёт туда «сломанный» источник заранее,
    чтобы команда получила его по ``id`` записи источника (FR-03).
    """
    registry: dict[str, _StubProvider] = {}

    def build(self: Config, item: ProviderConfig) -> _StubProvider:
        return registry.setdefault(item.id, _StubProvider(item.id))

    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    monkeypatch.setattr(Config, "build_provider", build)
    return registry


# --- ``run``: отчёт, файлы и вывод ---------------------------------------------


def test_run_prints_ranked_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Код 0, отчёт 1.10 в stdout: строка локации, модель, дисклеймер (FR-27, FR-38)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--days", "3"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "Озеро Сенеж" in out
    assert "модель: energy" in out
    assert "не на измерении" in out


def test_run_writes_file_with_date_in_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--out file:PATH``: ``{date}`` — штамп момента расчёта, каталог создаётся (FR-30)."""
    config = _write_config(tmp_path)
    target = tmp_path / "reports" / "ice-{date}.md"
    code = cli.main(
        ["run", "--config", str(config), "--days", "3", "--out", f"console,file:{target}"]
    )
    written = tmp_path / "reports" / f"ice-{RUN_STAMP}.md"
    assert code == cli.EXIT_OK
    text = written.read_text(encoding="utf-8")
    assert text.startswith("# Бюллетень ледовой обстановки Ice Wizard")
    assert str(written) in capsys.readouterr().err


@pytest.mark.skipif(not tz_database_available(), reason="нет базы зон IANA (tzdata)")
def test_run_file_stamp_follows_delivery_time_zone(
    tmp_path: Path, providers: dict[str, _StubProvider]
) -> None:
    """Штамп ``{date}`` — момент расчёта в поясе ``delivery.time_zone`` (FR-30).

    Пример конфига задаёт UTC, а файл владельца — МСК: имя отчёта должно
    различаться по минутам генерации и стоять в настроенном поясе, а не по
    последним суткам окна.
    """
    data = _data()
    data["delivery"]["time_zone"] = "Europe/Moscow"
    config = _write_config(tmp_path, data)
    target = tmp_path / "reports" / "ice-{date}.md"
    code = cli.main(["run", "--config", str(config), "--days", "3", "--out", f"file:{target}"])
    assert code == cli.EXIT_OK
    # Момент прогона 09:30 UTC — в Москве 12:30, значит в имени сутки те же, а часы другие.
    assert (tmp_path / "reports" / "ice-2025-01-10-1230.md").exists()
    assert not (tmp_path / "reports" / f"ice-{RUN_STAMP}.md").exists()


def test_file_stamp_is_minutes_of_generation() -> None:
    """``_file_stamp``: минуты генерации и дефис вместо двоеточия (FR-30).

    Пояс, которого нет в базе (``Nowhere/Nowhere``), — тот же случай, что Windows
    без ``tzdata``: остаётся UTC, а выдуманное смещение в имя файла не попадает (P7).
    """
    moment = datetime(2026, 11, 25, 22, 10, tzinfo=UTC)
    assert cli._file_stamp(moment, "UTC") == "2026-11-25-2210"
    assert cli._file_stamp(moment, "Nowhere/Nowhere") == "2026-11-25-2210"


def test_run_writes_csv_by_suffix(tmp_path: Path, providers: dict[str, _StubProvider]) -> None:
    """Формат файла выбирается суффиксом пути: ``.csv`` — машинный формат (FR-30)."""
    config = _write_config(tmp_path)
    target = tmp_path / "history.csv"
    code = cli.main(["run", "--config", str(config), "--days", "3", "--out", f"file:{target}"])
    first_line = target.read_text(encoding="utf-8").splitlines()[0]
    assert code == cli.EXIT_OK
    assert first_line.startswith("location_id")


def test_run_shows_archive_horizon_from_config(
    tmp_path: Path, providers: dict[str, _StubProvider]
) -> None:
    """``general.report_history_days`` доходит до отчёта и выгрузок: сутки левее окна (ICE-77).

    Ключ отвечает за показ, а не за запрос: окно прогона остаётся тем, что просили
    (``--days 3``), а суточная разбивка, столбцы ``csv`` и графики начинаются раньше —
    поэтому на картинках видно состояние за предыдущие сутки. Проверяется ``csv``:
    сутки в нём видны именем столбца, и выключенный горизонт их не добавляет.
    """
    data = _data()
    data["general"]["report_history_days"] = 2
    config = _write_config(tmp_path, data)
    with_horizon = tmp_path / "with-horizon.csv"
    code = cli.main(
        ["run", "--config", str(config), "--days", "3", "--out", f"file:{with_horizon}"]
    )
    header = with_horizon.read_text(encoding="utf-8").splitlines()[0]
    assert code == cli.EXIT_OK
    # Окно начинается 10.01, горизонт в двое суток — столбцы обязаны появиться.
    assert "h_ice_2025-01-08" in header
    assert "dh_2025-01-08" in header

    data["general"]["report_history_days"] = 0
    config = _write_config(tmp_path, data)
    without = tmp_path / "without-horizon.csv"
    cli.main(["run", "--config", str(config), "--days", "3", "--out", f"file:{without}"])
    plain = without.read_text(encoding="utf-8").splitlines()[0]
    assert "h_ice_2025-01-08" not in plain
    assert "h_ice_2025-01-10" in plain  # сутки окна на месте


def test_run_writes_pdf_with_embedded_font(
    tmp_path: Path, providers: dict[str, _StubProvider]
) -> None:
    """``pdf`` пишется байтами, шрифт берётся по ``delivery.file.font`` (ICE-74, FR-30).

    В файл вкладывается подмножество системного TrueType, поэтому запись — байты, а не
    текст: путь ``.pdf`` не должен проходить через ``write_text`` (иначе половина файла
    испортится). Картинок-спутников у ``pdf`` нет — графики ICE-73 в нём векторные.
    """
    data = _data()
    font = _system_font()
    data["delivery"]["file"]["font"] = font
    config = _write_config(tmp_path, data)
    target = tmp_path / "reports" / "ice-{date}.pdf"
    code = cli.main(["run", "--config", str(config), "--days", "3", "--out", f"file:{target}"])
    written = tmp_path / "reports" / f"ice-{RUN_STAMP}.pdf"
    body = written.read_bytes()
    assert code == cli.EXIT_OK
    assert body.startswith(PDF_HEADER)
    assert page_count(body) >= 1
    assert f"/BaseFont /{load_font(font).base_font()}".encode("ascii") in body
    assert not (tmp_path / "reports" / "img").exists()


def test_run_quiet_keeps_stdout_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--quiet``: в stdout ничего, отчёт всё равно собран — код 0 (FR-33)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--days", "3", "--quiet"])
    assert code == cli.EXIT_OK
    assert capsys.readouterr().out == ""


def test_run_partial_failure_gives_code_four(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Сбой локации не срывает прогон: отчёт есть, код 4, сбой виден (FR-32, FR-35)."""
    providers["moscow_vdnh_broken"] = _StubProvider("moscow_vdnh_broken", fail=True)
    data = _data()
    _extra_provider(data, "moscow_vdnh_broken")
    _extra_location(data, "moscow_vdnh_broken")
    config = _write_config(tmp_path, data)
    code = cli.main(["run", "--config", str(config), "--days", "3"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_PARTIAL
    assert "Озеро Сенеж" in captured.out
    assert "сбои:" in captured.err
    assert "Второе озеро" in captured.err


def test_run_without_data_gives_code_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Данных нет ни по одной локации — код 3 и причина в логе, отчёта нет (FR-35)."""
    providers["senezh"] = _StubProvider(fail=True)
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--days", "3"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_NO_DATA
    assert "данных нет" in captured.err
    assert captured.out == ""


# --- ``run``: ключи выбора, окна и переопределений ------------------------------


def test_run_unknown_location_is_settings_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Локации нет в конфиге: код 2 и подсказка со списком доступных (FR-02, FR-35)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--location", "nope"])
    err = capsys.readouterr().err
    assert code == cli.EXIT_CONFIG_ERROR
    assert "nope" in err
    assert "senezh" in err


def test_run_all_and_location_together_is_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--all`` и ``--location`` вместе противоречат друг другу: код 2 (1.9)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--all", "--location", "senezh"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "вместе" in capsys.readouterr().err


def test_run_bad_window_is_settings_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Невозможное окно: ``--days 0`` и старт в будущем — код 2 (FR-15, FR-35)."""
    config = _write_config(tmp_path)
    assert cli.main(["run", "--config", str(config), "--days", "0"]) == cli.EXIT_CONFIG_ERROR
    assert "длина окна" in capsys.readouterr().err
    code = cli.main(["run", "--config", str(config), "--start-date", "2026-01-01"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "в будущем" in capsys.readouterr().err


def test_run_model_override_reaches_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--model stefan`` считает пресетом, и это видно в шапке отчёта (1.9, FR-32)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--days", "3", "--model", "stefan"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "модель: stefan" in out


def test_run_unknown_model_is_usage_error(
    tmp_path: Path, providers: dict[str, _StubProvider]
) -> None:
    """Неизвестная модель отсекается разбором ключей — код 2 (1.9)."""
    config = _write_config(tmp_path)
    with pytest.raises(SystemExit) as error:
        cli.main(["run", "--config", str(config), "--model", "nope"])
    assert error.value.code == cli.EXIT_CONFIG_ERROR


def test_run_target_day_flag_is_gone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--target-day`` убран: цель — полдень ближайших суток, и выбора нет (FR-24)."""
    config = _write_config(tmp_path)
    with pytest.raises(SystemExit) as error:
        cli.main(["run", "--config", str(config), "--days", "3", "--target-day", "+1d"])
    assert error.value.code == cli.EXIT_CONFIG_ERROR
    assert "--target-day" in capsys.readouterr().err


def test_run_offline_and_refresh_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--offline`` без кэша — отказ (код 2), ``--refresh`` — только примечание (1.9)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--days", "3", "--offline"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "ICE-30" in capsys.readouterr().err
    code = cli.main(["run", "--config", str(config), "--days", "3", "--refresh"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    assert "--refresh" in captured.err


def test_run_writes_chart_images_next_to_markdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``md``-отчёт приходит с графиками в ``img/<имя отчёта>/`` (ICE-73, ICE-79).

    Картинки лежат рядом с отчётом подкаталогом, а ссылки в отчёте относительные:
    отчёт с графиками пересылают одним каталогом, и у чужого читателя они
    открываются (FR-30). Картинок две: график водоёма и таблица мест по суткам — у
    таблицы имя по её группе глубины (ICE-119): у озера Сенеж из примера конфига
    глубина 6.5 м, то есть средняя группа, и файл зовётся ``ranking-medium.png``.
    ``location_id`` у таблицы нет, поэтому её адрес собран из ключа группы (ICE-79).
    """
    config = _write_config(tmp_path)
    target = tmp_path / "reports" / "ice-{date}.md"
    code = cli.main(["run", "--config", str(config), "--days", "3", "--out", f"file:{target}"])
    written = tmp_path / "reports" / f"ice-{RUN_STAMP}.md"
    folder = written.parent / "img" / written.stem
    assert code == cli.EXIT_OK
    assert written.exists()
    assert sorted(path.name for path in folder.glob("*.png")) == [
        "ranking-medium.png",
        "senezh.png",
    ]
    image = folder / "senezh.png"
    assert image.read_bytes().startswith(PNG_SIGNATURE)
    text = written.read_text(encoding="utf-8")
    assert f"![График: Озеро Сенеж](img/{written.stem}/senezh.png)" in text
    # Рейтинг в `md` — картинки мест по группам: отдельной таблицы рядом с ними нет (ICE-80).
    assert "## Рейтинг" in text and "Лёд сегодня, см" not in text
    assert "### Средней глубины (более 5 до 15 м)" in text
    assert (
        "![Рейтинг: места водоёмов по суткам — средней глубины (более 5 до 15 м)]"
        f"(img/{written.stem}/ranking-medium.png)"
    ) in text
    assert f"картинки: {folder} (2)" in capsys.readouterr().err


def test_run_writes_no_images_for_machine_formats(
    tmp_path: Path, providers: dict[str, _StubProvider]
) -> None:
    """``csv``/``json`` и консоль картинок не получают (ICE-73: график — только у ``md``)."""
    config = _write_config(tmp_path)
    target = tmp_path / "reports" / "ice.csv"
    code = cli.main(
        ["run", "--config", str(config), "--days", "3", "--out", f"console,file:{target}"]
    )
    assert code == cli.EXIT_OK
    assert target.exists()
    assert not (tmp_path / "reports" / "img").exists()


def test_run_dry_run_does_not_write_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--dry-run``: отчёт посчитан, файлов и картинок нет, в логе — куда бы он лёг (FR-29)."""
    config = _write_config(tmp_path)
    target = tmp_path / "reports" / "ice-{date}.md"
    code = cli.main(
        ["run", "--config", str(config), "--days", "3", "--out", f"file:{target}", "--dry-run"]
    )
    assert code == cli.EXIT_OK
    assert not target.exists()
    # Штамп подставлен, но файла с ним тоже нет: холостой прогон ничего не пишет.
    assert not (tmp_path / "reports" / f"ice-{RUN_STAMP}.md").exists()
    assert not (tmp_path / "reports" / "img").exists()
    assert "не записан" in capsys.readouterr().err


def test_run_unknown_output_is_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Неизвестный способ вывода — ошибка ключей, а не молчаливый пустой прогон (FR-29)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--out", "telegram"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "telegram" in capsys.readouterr().err


# --- ``run``: блокировка, предел времени и отладка ------------------------------


def test_lock_is_refused_while_file_is_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """Занятая блокировка не даёт наложить запуск: код 1 и путь к файлу (FR-34)."""
    config = _write_config(tmp_path)
    lock = Path(f"{config}.lock")
    lock.write_text("icewizard 0.1.0; pid 1\n", encoding="utf-8")
    code = cli.main(["run", "--config", str(config), "--days", "3", "--lock"])
    err = capsys.readouterr().err
    assert code == cli.EXIT_ERROR
    assert "уже идёт" in err
    assert str(lock) in err


def test_lock_is_held_during_run_and_released_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, providers: dict[str, _StubProvider]
) -> None:
    """Запуск с ``--lock`` держит файл во время прогона и снимает его после (FR-34)."""
    config = _write_config(tmp_path)
    lock = Path(f"{config}.lock")
    held: list[bool] = []
    real = run_pipeline

    def spy(*arguments: Any, **keywords: Any) -> RunOutcome:
        held.append(lock.exists())
        return real(*arguments, **keywords)

    monkeypatch.setattr(cli, "run_pipeline", spy)
    code = cli.main(["run", "--config", str(config), "--days", "3", "--lock"])
    assert code == cli.EXIT_OK
    assert held == [True]
    assert not lock.exists()


def test_max_runtime_stops_remaining_locations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    providers: dict[str, _StubProvider],
) -> None:
    """``--max-runtime`` обрывает прогон: успевшая локация в отчёте, прочие — сбой (FR-34)."""
    data = _data()
    _extra_provider(data, "moscow_vdnh_second")
    _extra_location(data, "moscow_vdnh_second")
    config = _write_config(tmp_path, data)
    monkeypatch.setattr(cli, "utc_now", _clock(NOW, NOW, NOW + timedelta(seconds=5)))
    code = cli.main(["run", "--config", str(config), "--days", "3", "--max-runtime", "1"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_PARTIAL
    assert "Озеро Сенеж" in captured.out
    assert "max-runtime" in captured.err


def test_max_runtime_must_be_positive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``--max-runtime <= 0`` — ошибка ключа, а не мгновенный обрыв прогона (FR-34)."""
    config = _write_config(tmp_path)
    code = cli.main(["run", "--config", str(config), "--max-runtime", "0"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "max-runtime" in capsys.readouterr().err


def test_internal_error_and_debug_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    providers: dict[str, _StubProvider],
) -> None:
    """Внутренний сбой — код 1; ``--debug`` добавляет traceback (FR-33, FR-35)."""
    config = _write_config(tmp_path)

    def boom(*arguments: Any, **keywords: Any) -> RunOutcome:
        raise RuntimeError("внутренний сбой")

    monkeypatch.setattr(cli, "run_pipeline", boom)
    code = cli.main(["run", "--config", str(config), "--days", "3"])
    assert code == cli.EXIT_ERROR
    assert "внутренняя ошибка" in capsys.readouterr().err
    code = cli.main(["run", "--config", str(config), "--days", "3", "--debug"])
    stderr = capsys.readouterr().err
    assert code == cli.EXIT_ERROR
    assert "Traceback" in stderr


# --- ``history``, ``fetch`` и ждущие команды -----------------------------------


def test_history_reports_suitable_days(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``history``: без прогноза (FR-16) и с числом пригодных суток по локации (A-9)."""
    config = _write_config(tmp_path)
    code = cli.main(
        ["history", "--config", str(config), "--from", "2024-12-01", "--to", "2024-12-10"]
    )
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "суток (лёд ≥ 7.0 см)" in out
    assert "forecast" not in providers["senezh"].calls


def test_history_future_end_is_settings_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``history`` — только прошедшее: ``--to`` в будущем — код 2 (FR-16, FR-35)."""
    config = _write_config(tmp_path)
    code = cli.main(["history", "--config", str(config), "--to", "2026-01-01"])
    assert code == cli.EXIT_CONFIG_ERROR
    assert "прошедшего периода" in capsys.readouterr().err


def test_fetch_prints_what_came(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``fetch``: объём и покрытие архива и прогноза, о кэше сказано прямо (FR-06)."""
    config = _write_config(tmp_path)
    code = cli.main(["fetch", "--config", str(config), "--days", "3"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "senezh — Озеро Сенеж" in out
    assert "покрытие" in out
    assert "ICE-30" in out


def test_fetch_without_data_gives_code_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], providers: dict[str, _StubProvider]
) -> None:
    """``fetch`` при молчащем источнике — код 3 и причина в логе (FR-35)."""
    providers["senezh"] = _StubProvider(fail=True)
    config = _write_config(tmp_path)
    code = cli.main(["fetch", "--config", str(config), "--days", "3"])
    assert code == cli.EXIT_NO_DATA
    assert "заглушка" in capsys.readouterr().err


class _NarrowConsole:
    """Поток узкой консоли Windows: ``reconfigure`` запоминается, печать не уходит никуда."""

    def __init__(self) -> None:
        self.reconfigures: list[dict[str, Any]] = []

    def reconfigure(self, **kwargs: Any) -> None:
        self.reconfigures.append(kwargs)

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        """``print`` может сбросить буфер: у потока-заглушки сбрасывать нечего."""


def test_main_adapts_streams_to_narrow_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Русская консоль Windows (cp866/cp1251) не печатает «→» и «≥»: потоки переходят
    в замену символов и печать не падает (FR-33)."""
    out = _NarrowConsole()
    err = _NarrowConsole()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    with pytest.raises(SystemExit) as error:
        cli.main(["--version"])
    assert error.value.code == cli.EXIT_OK
    assert out.reconfigures == [{"errors": "replace"}]
    assert err.reconfigures == [{"errors": "replace"}]
