"""Transforma o nome falado de um site em URL, sem cadastrar caminho por caminho.

Ordem de tentativa para "abrir X":
    1. apelido do commands.yaml   ("zap" -> https://web.whatsapp.com)
    2. domínio dito em voz alta   ("g1 ponto com ponto br" -> https://g1.com.br)
    3. primeiro resultado do DuckDuckGo (!ducky), SE o domínio bater com o nome
       (se o DuckDuckGo bloquear ou cair, pergunta ao Bing, lido com BeautifulSoup)

O passo 3 é o que dispensa o cadastro. O Jarvix pergunta ao DuckDuckGo qual é
o primeiro resultado e confere o domínio antes de abrir:

    "youtube"       -> youtube.com              abre
    "mercado livre" -> mercadolivre.com.br      abre
    "git hub"       -> github.com               abre (tolera erro de transcrição)
    "porta"         -> pt.wikipedia.org/...     NÃO abre: isso é pesquisa

Assim "abrir" fica só para sites; para procurar algo, use "pesquisar".
O site abre no seu navegador de sempre, com os seus logins.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz, process

from .monitor import event
from .text import normalize

log = logging.getLogger(__name__)

FIRST_RESULT_URL = "https://duckduckgo.com/?q=!ducky+{q}"
# Reserva quando o DuckDuckGo bloqueia: primeiro resultado orgânico do Bing.
BING_URL = "https://www.bing.com/search"
BING_FIRST_LINK = "li.b_algo h2 a"
SEARCH_URL = "https://www.google.com/search?q={q}"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9",
}
TIMEOUT_S = 6.0

# O DuckDuckGo responde ao !ducky com uma página mínima com meta refresh, em
# dois formatos: "url=/l/?uddg=<url codificada>&rut=..." (o normal) ou
# "url=https://drive.google.com" (direto, para alguns sites conhecidos).
_REFRESH = re.compile(r"""http-equiv=['"]refresh['"][^>]*url=([^'"]+)""", re.IGNORECASE)
_UDDG = re.compile(r"uddg=([^&]+)")

# Terminações que, faladas no fim, indicam que a pessoa ditou um domínio.
# "tv", "app", "me" e "ai" ficaram de fora de propósito: são palavras comuns
# ("abrir globo tv") e virariam domínios que não existem.
_TLDS = frozenset({"com", "br", "org", "net", "io", "dev", "gov", "edu"})

# Pedaços do domínio que não dizem nada sobre o site ("www", "com", "pt"...).
_GENERIC_LABELS = _TLDS | {"www", "m", "pt", "en", "web", "app", "co", "uk", "info", "tv"}

# Palavras que sobram no começo: "abre o site do github" -> "github".
_LEADING_NOISE = frozenset({"site", "pagina", "o", "a", "do", "da", "de", "no", "na", "meu", "minha"})

ALIAS_MIN_SCORE = 88
# Quão parecido o nome falado precisa ser de um pedaço do domínio.
DOMAIN_MIN_SCORE = 80
# Para "globo tv" -> globoplay.globo.com: um pedaço do domínio contido no nome
# (ou vice-versa) também vale, desde que não seja curto demais ("g", "br").
MIN_CONTAINED_LEN = 4


# Os principais sites, para abrir sem depender de buscador (rápido, funciona
# mesmo se o DuckDuckGo e o Bing bloquearem). As chaves são do jeito que se
# FALA e que o Whisper costuma escrever: "xis" para o X, "insta"...
# Para acrescentar os seus, use 'sites' no commands.yaml (têm prioridade).
POPULAR_SITES: dict[str, str] = {
    # redes sociais e mensagens
    "instagram": "https://www.instagram.com", "insta": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "face": "https://www.facebook.com",
    "x": "https://x.com", "xis": "https://x.com", "twitter": "https://x.com",
    "tiktok": "https://www.tiktok.com", "tik tok": "https://www.tiktok.com",
    "threads": "https://www.threads.net", "kwai": "https://www.kwai.com",
    "linkedin": "https://www.linkedin.com", "reddit": "https://www.reddit.com",
    "pinterest": "https://www.pinterest.com", "discord": "https://discord.com/app",
    "telegram": "https://web.telegram.org", "whatsapp": "https://web.whatsapp.com",
    # google e e-mail
    "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com",
    "google tradutor": "https://translate.google.com", "tradutor": "https://translate.google.com",
    "google agenda": "https://calendar.google.com", "agenda": "https://calendar.google.com",
    "google fotos": "https://photos.google.com", "fotos": "https://photos.google.com",
    "outlook": "https://outlook.live.com", "hotmail": "https://outlook.live.com",
    # vídeo e música
    "youtube": "https://www.youtube.com", "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com", "disney plus": "https://www.disneyplus.com",
    "disney": "https://www.disneyplus.com", "globoplay": "https://globoplay.globo.com",
    "max": "https://www.max.com", "hbo max": "https://www.max.com",
    "twitch": "https://www.twitch.tv", "spotify web": "https://open.spotify.com",
    "deezer": "https://www.deezer.com",
    # compras e serviços
    "mercado livre": "https://www.mercadolivre.com.br", "amazon": "https://www.amazon.com.br",
    "shopee": "https://shopee.com.br", "magalu": "https://www.magazineluiza.com.br",
    "magazine luiza": "https://www.magazineluiza.com.br", "americanas": "https://www.americanas.com.br",
    "casas bahia": "https://www.casasbahia.com.br", "aliexpress": "https://pt.aliexpress.com",
    "shein": "https://br.shein.com", "olx": "https://www.olx.com.br", "kabum": "https://www.kabum.com.br",
    "ifood": "https://www.ifood.com.br", "uber": "https://www.uber.com/br",
    # bancos
    "nubank": "https://nubank.com.br", "itau": "https://www.itau.com.br",
    "bradesco": "https://banco.bradesco", "banco do brasil": "https://www.bb.com.br",
    "caixa": "https://www.caixa.gov.br", "inter": "https://inter.co",
    "santander": "https://www.santander.com.br",
    # notícias e referência
    "g1": "https://g1.globo.com", "ge": "https://ge.globo.com", "globo esporte": "https://ge.globo.com",
    "uol": "https://www.uol.com.br", "globo": "https://www.globo.com", "terra": "https://www.terra.com.br",
    "wikipedia": "https://pt.wikipedia.org",
    # trabalho e estudo
    "chat gpt": "https://chatgpt.com", "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com", "github": "https://github.com", "gitlab": "https://gitlab.com",
    "stack overflow": "https://stackoverflow.com", "canva": "https://www.canva.com",
    "notion": "https://www.notion.so", "trello": "https://trello.com",
    # jogos
    "steam": "https://store.steampowered.com", "epic games": "https://store.epicgames.com",
    "roblox": "https://www.roblox.com",
}

class SiteLookupError(Exception):
    """Não deu para consultar nenhum buscador (rede, bloqueio, layout)."""


@dataclass
class SiteResult:
    url: str | None  # None = não existe site com esse nome; era pesquisa
    name: str


def clean_site_name(query: str) -> str:
    words = normalize(query).split()
    while words and words[0] in _LEADING_NOISE:
        words.pop(0)
    return " ".join(words)


def spoken_domain(query: str) -> str | None:
    """'g1 ponto com ponto br' / 'g1 com br' -> 'g1.com.br'. None se não for domínio."""
    words = [w for w in normalize(query).split() if w != "ponto"]
    tld_start = len(words)
    while tld_start > 0 and words[tld_start - 1] in _TLDS:
        tld_start -= 1
    name, tlds = words[:tld_start], words[tld_start:]
    # O Whisper às vezes escreve "g1.com.br" e às vezes "g1 ponto com ponto br";
    # depois do normalize os dois viram a mesma coisa. Exige um nome antes da
    # terminação para "abrir net" (a operadora) não virar "https://.net".
    if not name or not tlds:
        return None
    return "".join(name) + "." + ".".join(tlds)


def resolve_alias(query: str, aliases: dict[str, str]) -> str | None:
    if not aliases:
        return None
    keys = {normalize(k): v for k, v in aliases.items()}
    found = process.extractOne(normalize(query), list(keys), scorer=fuzz.ratio)
    if found and found[1] >= ALIAS_MIN_SCORE:
        return keys[found[0]]
    return None


def name_matches_host(name: str, host: str) -> bool:
    """O domínio é "do" nome falado? 'mercado livre' x www.mercadolivre.com.br -> sim."""
    compact = normalize(name).replace(" ", "")
    if not compact:
        return False
    labels = [
        part for part in re.split(r"[.\-]", host.lower())
        if part and part not in _GENERIC_LABELS
    ]
    for label in labels:
        if fuzz.ratio(compact, label) >= DOMAIN_MIN_SCORE:
            return True
        shorter, longer = sorted((compact, label), key=len)
        if len(shorter) >= MIN_CONTAINED_LEN and shorter in longer:
            return True
    return False


def first_result(name: str) -> str:
    """URL do primeiro resultado do DuckDuckGo para o nome. Levanta SiteLookupError."""
    try:
        response = requests.get(
            FIRST_RESULT_URL.format(q=quote_plus(name)), headers=HEADERS,
            timeout=TIMEOUT_S, allow_redirects=False,
        )
    except requests.RequestException as exc:
        log.warning("DuckDuckGo: falha ao buscar %r: %s", name, exc)
        raise SiteLookupError(str(exc)) from exc

    # Quando desconfia de robô, o DuckDuckGo redireciona para uma página de
    # erro 418 (ou responde 403). Acontece depois de muitas consultas seguidas.
    if response.status_code != 200:
        log.warning("DuckDuckGo recusou a consulta (HTTP %d%s).", response.status_code,
                    ", bloqueio anti-robô" if "418" in response.headers.get("location", "") else "")
        raise SiteLookupError(f"HTTP {response.status_code}")

    refresh = _REFRESH.search(response.text)
    if not refresh:
        log.warning("DuckDuckGo: resposta sem redirecionamento para %r.", name)
        raise SiteLookupError("resposta sem redirecionamento")
    target = refresh.group(1)
    wrapped = _UDDG.search(target)
    return unquote(wrapped.group(1)) if wrapped else target


def _decode_bing_link(href: str) -> str:
    """O Bing embrulha os links: /ck/a?...&u=a1<url em base64>. Desembrulha."""
    if "bing.com/ck/" not in href:
        return href
    encoded = (parse_qs(urlparse(href).query).get("u") or [""])[0]
    if not encoded.startswith("a1"):
        return href
    payload = encoded[2:]
    try:
        return base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return href


def bing_first_result(name: str) -> str:
    """Reserva do DuckDuckGo: primeiro resultado do Bing, lido com BeautifulSoup."""
    try:
        response = requests.get(
            BING_URL, params={"q": name, "setlang": "pt-BR", "cc": "BR"},
            headers=HEADERS, timeout=TIMEOUT_S,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        log.warning("Bing: falha ao buscar %r: %s", name, exc)
        raise SiteLookupError(str(exc)) from exc

    link = BeautifulSoup(response.content, "html.parser").select_one(BING_FIRST_LINK)
    if link is None or not link.get("href"):
        log.warning("Bing: resposta sem resultados para %r (layout mudou ou bloqueio).", name)
        raise SiteLookupError("sem resultados")
    return _decode_bing_link(str(link["href"]))


def site_root(url: str) -> str:
    """https://api.github.com/x -> https://github.com (abre o site, não um canto dele)."""
    host = urlparse(url).hostname or ""
    parts = host.split(".")
    # "mercadolivre.com.br" tem 3 partes registráveis; "github.com", 2.
    keep = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _TLDS else 2
    root = ".".join(parts[-keep:])
    if host in (root, f"www.{root}"):
        return f"https://{host}"
    return f"https://{root}"


