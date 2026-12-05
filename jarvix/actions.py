"""Execução das ações declaradas no commands.yaml.

Cada `type:` do YAML tem um handler aqui. Todos recebem o dicionário da ação e
devolvem, opcionalmente, um texto para o assistente falar (usado pelos
comandos de informação, como "que horas são").
"""

from __future__ import annotations

import ctypes
import functools
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import ROOT
from .monitor import event

log = logging.getLogger(__name__)

XAMPP_ROOT = Path(r"C:\xampp")

# Servidores (httpd, mysqld): sem console e sobrevivem ao fechar o Jarvix.
_DETACHED = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
# Padrão para utilitários: roda sem console, sem piscar terminal na tela.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW

# NÃO use STARTUPINFO com SW_HIDE aqui. Ele parece a solução elegante para
# esconder o console, mas o estado "esconder" é herdado: qualquer programa
# gráfico que o processo filho abrir nasce invisível. Foi assim que o Spotify
# e as janelas do VS Code sumiam sem erro nenhum no log.


_WEEKDAYS = (
    "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
    "sexta-feira", "sábado", "domingo",
)
_MONTHS = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)

_VK = {
    "volume_up": 0xAF,
    "volume_down": 0xAE,
    "mute": 0xAD,
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
}


class ActionError(Exception):
    """A ação não pôde ser executada; a mensagem é dita ao usuário."""


Handler = Callable[[dict[str, Any]], str | None]
_HANDLERS: dict[str, Handler] = {}


