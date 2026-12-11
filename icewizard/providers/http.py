"""HTTP-обвязка источников погоды: одна сессия, таймаут, повторы, ошибки (FR-35, P2).

Провайдеры не создают сетевые соединения «каждый по-своему»: доступ в сеть собран
в :class:`Fetcher`. Он задаёт единый ``User-Agent`` (источники просят осмысленное
имя клиента: rp5.ru блокирует недружелюбные обращения, R-7; значение — ASCII,
потому что заголовки HTTP передаются в latin-1), берёт таймаут и число
повторов из ``data`` конфигурации (``request_timeout_s``, ``retries``, FR-04) и
превращает сбои в :class:`~icewizard.providers.base.ProviderError` с понятным
сообщением (FR-35, код возврата 3).

Тесты подменяют ``session`` объектом с одним методом ``request`` — реальная сеть в
тестах не нужна.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol

import requests

from .. import __version__
from .base import ProviderError

#: Умолчания совпадают с примером конфигурации (``data.request_timeout_s``, ``data.retries``).
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_RETRIES = 3

#: Пауза между попытками, с: линейная, чтобы не «долбить» источник (R-7).
DEFAULT_PAUSE_S = 1.0

#: Как клиент представляется источнику. Число в имени — версия продукта
#: (:data:`icewizard.__version__`): источникам достаточно видеть, какая сборка к ним ходит,
#: а обещаний совместимости в номере нет. Контакт для met.no задаётся в ``options``.
#: Значение — только ASCII: заголовки HTTP передаются в latin-1, и кириллица обрывает
#: запрос ещё до отправки (``UnicodeEncodeError`` из ``http.client`` — проверено живым
#: обращением к rp5.ru 2026-11-11). Не-ASCII значение отвергает :class:`Fetcher`.
DEFAULT_USER_AGENT = f"ice-wizard/{__version__} (ice forecast; contact in config)"


class HttpSession(Protocol):
    """Минимум, нужный от HTTP-клиента: один метод ``request`` (в тестах — подмена).

    Протокол узкий намеренно: он описывает ровно тот вызов, который делает
    :class:`Fetcher`, поэтому подмена в тестах остаётся простой, а ``requests.Session``
    подходит сюда без заглушек.
    """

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
        """Выполнить запрос и вернуть ответ."""
        ...


def _problem(response: requests.Response, url: str) -> ProviderError:
    """Собрать понятную ошибку из ответа источника: статус и начало тела."""
    body = " ".join(response.text.split())[:200]
    return ProviderError(
        f"{url}: источник ответил HTTP {response.status_code} {response.reason}; "
        f"начало ответа: {body!r}"
    )


class Fetcher:
    """HTTP-клиент источника: единый ``User-Agent``, таймаут, повторы (FR-35).

    Повторы делаются для сетевых сбоев и для 5xx/429 (временные отказы сервера);
    ответ 4xx — ошибка запроса, повторять его бессмысленно, поэтому она поднимается
    сразу. Текст отдаётся в UTF-8, если источник не указал кодировку явно.
    """

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str = DEFAULT_USER_AGENT,
        pause_s: float = DEFAULT_PAUSE_S,
        session: HttpSession | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f"таймаут должен быть положительным, получено {timeout_s!r}")
        if not user_agent.isascii():
            raise ValueError(
                "User-Agent должен быть в ASCII: заголовки HTTP передаются в latin-1, поэтому "
                f"кириллица обрывает запрос (получено {user_agent!r})"
            )
        self.timeout_s = float(timeout_s)
        self.retries = max(1, int(retries))
        self.user_agent = user_agent
        self.pause_s = max(0.0, float(pause_s))
        if session is None:
            self._session: HttpSession = requests.Session()
        else:
            self._session = session
        self._sleep: Callable[[float], None] = sleep if sleep is not None else time.sleep

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> requests.Response:
        """Выполнить запрос с повторами; сбой сети и отказы сервера — :class:`ProviderError`."""
        response = self._attempt(
            method, url, params=params, data=data, headers=headers, missing=frozenset()
        )
        assert response is not None  # при пустом наборе «отсутствий» ветки None нет
        return response

    def optional_text(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
        missing: Iterable[int] = (404,),
    ) -> str | None:
        """Выполнить запрос и вернуть тело строкой; «ресурса нет» — ``None`` (FR-35).

        Нужно источникам, у которых отсутствие ресурса — не сбой, а состояние: у NOAA ISD
        файл станции за год выкладывается с задержкой (за текущий год его может не быть
        вовсе), поэтому 404 — «данных за этот год нет», а не ошибка обращения. Прочие коды
        ведут себя как у :meth:`request`: 4xx поднимается сразу, 5xx и 429 повторяются.
        """
        response = self._attempt(
            method, url, params=params, headers=headers, missing=frozenset(missing)
        )
        if response is None:
            return None
        if encoding is not None:
            response.encoding = encoding
        return response.text

    def _attempt(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str] | None,
        missing: frozenset[int],
        data: Mapping[str, str] | None = None,
    ) -> requests.Response | None:
        """Попытки запроса: ответ, ``None`` для кодов из ``missing``, иначе ошибка (FR-35)."""
        request_headers: dict[str, str] = {"User-Agent": self.user_agent}
        if headers:
            request_headers.update(headers)
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    headers=request_headers,
                    timeout=self.timeout_s,
                )
            except requests.RequestException as exc:
                last = exc
            else:
                if response.status_code < 400:
                    return response
                if response.status_code in missing:
                    return None
                problem = _problem(response, url)
                if response.status_code != 429 and response.status_code < 500:
                    raise problem
                last = problem
            if attempt < self.retries:
                self._sleep(self.pause_s * attempt)
        raise ProviderError(
            f"{method} {url}: нет ответа за {self.retries} попыток "
            f"(таймаут {self.timeout_s:g} с): {last}"
        )

    def text(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        """Выполнить запрос и вернуть тело ответа строкой (``encoding`` — если источник молчит)."""
        response = self.request(method, url, params=params, data=data, headers=headers)
        if encoding is not None:
            response.encoding = encoding
        return response.text
