"""Проверки HTTP-обвязки провайдеров: повторы, таймаут, единый User-Agent (FR-35, P2).

Сеть не используется: подменяется объект сессии, который ведёт себя как
``requests.Session`` — отдаёт подготовленные ответы или поднимает ошибку сети.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import pytest
import requests
from icewizard.providers import ProviderError
from icewizard.providers.http import (
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_S,
    DEFAULT_USER_AGENT,
    Fetcher,
)

URL = "https://example.invalid/data"


def _response(status: int = 200, body: str = "ok", *, encoding: str = "utf-8") -> requests.Response:
    """Синтетический ответ ``requests``: статус, тело и кодировка."""
    response = requests.Response()
    response.status_code = status
    response.url = URL
    response.reason = "OK" if status < 400 else "Ошибка источника"
    response.encoding = encoding
    response._content = body.encode(encoding)
    response._content_consumed = True
    return response


@dataclass
class _ScriptedSession:
    """Сессия-скрипт: на каждый вызов — ответ или ошибка сети, вызовы записываются."""

    script: Sequence[requests.Response | Exception]
    calls: list[dict[str, object]] = field(default_factory=list)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> requests.Response:
        """Отдать следующий элемент сценария (последний повторяется)."""
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": params,
                "data": data,
                "headers": headers,
                "timeout": timeout,
            }
        )
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, Exception):
            raise step
        return step


def _fetcher(
    session: _ScriptedSession, *, retries: int = DEFAULT_RETRIES
) -> tuple[Fetcher, list[float]]:
    """Клиент с подменённой сессией: второй элемент — записанные паузы между попытками."""
    pauses: list[float] = []
    fetcher = Fetcher(session=session, retries=retries, pause_s=0.5, sleep=pauses.append)
    return fetcher, pauses


def _headers(call: dict[str, object]) -> Mapping[str, str]:
    """Заголовки записанного вызова."""
    written = call["headers"]
    if not isinstance(written, Mapping):
        raise AssertionError(f"ожидались заголовки запроса, получено {written!r}")
    return written


def test_text_returns_body_with_uniform_headers() -> None:
    """Успешный ответ отдаётся текстом; ``User-Agent`` и таймаут задаёт клиент (FR-35)."""
    session = _ScriptedSession([_response(body="данные")])
    fetcher, _ = _fetcher(session)
    assert fetcher.text("GET", URL) == "данные"
    call = session.calls[0]
    assert _headers(call)["User-Agent"] == DEFAULT_USER_AGENT
    assert call["timeout"] == DEFAULT_TIMEOUT_S
    assert call["method"] == "GET"


def test_network_failure_is_retried_with_pauses() -> None:
    """Сбой сети повторяется: ошибка, ошибка, успех — паузы растут линейно."""
    session = _ScriptedSession(
        [
            requests.ConnectionError("нет сети"),
            requests.ReadTimeout("таймаут"),
            _response(body="после повторов"),
        ]
    )
    fetcher, pauses = _fetcher(session)
    assert fetcher.text("GET", URL) == "после повторов"
    assert len(session.calls) == 3
    assert pauses == [0.5, 1.0]


def test_exhausted_retries_are_reported() -> None:
    """Когда попытки кончились — ``ProviderError`` с числом попыток и таймаутом (FR-35)."""
    session = _ScriptedSession([requests.ConnectionError("нет сети")])
    fetcher, _ = _fetcher(session, retries=2)
    with pytest.raises(ProviderError, match="нет ответа за 2 попыток"):
        fetcher.text("GET", URL)
    assert len(session.calls) == 2


def test_client_error_is_not_retried() -> None:
    """4xx — ошибка запроса: повторять бессмысленно, тело ответа попадает в сообщение."""
    session = _ScriptedSession([_response(404, "станция не найдена")])
    fetcher, pauses = _fetcher(session)
    with pytest.raises(ProviderError, match="HTTP 404"):
        fetcher.text("GET", URL)
    assert len(session.calls) == 1
    assert pauses == []


@pytest.mark.parametrize("status", [429, 500, 503])
def test_server_error_is_retried(status: int) -> None:
    """5xx и 429 — временный отказ сервера: повторяем, а затем сообщаем об ошибке."""
    session = _ScriptedSession([_response(status, "источник перегружен")])
    fetcher, _ = _fetcher(session, retries=2)
    with pytest.raises(ProviderError, match=f"HTTP {status}"):
        fetcher.text("GET", URL)
    assert len(session.calls) == 2


def test_encoding_can_be_forced() -> None:
    """Если источник молчит о кодировке, её задаёт вызывающий (иначе текст бьётся)."""
    forced = _response(body="температура", encoding="cp1251")
    plain = _response(body="температура", encoding="cp1251")
    for response in (forced, plain):
        response.encoding = "ISO-8859-1"  # так requests ведёт себя без charset в заголовке
    session = _ScriptedSession([forced, plain])
    fetcher, _ = _fetcher(session)
    assert fetcher.text("GET", URL, encoding="cp1251") == "температура"
    assert fetcher.text("GET", URL) != "температура"


def test_post_sends_form_fields() -> None:
    """Поля формы и свои заголовки доезжают до источника (так берётся архив rp5)."""
    session = _ScriptedSession([_response(body="<html></html>")])
    fetcher, _ = _fetcher(session)
    answer = fetcher.text("POST", URL, data={"pe": "30"}, headers={"Referer": URL})
    assert answer == "<html></html>"
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["data"] == {"pe": "30"}
    headers = _headers(call)
    assert headers["Referer"] == URL
    assert headers["User-Agent"] == DEFAULT_USER_AGENT


def test_timeout_must_be_positive() -> None:
    """Нулевой таймаут — ошибка настройки, а не «зависший» источник."""
    with pytest.raises(ValueError, match="таймаут"):
        Fetcher(timeout_s=0)


def test_retries_are_at_least_one() -> None:
    """Одна попытка выполняется всегда: ``retries=0`` не отключает запрос."""
    session = _ScriptedSession([_response(body="ок")])
    fetcher = Fetcher(session=session, retries=0)
    assert fetcher.text("GET", URL) == "ок"
    assert fetcher.retries == 1


def test_default_user_agent_is_ascii() -> None:
    """``User-Agent`` по умолчанию — ASCII: заголовки HTTP кириллицу не несут (FR-35)."""
    assert DEFAULT_USER_AGENT.isascii()
    assert DEFAULT_USER_AGENT.startswith("ice-wizard/")


def test_non_ascii_user_agent_is_rejected() -> None:
    """Кириллица в ``User-Agent`` — ошибка настройки, а не обрыв запроса внутри ``http.client``."""
    with pytest.raises(ValueError, match="User-Agent"):
        Fetcher(user_agent="ice-wizard/0.1 (прогноз льда)")


def test_optional_text_returns_none_for_missing_resource() -> None:
    """Ресурса нет (404) — ``None`` и без повторов: у NOAA ISD так выглядит «год ещё не выложен»."""
    session = _ScriptedSession([_response(404, "нет файла")])
    fetcher, pauses = _fetcher(session)
    assert fetcher.optional_text("GET", URL) is None
    assert len(session.calls) == 1
    assert pauses == []


def test_optional_text_returns_body_when_present() -> None:
    """Есть ресурс — отдаётся тело, запрос идёт с общим ``User-Agent`` (FR-35)."""
    session = _ScriptedSession([_response(body="сроки")])
    fetcher, _ = _fetcher(session)
    assert fetcher.optional_text("GET", URL) == "сроки"
    assert _headers(session.calls[0])["User-Agent"] == DEFAULT_USER_AGENT


def test_optional_text_reports_server_error() -> None:
    """Отказ сервера остаётся ошибкой: повторяется и поднимается как ошибка источника (FR-35)."""
    session = _ScriptedSession([_response(500, "источник перегружен")])
    fetcher, _ = _fetcher(session, retries=2)
    with pytest.raises(ProviderError, match="HTTP 500"):
        fetcher.optional_text("GET", URL)
    assert len(session.calls) == 2


def test_optional_text_reports_other_client_errors() -> None:
    """403 — не «файла нет»: повторять бессмысленно, но и молчать об отказе нельзя (FR-35)."""
    session = _ScriptedSession([_response(403, "нет доступа")])
    fetcher, _ = _fetcher(session)
    with pytest.raises(ProviderError, match="HTTP 403"):
        fetcher.optional_text("GET", URL)
    assert len(session.calls) == 1


def test_optional_text_missing_statuses_are_configurable() -> None:
    """Какие коды считать «ресурса нет» — решает вызывающий источник, а не клиент (FR-35)."""
    session = _ScriptedSession([_response(410, "удалено")])
    fetcher, _ = _fetcher(session)
    assert fetcher.optional_text("GET", URL, missing=(404, 410)) is None
