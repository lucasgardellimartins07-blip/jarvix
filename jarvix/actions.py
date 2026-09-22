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
        result = fn(action)
        if result:
            spoken.append(result)
    return spoken


def _summarize(action: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in action.items() if k != "type")


# ---------------------------------------------------------------- utilidades


def _resolve_path(raw: str) -> Path:
    """Caminhos relativos são relativos à raiz do projeto."""
    path = Path(os.path.expandvars(str(raw))).expanduser()
    return path if path.is_absolute() else (ROOT / path)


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
    root = Path(action.get("root", XAMPP_ROOT))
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
        target = Path(os.path.expandvars(str(raw))).expanduser()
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

    if "://" in target:
        try:
            os.startfile(target)  # noqa: S606 - abrir URL é a intenção
        except OSError as exc:
            raise ActionError(f"Não consegui abrir {target}: {exc}") from exc
        return None

    path = Path(target).expanduser()
    if path.exists():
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


def known_types() -> list[str]:
    return sorted(_HANDLERS)