def handler(name: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        _HANDLERS[name] = fn
        return fn

    return register


def run_actions(actions: list[dict[str, Any]]) -> list[str]:
    """Executa as ações em ordem. Retorna os textos a serem falados."""
    spoken: list[str] = []
    for index, action in enumerate(actions):
        kind = str(action.get("type", "")).strip()
        fn = _HANDLERS.get(kind)
        if fn is None:
            raise ActionError(f"Não conheço a ação '{kind}'.")
        log.info("Ação %d/%d: %s %s", index + 1, len(actions), kind, _summarize(action))
        event("action", f"{index + 1}/{len(actions)} {kind}  {_summarize(action)}")
        result = fn(action)
        if result:
            spoken.append(result)
    return spoken


def _summarize(action: dict[str, Any]) -> str:
    def short(value: Any) -> str:
        # Listas de apelidos ('sites') poluiriam o log e o monitor.
        if isinstance(value, dict) and len(value) > 2:
            return f"{{{len(value)} itens}}"
        return repr(value)

    return ", ".join(f"{k}={short(v)}" for k, v in action.items() if k != "type")


# ---------------------------------------------------------------- utilidades


def _resolve_path(raw: str) -> Path:
    """Caminhos relativos são relativos à raiz do projeto (a pasta do Jarvix).

    O `resolve()` tira o ".." do caminho: "../api" vira "C:\\DEV\\api", e não
    "C:\\DEV\\jarvix\\..\\api", que apareceria assim no log e no VS Code.
    """
    path = Path(os.path.expandvars(str(raw))).expanduser()
    return path if path.is_absolute() else (ROOT / path).resolve()


def _spawn(
    argv: list[str],
    cwd: Path | None = None,
    detached: bool = False,
    console: bool = False,
) -> None:
    """Dispara um processo sem bloquear o assistente.

    `detached=True`: servidores de longa duração (Apache, MySQL), que precisam
    sobreviver ao fechamento do Jarvix.
    `console=True`: o programa precisa de um console de verdade para funcionar
    (é o caso de CLIs em Node, como o do VS Code). Pisca um terminal na tela.

    Executáveis .bat/.cmd são passados direto: o CreateProcess do Windows já os
    roda via cmd.exe. Envolver em `cmd /c` de novo esbarraria na regra bizarra
    de remoção de aspas do cmd e quebraria caminhos com espaço.
    """
    if detached:
        flags = _DETACHED
    elif console:
        flags = 0
    else:
        flags = _NO_WINDOW
    try:
        subprocess.Popen(
            argv, cwd=str(cwd) if cwd else None, close_fds=True, creationflags=flags
        )
    except OSError as exc:
        raise ActionError(f"Não consegui executar {argv[0]}: {exc}") from exc


def is_running(image_name: str) -> bool:
    """True se um processo com esse executável estiver em execução."""
    try:
        result = subprocess.run(
            ["tasklist", "/NH", "/FI", f"IMAGENAME eq {image_name}"],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("tasklist falhou: %s", exc)
        return False
    return image_name.lower() in result.stdout.lower()


# ------------------------------------------------------------------ handlers


@handler("xampp")
def _xampp(action: dict[str, Any]) -> str | None:
    """Sobe/derruba Apache e MySQL.

    O `ctlscript.bat` do XAMPP é tudo-ou-nada, e o `mysql/scripts/ctl.bat START`
    roda o mysqld em primeiro plano (travaria o assistente). Por isso os
    executáveis são lançados direto, em modo detached.
    """
    root = _resolve_path(action.get("root", XAMPP_ROOT))
    op = str(action.get("op", "start")).lower()
    services = action.get("services") or ["apache", "mysql"]
    if op not in ("start", "stop"):
        raise ActionError(f"xampp: 'op' deve ser start ou stop, veio '{op}'.")

    specs = {
        "apache": {
            "image": "httpd.exe",
            "exe": root / "apache" / "bin" / "httpd.exe",
            "args": [],
            "cwd": root / "apache",
            "stop_script": root / "apache" / "scripts" / "ctl.bat",
        },
        "mysql": {
            "image": "mysqld.exe",
            "exe": root / "mysql" / "bin" / "mysqld.exe",
            "args": [f"--defaults-file={root / 'mysql' / 'bin' / 'my.ini'}", "--standalone"],
            "cwd": root / "mysql",
            "stop_script": root / "mysql" / "scripts" / "ctl.bat",
        },
    }

    for service in services:
        spec = specs.get(str(service).lower())
        if spec is None:
            raise ActionError(f"xampp: serviço desconhecido '{service}'.")

        if op == "start":
            if is_running(spec["image"]):
                log.info("%s já estava rodando.", service)
                continue
            exe = spec["exe"]
            if not exe.exists():
                raise ActionError(f"Não achei o {service} em {exe}.")
            _spawn([str(exe), *spec["args"]], cwd=spec["cwd"], detached=True)
            log.info("%s iniciado.", service)
        else:
            script = spec["stop_script"]
            if script.exists():
                _spawn([str(script), "STOP"], cwd=root)
            else:
                _spawn(["taskkill", "/F", "/IM", spec["image"]])
            log.info("%s parado.", service)
    return None


@functools.lru_cache(maxsize=1)
def _vscode_launcher() -> tuple[list[str], dict[str, str] | None]:
    """Descobre a melhor forma de chamar o CLI do VS Code.

    O jeito óbvio — `code.cmd` com o console suprimido — não funciona:
    CREATE_NO_WINDOW faz o CLI sair com código 0 sem abrir nada, e esconder o
    console com SW_HIDE faz o Electron herdar isso e criar a janela invisível.
    Deixar o console aparecer funciona, mas pisca um terminal preto na tela a
    cada comando quando o Jarvix roda pela bandeja (pythonw, sem console).

    A saída é chamar o mesmo cli.js que o code.cmd chama, porém pelo Code.exe,
    que é um binário gráfico e portanto nunca aloca console.
    """
    cli_cmd = shutil.which("code") or shutil.which("code.cmd")
    if cli_cmd is None:
        raise ActionError("Não encontrei o comando 'code' do VS Code no PATH.")

    root = Path(cli_cmd).parent.parent
    exe = next(
        (p for p in sorted(root.glob("*.exe")) if p.stem.lower().startswith("code")), None
    )
    # O caminho do cli.js carrega um hash de versão que muda a cada update.
    cli_js = next(
        iter(
            sorted(root.glob("*/resources/app/out/cli.js"))
            + sorted(root.glob("resources/app/out/cli.js"))
        ),
        None,
    )

    if exe is not None and cli_js is not None:
        env = dict(os.environ)
        env["ELECTRON_RUN_AS_NODE"] = "1"
        env.pop("VSCODE_DEV", None)
        log.debug("VS Code via %s + %s", exe.name, cli_js)
        return [str(exe), str(cli_js)], env

    log.warning(
        "Não achei o Code.exe/cli.js; caindo para o %s (pode piscar um console).",
        Path(cli_cmd).name,
    )
    return [cli_cmd], None


@handler("vscode")
def _vscode(action: dict[str, Any]) -> str | None:
    """Abre pastas no VS Code, uma janela para cada."""
    paths = action.get("paths") or ([action["path"]] if action.get("path") else [])
    if not paths:
        raise ActionError("vscode: informe 'path' ou 'paths'.")

    launcher, env = _vscode_launcher()
    new_window = bool(action.get("new_window", True))

    for index, raw in enumerate(paths):
        target = _resolve_path(raw)
        if not target.exists():
            raise ActionError(f"A pasta {target} não existe.")

        argv = [*launcher]
        if new_window:
            argv.append("-n")
        argv.append(str(target))
        try:
            # Sem creationflags e sem startupinfo de propósito: ver o docstring
            # do _vscode_launcher. O Code.exe não abre console mesmo assim.
            subprocess.Popen(argv, env=env, close_fds=True)
        except OSError as exc:
            raise ActionError(f"Não consegui abrir o VS Code: {exc}") from exc

        log.info("VS Code aberto em %s", target)
        # O CLI se atropela quando duas janelas sobem no mesmo instante.
        if index < len(paths) - 1:
            time.sleep(0.8)
    return None


@handler("batch")
def _batch(action: dict[str, Any]) -> str | None:
    """Roda um .bat/.cmd — a ideia original de deixar a lógica pesada num script."""
    raw = action.get("path")
    if not raw:
        raise ActionError("batch: falta a chave 'path'.")
    script = _resolve_path(raw)
    if not script.exists():
        raise ActionError(f"Não achei o script {script}.")

    args = [str(a) for a in (action.get("args") or [])]
    argv = [str(script), *args]
    cwd = _resolve_path(action["cwd"]) if action.get("cwd") else script.parent
    # Alguns CLIs (o do VS Code, por exemplo) não funcionam sem um console de
    # verdade. `console: true` no YAML libera isso, ao custo de piscar um
    # terminal preto na tela.
    console = bool(action.get("console", False))

    if action.get("wait"):
        timeout = float(action.get("timeout", 60))
        try:
            result = subprocess.run(
                argv, cwd=str(cwd), creationflags=0 if console else _NO_WINDOW,
                timeout=timeout, capture_output=True, text=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise ActionError(f"O script {script.name} passou de {timeout:.0f} segundos.") from exc
        if result.returncode != 0:
            log.error("%s saiu com código %d: %s", script.name, result.returncode, result.stderr.strip())
            raise ActionError(f"O script {script.name} falhou.")
    else:
        _spawn(argv, cwd=cwd, console=console)
    return None


@handler("shell")
def _shell(action: dict[str, Any]) -> str | None:
    """Comando arbitrário. Prefira uma lista em 'command' — evita problemas de aspas."""
    command = action.get("command")
    if not command:
        raise ActionError("shell: falta a chave 'command'.")
    cwd = _resolve_path(action["cwd"]) if action.get("cwd") else None

    if isinstance(command, list):
        argv = [str(c) for c in command]
    else:
        argv = ["cmd", "/c", str(command)]
    console = bool(action.get("console", False))

    if action.get("wait"):
        timeout = float(action.get("timeout", 60))
        try:
            result = subprocess.run(
                argv, cwd=str(cwd) if cwd else None, creationflags=0 if console else _NO_WINDOW,
                timeout=timeout, capture_output=True, text=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise ActionError("O comando demorou demais.") from exc
        if result.returncode != 0:
            raise ActionError(f"O comando falhou: {result.stderr.strip()[:120]}")
    else:
        _spawn(argv, cwd=cwd, console=console)
    return None


@handler("open")
def _open(action: dict[str, Any]) -> str | None:
    """Abre URL, arquivo, pasta ou aplicativo."""
    target = action.get("target")
    if not target:
        raise ActionError("open: falta a chave 'target'.")
    target = os.path.expandvars(str(target))

    if target.lower().startswith(("http://", "https://")):
        _open_web_url(target)
        return None
    if "://" in target:
        event("open", target)
        try:
            os.startfile(target)  # noqa: S606 - abrir URL é a intenção
        except OSError as exc:
            raise ActionError(f"Não consegui abrir {target}: {exc}") from exc
        return None

    path = _resolve_path(target)
    if path.exists():
        event("open", str(path))
        try:
            os.startfile(str(path))  # noqa: S606
        except OSError as exc:
            raise ActionError(f"Não consegui abrir {path}: {exc}") from exc
        return None

    # Nome de app solto ("notepad", "spotify"): deixa o shell resolver.
    _spawn(["cmd", "/c", "start", "", target])
    return None


@handler("media")
def _media(action: dict[str, Any]) -> str | None:
    """Teclas de mídia e volume."""
    op = str(action.get("op", "")).lower()
    key = _VK.get(op)
    if key is None:
        raise ActionError(f"media: 'op' inválido '{op}'. Use: {', '.join(_VK)}.")

    steps = int(action.get("steps", 5 if op.startswith("volume") else 1))
    for _ in range(max(1, steps)):
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, 2, 0)  # 2 = KEYEVENTF_KEYUP
        time.sleep(0.01)
    return None


@handler("system")
def _system(action: dict[str, Any]) -> str | None:
    """Bloquear, suspender, desligar, reiniciar."""
    op = str(action.get("op", "")).lower()
    delay = int(action.get("delay", 15))

    if op == "lock":
        _spawn(["rundll32.exe", "user32.dll,LockWorkStation"])
    elif op == "sleep":
        _spawn(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
    elif op == "shutdown":
        _spawn(["shutdown", "/s", "/t", str(delay), "/c", "Desligando pelo Jarvix"])
    elif op == "restart":
        _spawn(["shutdown", "/r", "/t", str(delay), "/c", "Reiniciando pelo Jarvix"])
    elif op == "cancel":
        _spawn(["shutdown", "/a"])
    else:
        raise ActionError(f"system: 'op' inválido '{op}'. Use lock, sleep, shutdown, restart ou cancel.")
    return None


@handler("say")
def _say(action: dict[str, Any]) -> str | None:
    text = action.get("text")
    if not text:
        raise ActionError("say: falta a chave 'text'.")
    return str(text)


@handler("builtin")
def _builtin(action: dict[str, Any]) -> str | None:
    op = str(action.get("op", "")).lower()
    now = datetime.now()

    if op == "time":
        hour, minute = now.hour, now.minute
        if minute == 0:
            return f"São {hour} horas em ponto."
        return f"São {hour} horas e {minute} minutos."

    if op == "date":
        return (
            f"Hoje é {_WEEKDAYS[now.weekday()]}, "
            f"{now.day} de {_MONTHS[now.month - 1]} de {now.year}."
        )

    if op == "xampp_status":
        apache = "ligado" if is_running("httpd.exe") else "desligado"
        mysql = "ligado" if is_running("mysqld.exe") else "desligado"
        return f"Apache está {apache} e o MySQL está {mysql}."

    raise ActionError(f"builtin: 'op' inválido '{op}'. Use time, date ou xampp_status.")


@handler("web")
def _web(action: dict[str, Any]) -> str | None:
    """Abre um site pelo nome ou pesquisa no Google, no navegador padrão.

    op: open   query: "{alvo}"   sites: {apelido: url}   (apelidos opcionais)
    op: search query: "{termo}"
    """
    from . import web

    op = str(action.get("op", "open")).lower()
    query = str(action.get("query", "")).strip()
    if not query:
        raise ActionError("Não entendi o que era para abrir.")

    spoken: str | None = None
    if op == "open":
        # Só abre se o nome for de um site de verdade; procurar coisas é com
        # "pesquisar". Por isso o "Abrindo..." é dito aqui, depois de achar o
        # site, e não no 'reply' do YAML (que falaria antes da verificação).
        aliases = action.get("sites") or {}
        if not isinstance(aliases, dict):
            raise ActionError("web: 'sites' precisa ser um bloco apelido: url.")
        try:
            site = web.find_site(query, {str(k): str(v) for k, v in aliases.items()})
        except web.SiteLookupError as exc:
            raise ActionError("Os buscadores não responderam, então não sei se esse site existe.") from exc
        if site.url is None:
            return f"Não achei um site chamado {site.name}. Para procurar, diga: pesquisar {site.name}."
        url, spoken = site.url, f"Abrindo {site.name}."
    elif op == "search":
        url = web.search_url(query)
    else:
        raise ActionError(f"web: 'op' inválido '{op}'. Use open ou search.")

    log.info("web %s %r -> %s", op, query, url)
    _open_web_url(url)
    return spoken


def _open_web_url(url: str, *, music: bool = False) -> None:
    from .browser_tabs import BrowserTabError, browser_tabs

    event("open", url)
    try:
        browser_tabs.open(url, music=music)
    except BrowserTabError as exc:
        raise ActionError(str(exc)) from exc
    except OSError as exc:
        raise ActionError(f"Não consegui abrir o navegador: {exc}") from exc


@handler("browser")
def _browser(action: dict[str, Any]) -> str | None:
    """Abre páginas e vídeos no navegador padrão.

    op: open           url: "https://..."      abre a página
    op: youtube_play   query: "{termo}"        abre o primeiro vídeo da busca
    op: youtube_first                          abre o primeiro vídeo da página aberta pelo Jarvix
    op: close                                  fecha as abas abertas pelo Jarvix
    """
    from .browser import BrowserError, browser, clean_youtube_query
    from .browser_tabs import BrowserTabError, browser_tabs

    op = str(action.get("op", "")).lower()
    spoken = None
    music = op in ("youtube_play", "youtube_first")
    try:
        if op == "close":
            browser.close()
            closed = browser_tabs.close_opened()
            if closed == 0:
                return "Não encontrei abas abertas pelo Jarvix."
            return "Fechei a aba do Jarvix." if closed == 1 else f"Fechei {closed} abas do Jarvix."
        elif op == "open":
            url = str(action.get("url", "")).strip()
            if "://" not in url:
                raise ActionError("browser open: falta 'url' com https://.")
        elif music:
            query = clean_youtube_query(str(action.get("query", ""))) if op == "youtube_play" else ""
            if query:
                url, title = browser.youtube_search(query)
            else:
                url, title = browser.youtube_first_video()
            spoken = f"Tocando {title}." if title else "Abrindo o primeiro vídeo."
        else:
            raise ActionError(f"browser: 'op' inválido '{op}'. Use open, youtube_play, youtube_first ou close.")
    except (BrowserError, BrowserTabError) as exc:
        raise ActionError(str(exc)) from exc

    _open_web_url(url, music=music)
    browser.remember_page(url)
    if music:
        from comtypes import COMError

        from . import spotify

        try:
            spotify.pause_started_track()
        except (COMError, OSError) as exc:
            log.warning("Não consegui pausar a faixa anterior do Spotify: %s", exc)
    return spoken


@handler("spotify")
def _spotify(action: dict[str, Any]) -> str:
    from comtypes import COMError

    from . import spotify
    from .browser_tabs import BrowserTabError, browser_tabs

    query = str(action.get("query", "")).strip()
    if not query:
        raise ActionError("Diga o nome da música que você quer ouvir no Spotify.")
    try:
        title = spotify.play(query)
    except spotify.SpotifyError as exc:
        raise ActionError(str(exc)) from exc
    except (COMError, OSError) as exc:
        raise ActionError("Não consegui controlar o aplicativo do Spotify.") from exc
    try:
        browser_tabs.close_opened(music_only=True)
    except BrowserTabError as exc:
        log.warning("Não consegui fechar a aba de música do YouTube: %s", exc)
    return f"Tocando {title} no Spotify."


_WEATHER_DAYS = {"today", "tomorrow", "now"}
_WEATHER_FOCUS = {"full", "rain", "temp"}


@handler("weather")
def _weather(action: dict[str, Any]) -> str | None:
    """Previsão do tempo (Climatempo + BeautifulSoup).

    day:   today | tomorrow | now        (padrão today)
    focus: full | rain | temp            (padrão full; ignorado em 'now')
    city:  "{cidade}" ou vazio           (vazio = weather.default_city)
    """
    from . import weather
    from .text import tokens

    day = str(action.get("day", "today")).lower()
    focus = str(action.get("focus", "full")).lower()
    if day not in _WEATHER_DAYS:
        raise ActionError(f"weather: 'day' inválido '{day}'. Use today, tomorrow ou now.")
    if focus not in _WEATHER_FOCUS:
        raise ActionError(f"weather: 'focus' inválido '{focus}'. Use full, rain ou temp.")

    # A lacuna da cidade às vezes traz o dia junto: "previsao do tempo para
    # amanha em curitiba" -> cidade="amanha em curitiba".
    words = tokens(str(action.get("city", "")))
    if "amanha" in words and day == "today":
        day = "tomorrow"
    words = [w for w in words if w not in {"hoje", "amanha", "agora"}]
    while words and words[0] in {"em", "de", "do", "da", "no", "na", "para", "pra"}:
        words.pop(0)
    city_name = " ".join(words) or weather.default_city()
    if not city_name:
        raise ActionError("Diga a cidade ou configure weather.default_city no settings.yaml.")

    try:
        city = weather.find_city(city_name)
        if day == "now":
            return weather.describe_now(weather.now(city))
        return weather.describe_day(weather.forecast(city, day), day, focus)
    except weather.WeatherError as exc:
        raise ActionError(str(exc)) from exc


def known_types() -> list[str]:
    return sorted(_HANDLERS)
