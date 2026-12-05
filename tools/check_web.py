"""Verificação dos recursos de internet do Jarvix: abrir sites, pesquisar e clima.

Não abre o navegador e não fala nada: as chamadas ao navegador e à voz são
trocadas por registros, e o script confere o que TERIA acontecido.

    .venv\\Scripts\\python tools\\check_web.py            (completo, usa internet)
    .venv\\Scripts\\python tools\\check_web.py --offline  (só o que não usa rede)
    .venv\\Scripts\\python tools\\check_web.py --browser  (+ busca real no YouTube em segundo plano)

Seções:
    1. Dependências       bs4 e requests instalados e no requirements.txt
    2. Configuração       settings.yaml, commands.yaml e tipos de ação
    3. Casamento          frase falada -> comando certo + valor da lacuna
    4. Lacunas            "{alvo}" substituído nas ações e no reply
    5. Sites (offline)    domínio ditado, apelidos, comparação de domínio
    6. Sites (internet)   DuckDuckGo: sites reais abrem, o resto é recusado
    7. Clima (internet)   Climatempo + BeautifulSoup: números coerentes
    8. Ponta a ponta      assistente completo: o que ele fala e o que abre
    9. Selenium           (só com --browser) busca no YouTube de verdade e captura o link enviado ao Windows
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PASS = "  [ok]  "
FAIL = "  [XX]  "
SKIP = "  [--]  "

failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> bool:
    print(f"{PASS if condition else FAIL}{label}{(' — ' + detail) if detail else ''}")
    if not condition:
        failures.append(label)
    return condition


def skip(label: str, why: str) -> None:
    print(f"{SKIP}{label} — {why}")


def section(title: str) -> None:
    print(f"\n--- {title} ---")


# --------------------------------------------------------------------------


def check_dependencies() -> bool:
    section("1. Dependências")
    ok = True
    for module, package in [("bs4", "beautifulsoup4"), ("requests", "requests"), ("selenium", "selenium")]:
        try:
            mod = __import__(module)
            check(f"{package} instalado", True, getattr(mod, "__version__", "?"))
        except ImportError:
            ok = check(f"{package} instalado", False, "rode: .venv\\Scripts\\python -m pip install -r requirements.txt")
    reqs = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")
    for package in ("beautifulsoup4", "requests", "selenium"):
        check(f"{package} no requirements.txt", package in reqs)
    return ok


def check_config():
    section("2. Configuração")
    from jarvix.actions import known_types
    from jarvix.config import load_commands, load_settings

    settings = load_settings()
    commands = load_commands()
    check("weather.default_city definido", bool(settings.weather.default_city.strip()),
          repr(settings.weather.default_city))
    check("weather.timeout_s razoável", 1 <= settings.weather.timeout_s <= 30, f"{settings.weather.timeout_s}s")

    types = known_types()
    for kind in ("web", "weather", "browser"):
        check(f"ação '{kind}' registrada", kind in types)

    ids = {c.id for c in commands}
    for cid in ("abrir_site", "pesquisar", "tempo_hoje", "tempo_amanha", "chuva_hoje",
                "chuva_amanha", "maxima_minima", "temperatura_agora",
                "youtube_tocar", "youtube_primeiro_video", "fechar_navegador"):
        check(f"comando '{cid}' ativo", cid in ids)

    site = next((c for c in commands if c.id == "abrir_site"), None)
    if site:
        check("abrir_site sem 'reply' (o 'Abrindo...' vem depois de achar o site)", not site.reply,
              repr(site.reply) if site.reply else "")
    return settings, commands


def check_matching(settings, commands) -> None:
    section("3. Casamento de frases (sem áudio)")
    from jarvix.intents import IntentMatcher
    from jarvix.wakeword import WakeWordDetector

    matcher = IntentMatcher(commands, settings.behavior.intent_threshold)
    cases: list[tuple[str, str | None, dict[str, str]]] = [
        # comandos fixos antigos continuam ganhando
        ("abre o youtube", "abrir_youtube", {}),
        ("abre youtube", "abrir_youtube", {}),
        ("abre o zap", "abrir_whatsapp", {}),
        ("abrir o spotify", "abrir_spotify", {}),
        ("abre a pasta de projetos", "abrir_pasta_dev", {}),
        # qualquer site
        ("abre o netflix", "abrir_site", {"alvo": "netflix"}),
        ("abrir gitlab", "abrir_site", {"alvo": "gitlab"}),
        ("abre o site do mercado livre", "abrir_site", {"alvo": "mercado livre"}),
        ("acessa o twitch", "abrir_site", {"alvo": "twitch"}),
        ("entra no instagram", "abrir_site", {"alvo": "instagram"}),
        ("abre g1 ponto com ponto br", "abrir_site", {"alvo": "g1 ponto com ponto br"}),
        # pesquisa
        ("pesquisar receita de bolo", "pesquisar", {"termo": "receita de bolo"}),
        ("pesquise preço do dólar", "pesquisar", {"termo": "preco do dolar"}),
        ("pesquisa no google python", "pesquisar", {"termo": "python"}),
        ("procura tênis de corrida", "pesquisar", {"termo": "tenis de corrida"}),
        # clima
        ("previsão do tempo", "tempo_hoje", {}),
        ("qual a previsão do tempo em Curitiba", "tempo_hoje", {"cidade": "curitiba"}),
        ("como está o tempo no Rio de Janeiro", "tempo_hoje", {"cidade": "rio de janeiro"}),
        ("previsão do tempo para amanhã", "tempo_amanha", {}),
        ("previsão do tempo para amanhã em Campinas", "tempo_amanha", {"cidade": "campinas"}),
        ("vai chover hoje?", "chuva_hoje", {}),
        ("vai chover em Belo Horizonte", "chuva_hoje", {"cidade": "belo horizonte"}),
        ("vai chover amanhã", "chuva_amanha", {}),
        ("vai chover amanhã em Salvador", "chuva_amanha", {"cidade": "salvador"}),
        ("qual a máxima de hoje", "maxima_minima", {}),
        ("máxima e mínima em Recife", "maxima_minima", {"cidade": "recife"}),
        ("quantos graus está fazendo", "temperatura_agora", {}),
        ("tá frio?", "temperatura_agora", {}),
        # nada a ver com nada
        ("banana com chocolate azul", None, {}),
        # antigos que não podem ter quebrado
        ("que horas são", "que_horas", {}),
        ("que dia é hoje", "que_dia", {}),
        ("aumenta o volume", "volume_mais", {}),
        ("ativar modo trabalho", "modo_trabalho", {}),
    ]
    for text, expected, slots in cases:
        match = matcher.match(text)
        got = match.command.id if match else None
        got_slots = match.slots if match else {}
        detail = f"veio {got} {got_slots}" if (got != expected or got_slots != slots) else ""
        check(f"{text!r} -> {expected} {slots or ''}", got == expected and got_slots == slots, detail)

    detector = WakeWordDetector.from_settings(settings)
    phrase = f"{detector.word}, abre o netflix"
    inline = detector.detect(phrase)
    match = matcher.match(inline.remainder) if inline and inline.remainder else None
    check(f"tudo junto: {phrase!r} -> abrir_site",
          bool(match and match.command.id == "abrir_site"),
          f"resto={inline.remainder!r}" if inline else "palavra de ativação não detectada")


def check_slots() -> None:
    section("4. Substituição das lacunas")
    from jarvix.intents import fill_slots

    check("string", fill_slots("Abrindo {alvo}.", {"alvo": "netflix"}) == "Abrindo netflix.")
    check("lacuna sem valor vira vazio", fill_slots("{cidade}", {}) == "")
    nested = fill_slots([{"type": "web", "query": "{alvo}", "n": 3}], {"alvo": "g1"})
    check("dentro de lista/dict, sem mexer em número", nested == [{"type": "web", "query": "g1", "n": 3}],
          repr(nested))


def check_sites_offline() -> None:
    section("5. Sites — regras locais (sem internet)")
    from jarvix import web

    for spoken, domain in [
        ("g1 ponto com ponto br", "g1.com.br"),
        ("g1 com br", "g1.com.br"),
        ("mercado livre ponto com ponto br", "mercadolivre.com.br"),
        ("globo tv", None),
        ("net", None),
        ("netflix", None),
    ]:
        got = web.spoken_domain(spoken)
        check(f"domínio ditado {spoken!r} -> {domain}", got == domain, f"veio {got}")

    check("limpa 'site do' do começo", web.clean_site_name("site do github") == "github")

    aliases = {"zap": "https://web.whatsapp.com", "google drive": "https://drive.google.com"}
    check("apelido exato", web.resolve_alias("zap", aliases) == "https://web.whatsapp.com")
    check("apelido de duas palavras", web.resolve_alias("google drive", aliases) == "https://drive.google.com")
    check("sem apelido parecido -> None", web.resolve_alias("netflix", aliases) is None)

    for name, host, expected in [
        ("youtube", "www.youtube.com", True),
        ("mercado livre", "www.mercadolivre.com.br", True),
        ("git hub", "github.com", True),
        ("vscode", "code.visualstudio.com", True),
        ("globo tv", "redeglobo.globo.com", True),
        ("porta", "pt.wikipedia.org", False),
        ("receita de bolo", "www.tudogostoso.com.br", False),
    ]:
        got = web.name_matches_host(name, host)
        check(f"{name!r} é do domínio {host}? {'sim' if expected else 'não'}", got == expected)

    url = web.search_url("no google preço do dólar")
    check("pesquisa vira Google sem o 'no google'", url == "https://www.google.com/search?q=preco+do+dolar", url)


def check_sites_online() -> None:
    section("6. Sites — DuckDuckGo de verdade (internet)")
    from jarvix import web

    # (nome falado, pedaço que precisa estar no domínio)
    real = [("youtube", "youtube"), ("netflix", "netflix"), ("instagram", "instagram"),
            ("twitch", "twitch"), ("linkedin", "linkedin"), ("mercado livre", "mercado"),
            # nome separado em duas palavras, como o Whisper às vezes escreve
            ("git hub", "github"), ("net flix", "netflix"), ("linked in", "linkedin")]
    not_sites = ["receita de bolo", "porta", "previsao do tempo", "musica relaxante", "cachorro"]

    for name, piece in real:
        started = time.monotonic()
        try:
            result = web.find_site(name)
        except web.SiteLookupError as exc:
            check(f"abre {name!r}", False, f"DuckDuckGo falhou: {exc}")
            continue
        host = urlparse(result.url or "").hostname or ""
        check(f"abre {name!r}", piece in host,
              f"{result.url} ({time.monotonic() - started:.1f}s)" if result.url else "foi recusado")

    for name in not_sites:
        try:
            result = web.find_site(name)
        except web.SiteLookupError as exc:
            check(f"recusa {name!r}", False, f"DuckDuckGo falhou: {exc}")
            continue
        check(f"recusa {name!r} (é pesquisa, não site)", result.url is None,
              f"abriria {result.url}" if result.url else "")

    # Reserva: finge que o DuckDuckGo está bloqueando e confere que o Bing assume.
    def blocked(_name: str) -> str:
        raise web.SiteLookupError("simulado: DuckDuckGo bloqueado")

    original = web._PROVIDERS
    web._PROVIDERS = (("DuckDuckGo", blocked, False),) + original[1:]
    try:
        for name, piece in [("netflix", "netflix"), ("git hub", "github"), ("twitch", "twitch")]:
            try:
                result = web.find_site(name)
                host = urlparse(result.url or "").hostname or ""
                check(f"sem DuckDuckGo, Bing abre {name!r}", piece in host, result.url or "foi recusado")
            except web.SiteLookupError as exc:
                check(f"sem DuckDuckGo, Bing abre {name!r}", False, f"Bing falhou: {exc}")
        try:
            result = web.find_site("receita de bolo")
            check("sem DuckDuckGo, Bing recusa 'receita de bolo'", result.url is None,
                  f"abriria {result.url}" if result.url else "")
        except web.SiteLookupError as exc:
            check("sem DuckDuckGo, Bing recusa 'receita de bolo'", False, f"Bing falhou: {exc}")
    finally:
        web._PROVIDERS = original

    check("raiz do site: api.github.com -> github.com",
          web.site_root("https://api.github.com/x") == "https://github.com")
    check("raiz do site: lista.mercadolivre.com.br -> mercadolivre.com.br",
          web.site_root("https://lista.mercadolivre.com.br/a") == "https://mercadolivre.com.br")
    check("raiz do site: www.twitch.tv fica igual",
          web.site_root("https://www.twitch.tv/") == "https://www.twitch.tv")


def check_weather_online(settings) -> None:
    section("7. Clima — Climatempo + BeautifulSoup (internet)")
    from jarvix import weather

    weather.configure(settings.weather.default_city, settings.weather.timeout_s)
    try:
        city = weather.find_city(settings.weather.default_city)
        check(f"cidade padrão encontrada ({settings.weather.default_city})", True,
              f"{city.name} - {city.uf}, id {city.id}")
    except weather.WeatherError as exc:
        check("cidade padrão encontrada", False, f"{exc} — confira weather.default_city")
        return

    try:
        weather.find_city("cidadequenaoexiste xyz")
        check("cidade inexistente dá erro amigável", False, "achou alguma coisa")
    except weather.WeatherError as exc:
        check("cidade inexistente dá erro amigável", True, str(exc))

    for day in ("today", "tomorrow"):
        label = "hoje" if day == "today" else "amanhã"
        try:
            fc = weather.forecast(city, day)
        except weather.WeatherError as exc:
            check(f"previsão de {label} lida", False, str(exc))
            continue
        check(f"previsão de {label} lida", True,
              f"mín {fc.minimum}°, máx {fc.maximum}°, chuva {fc.rain_chance}% / {fc.rain_mm}mm")
        check(f"  {label}: mínima <= máxima e entre -15 e 50", -15 <= fc.minimum <= fc.maximum <= 50)
        check(f"  {label}: chance de chuva entre 0 e 100", 0 <= fc.rain_chance <= 100)
        check(f"  {label}: tem descrição do dia", bool(fc.description), fc.description[:60])
        print(f"        fala completa: {weather.describe_day(fc, day, 'full')}")

    try:
        nw = weather.now(city)
        check("temperatura de agora lida", -15 <= nw.temperature <= 50,
              f"{nw.temperature}°, sensação {nw.feels_like}, {nw.condition!r}")
        print(f"        fala: {weather.describe_now(nw)}")
    except weather.WeatherError as exc:
        check("temperatura de agora lida", False, str(exc))


def check_end_to_end(settings, commands, online: bool) -> None:
    section("8. Ponta a ponta pelo assistente (sem voz e sem navegador)")
    from jarvix import assistant as assistant_module

    from jarvix import browser as browser_module

    opened: list[str] = []
    spoken: list[str] = []
    real_startfile = os.startfile
    os.startfile = lambda target, *a, **k: opened.append(str(target))  # type: ignore[assignment]
    controls_patch = patch("jarvix.browser_tabs._controls")
    controls = controls_patch.start().return_value.__enter__.return_value
    controls.tabs.return_value = {}
    controls.new_tab.return_value = None

    # Simula a busca e deixa o assistente escolher como abrir o link retornado.
    fake = browser_module.browser
    real_methods = (fake.remember_page, fake.youtube_search, fake.youtube_first_video, fake.close)
    video_url = "https://www.youtube.com/watch?v=video-falso"
    fake.remember_page = Mock()
    fake.youtube_search = Mock(return_value=(video_url, "Video Falso"))
    fake.youtube_first_video = Mock(return_value=(video_url, "Video Falso"))
    fake.close = Mock()
    try:
        bot = assistant_module.Assistant(settings, commands)
        bot.speak = lambda text, wait=False: spoken.append(text)  # type: ignore[method-assign]

        def run(text: str) -> tuple[list[str], list[str]]:
            opened.clear()
            spoken.clear()
            bot.simulate(text)
            return list(opened), list(spoken)

        o, s = run("abre o youtube")
        check("'abre o youtube' usa o navegador padrão", o == ["https://www.youtube.com"], f"{o} {s}")
        check("  e guarda a página para o próximo comando",
              fake.remember_page.call_args == call("https://www.youtube.com"))

        o, s = run("abre o primeiro vídeo")
        check("'abre o primeiro vídeo' abre o vídeo da página no navegador padrão",
              fake.youtube_first_video.call_count == 1 and o == [video_url], f"{o} {s}")
        check("  e fala o título", s == ["Tocando Video Falso."], f"{s}")

        o, s = run("toca Coldplay no YouTube")
        check("'toca Coldplay no YouTube' busca 'coldplay' e abre o vídeo no navegador padrão",
              fake.youtube_search.call_args == call("coldplay") and o == [video_url], f"{o}")

        o, s = run("abre o primeiro vídeo de receita de bolo")
        check("'abre o primeiro vídeo de receita de bolo' busca e abre o vídeo no navegador padrão",
              fake.youtube_search.call_args == call("receita de bolo") and o == [video_url], f"{o}")

        o, s = run("fecha o navegador")
        check("'fecha o navegador' encerra a sessão de busca", fake.close.call_count == 1 and not o, f"{o} {s}")

        o, s = run("abre o instagram")
        check("'abre o instagram' abre pela lista embutida", o == ["https://www.instagram.com"], f"{o} {s}")

        o, s = run("abre o google drive")
        check("'abre o google drive' usa o navegador padrão", o == ["https://drive.google.com"], f"{o} {s}")

        o, s = run("Abril, Xis!")
        check("'Abril, Xis!' (X mal transcrito) abre x.com", o == ["https://x.com"], f"{o} {s}")

        o, s = run("Instagram.")
        check("'Instagram.' sozinho (sem 'abre') abre o Instagram", o == ["https://www.instagram.com"], f"{o} {s}")

        o, s = run("Esse é o primeiro vídeo do YouTube.")
        check("'Esse é o primeiro vídeo do YouTube.' NÃO reabre o YouTube",
              "https://www.youtube.com" not in o, f"{o}")

        o, s = run("O que houve amanhã em Sorocaba?")
        check("'O que houve amanhã em Sorocaba?' NÃO ativa o modo trabalho",
              not any("modo trabalho" in x.lower() for x in s), f"{s}")

        o, s = run("pesquisar receita de bolo")
        check("'pesquisar receita de bolo' abre o Google",
              o == ["https://www.google.com/search?q=receita+de+bolo"], f"{o}")
        check("  e fala 'Pesquisando receita de bolo.'", s == ["Pesquisando receita de bolo."], f"{s}")

        o, s = run("abre g1 ponto com ponto br")
        check("'abre g1 ponto com ponto br' abre g1.com.br", o == ["https://g1.com.br"], f"{o} {s}")

        o, s = run("abre o magalu")
        check("'abre o magalu' usa o apelido", o == ["https://www.magazineluiza.com.br"], f"{o} {s}")

        if not online:
            skip("sites pela busca e clima", "rodando com --offline")
            return

        o, s = run("abre o netflix")
        check("'abre o netflix' abre netflix", len(o) == 1 and "netflix" in o[0], f"{o}")
        check("  e fala 'Abrindo netflix.' depois de achar", s == ["Abrindo netflix."], f"{s}")

        o, s = run("abre receita de bolo")
        check("'abre receita de bolo' NÃO abre nada", o == [], f"abriu {o}")
        check("  e sugere 'pesquisar'", len(s) == 1 and "pesquisar receita de bolo" in s[0], f"{s}")

        o, s = run("vai chover amanhã em Curitiba")
        check("'vai chover amanhã em Curitiba' responde sobre amanhã em Curitiba",
              len(s) == 1 and "amanhã" in s[0] and "Curitiba" in s[0] and not o, f"{s}")

        o, s = run("quantos graus está fazendo")
        city = settings.weather.default_city
        check(f"'quantos graus está fazendo' usa a cidade padrão ({city})",
              len(s) == 1 and s[0].startswith("Agora em") and "graus" in s[0], f"{s}")

        o, s = run("previsão do tempo em cidadequenaoexiste")
        check("cidade inexistente: responde sem travar", len(s) == 1 and "Não" in s[0], f"{s}")
    finally:
        controls_patch.stop()
        os.startfile = real_startfile  # type: ignore[assignment]
        fake.remember_page, fake.youtube_search, fake.youtube_first_video, fake.close = real_methods  # type: ignore[method-assign]


def check_browser_real() -> None:
    section("9. Busca real do YouTube em segundo plano")
    from jarvix.actions import ActionError, run_actions
    from jarvix.browser import browser

    started = time.monotonic()
    try:
        with patch("os.startfile") as startfile, patch("jarvix.browser_tabs._controls") as access:
            controls = access.return_value.__enter__.return_value
            controls.tabs.return_value = {}
            controls.new_tab.return_value = None
            reply = run_actions([{"type": "browser", "op": "youtube_play", "query": "coldplay yellow"}])
        url = startfile.call_args.args[0] if startfile.called else ""
        check("busca no YouTube e envia o vídeo ao navegador padrão",
              startfile.call_count == 1 and urlparse(url).path == "/watch",
              f"{reply!r} em {time.monotonic() - started:.1f}s")
        check("a sessão de busca continua na página de resultados",
              urlparse(browser.driver().current_url).path == "/results")
    except ActionError as exc:
        check("busca em segundo plano", False, str(exc))
    finally:
        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--offline", action="store_true", help="pula o que precisa de internet")
    parser.add_argument("--verbose", action="store_true", help="mostra o log do Jarvix junto")
    parser.add_argument("--browser", action="store_true",
                        help="testa também a busca real do YouTube em segundo plano")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO if args.verbose else logging.CRITICAL,
                        format="        log: %(message)s")

    print("Verificação: sites, pesquisa, clima e YouTube")
    if not check_dependencies():
        print("\nInstale as dependências antes de continuar.")
        return 1
    settings, commands = check_config()
    check_matching(settings, commands)
    check_slots()
    check_sites_offline()
    if args.offline:
        section("6 e 7. Internet")
        skip("DuckDuckGo e Climatempo", "rodando com --offline")
    else:
        check_sites_online()
        check_weather_online(settings)
    check_end_to_end(settings, commands, online=not args.offline)
    if args.browser:
        check_browser_real()
    else:
        section("9. Busca real do YouTube em segundo plano")
        skip("Selenium buscando no YouTube", "use --browser para testar")

    print()
    if failures:
        print(f"{len(failures)} falha(s):")
        for label in failures:
            print(f"  - {label}")
        return 1
    print("Tudo certo.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
