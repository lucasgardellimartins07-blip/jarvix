"""Tela de acompanhamento: o que o Whisper escreveu e o que o Jarvix fez.

    python -m jarvix --monitor        (ou dê dois cliques no jarvix_monitor.bat)

O resto do código chama `event(tipo, texto)` nos pontos importantes. Esses
eventos vão para o log normal (logs/jarvix.log) e, no modo --monitor, são os
ÚNICOS que aparecem no console, coloridos e em linguagem de gente. Avisos e
erros de qualquer parte continuam aparecendo.

Exemplo do que aparece:

    14:02:11  ouvi        "boa tarde pessoal"  (sem 'Jarvix', ignorado)
    ────────────────────────────────────────────────────────────
    14:02:15  ATIVOU      "Jarvix, abre o netflix"  ('jarvix', nota 100)
    14:02:16  VOCÊ DISSE  "abre o netflix"  (1.8s de fala, transcrito em 0.7s)
    14:02:16  COMANDO     abrir_site  (nota 100)  alvo="netflix"
    14:02:16  AÇÃO        web  op='open', query='netflix'
    14:02:17  ABRIU       https://www.netflix.com
    14:02:17  JARVIX      "Abrindo netflix."
"""

from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger("jarvix.monitor")

# tipo -> (rótulo, cor ANSI)
_KINDS: dict[str, tuple[str, str]] = {
    "idle": ("ouvi", "90"),           # cinza: conversa sem a palavra de ativação
    "wake": ("ATIVOU", "96"),         # ciano
    "heard": ("VOCÊ DISSE", "93"),    # amarelo: texto que vai para o casamento
    "match": ("COMANDO", "92"),       # verde
    "nomatch": ("SEM COMANDO", "91"),  # vermelho
    "action": ("AÇÃO", "94"),         # azul
    "open": ("ABRIU", "94"),
    "say": ("JARVIX", "95"),          # magenta: o que ele respondeu em voz
    "error": ("ERRO", "91"),
    "info": ("info", "37"),
}
_LABEL_WIDTH = max(len(label) for label, _ in _KINDS.values())
_SEPARATOR = "─" * 72


def event(kind: str, text: str) -> None:
    """Registra um passo importante. Barato: é só um log.info com marcação."""
    log.info(text, extra={"monitor_kind": kind})


class MonitorFormatter(logging.Formatter):
    def __init__(self, color: bool) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self.color = color

    def _paint(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def format(self, record: logging.LogRecord) -> str:
        when = self.formatTime(record, self.datefmt)
        kind = getattr(record, "monitor_kind", None)
        if kind is None:
            # Aviso/erro de outra parte do Jarvix.
            label, code = ("AVISO", "33") if record.levelno < logging.ERROR else ("ERRO", "91")
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + self.formatException(record.exc_info)
        else:
            label, code = _KINDS.get(kind, ("info", "37"))
            text = record.getMessage()

        line = f"{self._paint('90', when)}  {self._paint(code, label.ljust(_LABEL_WIDTH))}  {text}"
        if kind == "wake":
            # Separa visualmente cada vez que você chama o Jarvix.
            line = self._paint("90", _SEPARATOR) + "\n" + line
        return line


class MonitorFilter(logging.Filter):
    """Só eventos do monitor, mais avisos e erros de qualquer lugar."""

    def filter(self, record: logging.LogRecord) -> bool:
        return hasattr(record, "monitor_kind") or record.levelno >= logging.WARNING


def _enable_ansi() -> bool:
    """Liga as cores no console do Windows. False se não der (ex.: saída redirecionada)."""
    if not sys.stdout or not sys.stdout.isatty():
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def make_console_handler() -> logging.Handler:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(MonitorFormatter(color=_enable_ansi()))
    handler.addFilter(MonitorFilter())
    return handler


def quote(text: str) -> str:
    return f'"{text}"'