# (nome no log, função, abrir a URL exata ou só a raiz do site)
_PROVIDERS = (
    ("DuckDuckGo", first_result, False),
    ("Bing", bing_first_result, True),
)


def find_site(query: str, aliases: dict[str, str] | None = None) -> SiteResult:
    """Descobre o site de um nome falado, ou diz que ele não existe.

    Pergunta ao DuckDuckGo; se ele estiver fora do ar, bloqueando ou sem
    resposta confiável, pergunta ao Bing. Levanta SiteLookupError só quando
    NENHUM dos dois respondeu.
    """
    name = clean_site_name(query)
    if not name:
        return SiteResult(None, name)
    alias = resolve_alias(name, aliases or {}) or resolve_alias(name, POPULAR_SITES)
    if alias:
        return SiteResult(alias, name)
    domain = spoken_domain(name)
    if domain:
        return SiteResult(f"https://{domain}", name)
    cached = _search_cache.get(name)
    if cached is not None:
        return SiteResult(cached or None, name)
    result = _search_site(name)
    _search_cache[name] = result.url or ""
    return result


# Nome -> URL ("" = não é site). Evita perguntar de novo ao buscador pelo
# mesmo nome na mesma sessão (e diminui a chance de ser bloqueado).
_search_cache: dict[str, str] = {}


