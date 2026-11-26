"""Ponto de entrada do Jarvix.

    python -m jarvix                      # bandeja do sistema
    python -m jarvix --console --debug    # janela de console, mostra tudo que ouve
    python -m jarvix --monitor            # console limpo: o que ouviu e o que fez
    python -m jarvix --simulate "ativar modo trabalho"
    python -m jarvix --say "teste de voz"
    python -m jarvix --list-devices
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import logging.handlers
import sys

from .config import LOGS_DIR, ConfigError, load_commands, load_settings

log = logging.getLogger("jarvix")


def setup_logging(level: str, to_console: bool, monitor: bool = False) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers.clear()

    file_handler = logging.handlers.RotatingFileHandler(
        LOGS_DIR / "jarvix.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    root.addHandler(file_handler)

    # Com pythonw.exe não existe stdout — daí o teste.
    if to_console and sys.stdout is not None:
        # O console do Windows usa codepage 850/437 e estouraria em "ativação".
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
        if monitor:
            from .monitor import make_console_handler

            root.addHandler(make_console_handler())
        else:
            console = logging.StreamHandler(sys.stdout)
            console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
            root.addHandler(console)

    # Sem isto o --debug fica ilegível: o httpx/httpcore sozinhos despejam
    # dezenas de linhas por requisição ao HuggingFace.
    for noisy in (
        "httpx", "httpcore", "hpack", "huggingface_hub", "filelock", "asyncio",
        "speechbrain", "numba", "urllib3", "matplotlib",
        "torio", "torch", "PIL", "aiohttp", "edge_tts", "comtypes",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvix", description="Assistente de voz local.")
    parser.add_argument("--console", action="store_true", help="Roda no console, sem ícone na bandeja.")
    parser.add_argument("--debug", action="store_true", help="Log detalhado (mostra tudo que ouve).")
    parser.add_argument(
        "--monitor", action="store_true",
        help="Console limpo: mostra o que o Whisper escreveu, o comando escolhido e as ações.",
    )
    parser.add_argument("--simulate", metavar="TEXTO", help="Executa um comando sem usar o microfone.")
    parser.add_argument("--say", metavar="TEXTO", help="Só testa a voz do assistente.")
    parser.add_argument("--list-devices", action="store_true", help="Lista os microfones e sai.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list_devices:
        from .audio import default_input_device, list_input_devices

        default = default_input_device()
        print("Microfones disponíveis:\n")
        for index, name, channels, api in list_input_devices():
            mark = " (padrão)" if index == default else ""
            print(f"  [{index:>2}] {name} — {channels} canal(is), {api}{mark}")
        print("\nO Jarvix sempre ouve o padrão do Windows (Configurações > Som > Entrada).")
        return 0

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Erro no settings.yaml: {exc}", file=sys.stderr)
        return 2

    if args.monitor:
        args.console = True
    if args.monitor or args.debug:
        # Calibrando: mostra também o que ele ouviu sem a palavra de ativação.
        settings.behavior.log_ignored_speech = True
    # O monitor precisa de INFO: é nesse nível que os eventos dele saem.
    level = "DEBUG" if args.debug else ("INFO" if args.monitor else settings.behavior.log_level)
    setup_logging(level, to_console=args.console or bool(args.say or args.simulate), monitor=args.monitor)

    if args.say:
        from . import tts

        engine = tts.create(settings.tts)
        voice = settings.tts.piper_voice if settings.tts.engine == "piper" else (
            settings.tts.sapi_voice if settings.tts.engine == "sapi" else settings.tts.voice)
        log.info("Falando com o motor '%s' (voz '%s')...", settings.tts.engine, voice)
        engine.say(args.say)
        return 0

    try:
        commands = load_commands()
    except ConfigError as exc:
        log.error("Erro no commands.yaml: %s", exc)
        print(f"Erro no commands.yaml: {exc}", file=sys.stderr)
        return 2

    from .assistant import Assistant
    from .audio import AudioError

    try:
        assistant = Assistant(settings, commands)
    except AudioError as exc:
        log.error("Sem microfone utilizável: %s", exc)
        message = (f"O Jarvix não encontrou um microfone utilizável:\n\n{exc}\n\n"
                   "Conecte um microfone e escolha-o em Configurações > Som > Entrada.")
        if args.console or args.simulate:
            print(message, file=sys.stderr)
        else:
            ctypes.windll.user32.MessageBoxW(0, message, "Jarvix", 0x10)
        return 3

    if args.simulate:
        # Não precisa carregar o Whisper: o texto já veio pronto.
        assistant.simulate(args.simulate)
        return 0

    # Daqui em diante o processo toma conta do microfone. Duas instâncias
    # disputariam o áudio e responderiam ao mesmo comando duas vezes.
    from . import single_instance

    if not single_instance.acquire():
        message = (
            "O Jarvix já está rodando (veja o ícone perto do relógio).\n"
            "Para encerrar o que está aberto: clique no ícone e escolha 'Sair'."
        )
        log.info("Instância duplicada, encerrando.")
        if args.console:
            print(message)
        else:
            ctypes.windll.user32.MessageBoxW(0, message, "Jarvix", 0x40)
        return 0

    try:
        if args.console:
            from .monitor import event

            event("info", "Carregando modelos (Whisper, VAD)... isso leva alguns segundos.")
            assistant.load()
            event("info", f"Pronto. Diga '{settings.activation.word}'. Ctrl+C para sair.")
            single_instance.watch_stop_request(assistant.stop)
            assistant.run()
        else:
            from .tray import Tray

            Tray(assistant).run()
    except KeyboardInterrupt:
        log.info("Interrompido pelo teclado.")
        assistant.stop()
    except Exception as exc:  # noqa: BLE001
        log.exception("Jarvix parou por causa de um erro.")
        print(f"Jarvix parou: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
