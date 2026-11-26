"""Previsão do tempo lida do Climatempo com BeautifulSoup.

Fluxo:
    1. nome da cidade -> id    (POST /json/busca-por-nome, o mesmo que o
                                autocomplete do site usa)
    2. id -> página HTML        (hoje, amanhã ou "agora")
    3. HTML -> números          (BeautifulSoup, seletores abaixo)

Os seletores foram tirados do HTML real em 11/2026. Se o Climatempo mudar o
layout, a leitura falha com WeatherError("...mudou...") em vez de inventar
número; o conserto é atualizar as constantes SEL_* abaixo.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz

from .config import CACHE_DIR
from .text import normalize

log = logging.getLogger(__name__)

BASE = "https://www.climatempo.com.br"
SEARCH_URL = f"{BASE}/json/busca-por-nome"

# Lista oficial de municípios, para corrigir nome de cidade mal transcrito.
IBGE_URL = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"
MUNICIPALITIES_CACHE = CACHE_DIR / "municipios_ibge.json"
CITY_MIN_SCORE = 85
CITY_SAME_STATE_BONUS = 5
PAGES = {
    "today": f"{BASE}/previsao-do-tempo/cidade/{{id}}/{{slug}}",
    "tomorrow": f"{BASE}/previsao-do-tempo/amanha/cidade/{{id}}/{{slug}}",
    "now": f"{BASE}/previsao-do-tempo/agora/cidade/{{id}}/{{slug}}",
}

# Páginas de hoje e amanhã têm a mesma estrutura.
SEL_MIN = "#min-temp-1"
SEL_MAX = "#max-temp-1"
SEL_DESC = ".today-forecast-card__desc"
SEL_RAIN = ".daily-variables-grid__item.-rain .daily-variables-grid__value"
SEL_HUMIDITY = ".daily-variables-grid__item.-humidity .daily-variables-grid__value"
# Página "agora": os campos vêm marcados com data-weather-current-field.
SEL_NOW = '[data-weather-current-field="{field}"]'
SEL_NOW_CONDITION = '[data-weather-current-text-field="condition"]'

# Navegador comum: sem isto alguns servidores devolvem página reduzida.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9",
}

_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")

# Ajustado por configure() com o que está no settings.yaml.
_config: dict[str, object] = {"default_city": "", "timeout_s": 8.0, "home_uf": None}


class WeatherError(Exception):
    """Mensagem pronta para ser falada."""


@dataclass(frozen=True)
class City:
    id: int
    name: str
    uf: str

    @property
    def slug(self) -> str:
        # O site ignora o slug (só o id importa), mas mantém a URL bonita no log.
        return f"{normalize(self.name).replace(' ', '')}-{self.uf.lower()}"

    @property
    def spoken(self) -> str:
        return self.name


@dataclass
class DayForecast:
    city: City
    minimum: int
    maximum: int
    description: str
    rain_mm: float
    rain_chance: int  # 0 quando o site não mostra chance (dia seco)
    humidity_min: int | None
    humidity_max: int | None


@dataclass
class NowWeather:
    city: City
    temperature: int
    feels_like: int | None
    condition: str


def configure(default_city: str, timeout_s: float = 8.0) -> None:
    _config["default_city"] = default_city.strip()
    _config["timeout_s"] = float(timeout_s)
    _config["home_uf"] = None  # calculado só quando precisar (ver _home_uf)


def _home_uf(cities: list[tuple[str, str]]) -> str:
    """Estado da cidade padrão: desempata a correção de nomes ("votorentin")."""
    if _config.get("home_uf") is None:
        key = _compact(str(_config["default_city"]))
        _config["home_uf"] = next((uf for name, uf in cities if _compact(name) == key), "")
    return str(_config["home_uf"])


def default_city() -> str:
    return str(_config["default_city"])


# ------------------------------------------------------------------ rede


def _get_soup(url: str) -> BeautifulSoup:
    try:
        response = requests.get(url, headers=HEADERS, timeout=_config["timeout_s"])
        response.raise_for_status()
    except requests.RequestException as exc:
        log.warning("Climatempo: falha ao baixar %s: %s", url, exc)
        raise WeatherError("Não consegui acessar o Climatempo agora.") from exc
    # .content (bytes) e não .text: o BeautifulSoup lê o charset do próprio HTML
    # e os acentos saem certos mesmo se o cabeçalho HTTP vier errado.
    return BeautifulSoup(response.content, "html.parser")


def _search_climatempo(query: str) -> list[dict]:
    try:
        response = requests.post(
            SEARCH_URL, data={"name": query}, headers=HEADERS, timeout=_config["timeout_s"]
        )
        response.raise_for_status()
        groups = response.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("Climatempo: busca de cidade falhou para %r: %s", query, exc)
        raise WeatherError("Não consegui acessar o Climatempo agora.") from exc
    for group in groups if isinstance(groups, list) else []:
        if group.get("type") == "city":
            return (group.get("response") or {}).get("data") or []
    return []


def _compact(text: str) -> str:
    return normalize(text).replace(" ", "")


@functools.lru_cache(maxsize=1)
def _municipalities() -> list[tuple[str, str]]:
    """(nome, UF) dos 5.570 municípios do IBGE. Baixa uma vez e guarda em disco."""
    if MUNICIPALITIES_CACHE.exists():
        try:
            return [tuple(item) for item in json.loads(MUNICIPALITIES_CACHE.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            log.warning("Lista de municípios corrompida; baixando de novo.")
    try:
        response = requests.get(IBGE_URL, params={"view": "nivelado"}, timeout=20)
        response.raise_for_status()
        items = sorted({(d["municipio-nome"], d["UF-sigla"]) for d in response.json()})
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.warning("IBGE: não consegui baixar a lista de municípios: %s", exc)
        return []  # sem a lista, só não tem correção aproximada
    try:
        MUNICIPALITIES_CACHE.parent.mkdir(parents=True, exist_ok=True)
        MUNICIPALITIES_CACHE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("Não consegui guardar a lista de municípios: %s", exc)
    log.info("Lista de municípios do IBGE baixada (%d cidades).", len(items))
    return items


def correct_city_name(spoken: str) -> tuple[str, str] | None:
    """'sora o caba' -> ('Sorocaba', 'SP'). None se nenhum município for parecido o bastante.

    O Whisper escreve nomes de cidade como ouve ("votorentin", "sora o caba")
    e a busca do Climatempo só acha pelo começo exato do nome. Cidades no
    mesmo estado da cidade padrão ganham um bônus, para "votorentin" preferir
    Votorantim-SP a Correntina-BA para quem mora em SP.
    """
    cities = _municipalities()
    if not cities:
        return None
    home_uf = _home_uf(cities)
    key = _compact(spoken)
    best: tuple[float, str, str] | None = None
    for name, uf in cities:
        score = fuzz.ratio(key, _compact(name)) + (CITY_SAME_STATE_BONUS if uf == home_uf else 0)
        if best is None or score > best[0]:
            best = (score, name, uf)
    if best is None or best[0] < CITY_MIN_SCORE:
        log.info("Cidade %r: nenhum município parecido (melhor: %s).", spoken, best)
        return None
    log.info("Cidade %r corrigida para %s-%s (nota %.0f).", spoken, best[1], best[2], best[0])
    return best[1], best[2]


@functools.lru_cache(maxsize=64)
def find_city(name: str) -> City:
    """Resolve o nome falado ("sao paulo", "sora o caba") para a cidade do site."""
    query = name.strip()
    if len(query) < 3:
        raise WeatherError("Nome de cidade curto demais.")
    wanted = _compact(query)

    # 1. Busca direta. Só aceita se o nome devolvido for parecido com o falado:
    #    "caba" devolvia Cabaceiras-PB, que não tem nada a ver.
    found = _search_climatempo(query)
    exact = next((c for c in found if _compact(str(c.get("city", ""))) == wanted), None)
    candidate = exact or (found[0] if found else None)
    if candidate and fuzz.ratio(wanted, _compact(str(candidate.get("city", "")))) >= CITY_MIN_SCORE:
        return _to_city(candidate, query)

    # 2. Nome escrito errado pelo Whisper: corrige pela lista do IBGE e busca de novo.
    corrected = correct_city_name(query)
    if corrected:
        real_name, uf = corrected
        found = _search_climatempo(real_name)
        match = next(
            (c for c in found
             if _compact(str(c.get("city", ""))) == _compact(real_name) and c.get("uf") == uf),
            None,
        )
        if match:
            return _to_city(match, query)
    raise WeatherError(f"Não achei a cidade {name}.")


def _to_city(data: dict, spoken: str) -> City:
    city = City(id=int(data["idcity"]), name=str(data["city"]), uf=str(data.get("uf", "")))
    log.info("Cidade %r -> %s (%s), id %d", spoken, city.name, city.uf, city.id)
    return city


# --------------------------------------------------------------- leitura


def _text(soup: BeautifulSoup, selector: str) -> str:
    element = soup.select_one(selector)
    if element is None:
        raise WeatherError("O site do Climatempo mudou e não consegui ler a previsão.")
    return element.get_text(" ", strip=True)


def _number(text: str) -> float:
    match = _NUMBER.search(text)
    if not match:
        raise WeatherError("O site do Climatempo mudou e não consegui ler a previsão.")
    return float(match.group().replace(",", "."))


def forecast(city: City, day: str = "today") -> DayForecast:
    """Mínima, máxima, chuva e umidade de hoje ou amanhã."""
    url = PAGES[day].format(id=city.id, slug=city.slug)
    soup = _get_soup(url)

    rain_values = [e.get_text(strip=True) for e in soup.select(SEL_RAIN)]
    rain_mm = 0.0
    rain_chance = 0
    for value in rain_values:
        if "mm" in value:
            rain_mm = _number(value)
        elif "%" in value:
            rain_chance = int(_number(value))

    humidity = [int(_number(e.get_text())) for e in soup.select(SEL_HUMIDITY)]
    desc_el = soup.select_one(SEL_DESC)

    return DayForecast(
        city=city,
        minimum=int(_number(_text(soup, SEL_MIN))),
        maximum=int(_number(_text(soup, SEL_MAX))),
        description=desc_el.get_text(" ", strip=True) if desc_el else "",
        rain_mm=rain_mm,
        rain_chance=rain_chance,
        humidity_min=humidity[0] if len(humidity) >= 2 else None,
        humidity_max=humidity[1] if len(humidity) >= 2 else None,
    )


def now(city: City) -> NowWeather:
    """Temperatura e condição neste momento."""
    soup = _get_soup(PAGES["now"].format(id=city.id, slug=city.slug))

    temp_el = soup.select_one(SEL_NOW.format(field="temperature"))
    if temp_el is None or not _NUMBER.search(temp_el.get("data-weather-number", "")):
        raise WeatherError("O Climatempo está sem a medição de agora para essa cidade.")

    feels_el = soup.select_one(SEL_NOW.format(field="thermal-sensation"))
    feels_raw = feels_el.get("data-weather-number", "") if feels_el else ""
    cond_el = soup.select_one(SEL_NOW_CONDITION)

    return NowWeather(
        city=city,
        temperature=int(_number(temp_el["data-weather-number"])),
        feels_like=int(_number(feels_raw)) if _NUMBER.search(feels_raw) else None,
        condition=(cond_el.get("data-weather-text") or "").strip() if cond_el else "",
    )


# ------------------------------------------------------------------ fala


def _decimal(value: float) -> str:
    """1.2 -> '1,2'; 3.0 -> '3' (do jeito que se fala)."""
    return f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def _first_sentence(text: str) -> str:
    sentence = text.split(".")[0].strip()
    return f"{sentence}." if sentence else ""


def _rain_sentence(fc: DayForecast) -> str:
    if fc.rain_chance == 0 or fc.rain_mm == 0:
        return "sem previsão de chuva"
    return f"{fc.rain_chance} por cento de chance de chuva, cerca de {_decimal(fc.rain_mm)} milímetros"


def describe_day(fc: DayForecast, day: str, focus: str) -> str:
    when = "amanhã" if day == "tomorrow" else "hoje"
    place = fc.city.spoken

    if focus == "rain":
        if fc.rain_chance == 0 or fc.rain_mm == 0:
            return f"Não há previsão de chuva {when} em {place}."
        if fc.rain_chance >= 60:
            verdict = "Sim, deve chover"
        elif fc.rain_chance >= 30:
            verdict = "Pode chover"
        else:
            verdict = "A chance de chuva é pequena"
        return (
            f"{verdict} {when} em {place}: {fc.rain_chance} por cento de chance, "
            f"cerca de {_decimal(fc.rain_mm)} milímetros."
        )

    if focus == "temp":
        return f"{when.capitalize()} em {place}, mínima de {fc.minimum} e máxima de {fc.maximum} graus."

    parts = [
        f"{when.capitalize()} em {place}: mínima de {fc.minimum} e máxima de {fc.maximum} graus, "
        f"{_rain_sentence(fc)}."
    ]
    if fc.description:
        parts.append(_first_sentence(fc.description))
    return " ".join(parts)


def describe_now(nw: NowWeather) -> str:
    text = f"Agora em {nw.city.spoken} faz {nw.temperature} graus"
    if nw.feels_like is not None and nw.feels_like != nw.temperature:
        text += f", com sensação de {nw.feels_like}"
    text += "."
    if nw.condition:
        text += f" {nw.condition}."
    return text