def _search_site(name: str) -> SiteResult:

    # O Whisper às vezes separa a marca em duas palavras ("git hub", "net
    # flix"). Nesses casos o DuckDuckGo não tem certeza e devolve a própria
    # página de busca; com as palavras juntas ("github") ele acerta.
    attempts = [name]
    if " " in name:
        attempts.append(name.replace(" ", ""))

    answered = False
    seen_host = ""
    for provider, lookup, use_root in _PROVIDERS:
        for attempt in attempts:
            try:
                url = lookup(attempt)
            except SiteLookupError:
                break  # este buscador não está respondendo; tenta o próximo
            answered = True
            host = urlparse(url).hostname or ""
            if host.endswith(("duckduckgo.com", "bing.com")):
                continue  # sem primeiro resultado confiável
            seen_host = seen_host or host
            if name_matches_host(name, host):
                final = site_root(url) if use_root else url
                log.info("Site %r -> %s (via %s)", name, final, provider)
                if provider != _PROVIDERS[0][0]:
                    event("info", f"DuckDuckGo não respondeu; achei pelo {provider}.")
                return SiteResult(final, name)
        if seen_host:
            break  # um buscador deu um resultado de verdade, e não era o site

    if not answered:
        raise SiteLookupError("nenhum buscador respondeu")

    log.info("Site %r: primeiro resultado %s não é desse nome; não abro.", name, seen_host)
    event("info", f"'{name}' não parece um site: o primeiro resultado foi {seen_host or 'nenhum'}. "
                  "Se for um site real, cadastre um apelido em 'sites'.")
    return SiteResult(None, name)


def search_url(query: str) -> str:
    words = normalize(query).split()
    # "pesquisa no google X" às vezes chega aqui como "no google X".
    while words and words[0] in {"no", "na", "google", "sobre", "por"}:
        words.pop(0)
    return SEARCH_URL.format(q=quote_plus(" ".join(words)))
