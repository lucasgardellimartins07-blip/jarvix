"""Ícone na bandeja do sistema.

No Windows o pystray precisa da thread principal, então o assistente roda numa
thread separada e o ícone fica no comando aqui.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading

import pystray

from .assistant import Assistant
from .config import LOGS_DIR, app_version
from .icon import CARREGANDO as _LOADING
from .icon import ERRO as _ERROR
from .icon import OUVINDO as _LISTENING
from .icon import PAUSADO as _PAUSED
from .icon import make_image as _make_icon

log = logging.getLogger(__name__)


class Tray:
    def __init__(self, assistant: Assistant) -> None:
        self.assistant = assistant
        self._ready = False
        self.icon = pystray.Icon(
            "jarvix",
            _make_icon(_LOADING),
            "Jarvix — carregando...",
            menu=pystray.Menu(
                pystray.MenuItem(f"Jarvix {app_version()}", None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Pausar escuta",
                    self._toggle_pause,
                    checked=lambda _: self.assistant.paused,
                ),
                pystray.MenuItem("Recarregar comandos", self._reload),
                pystray.MenuItem("Configurar...", self._configure),
                pystray.MenuItem("Abrir log", self._open_log),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Sair", self._quit),
            ),
        )

    # -- itens do menu -------------------------------------------------

    def _toggle_pause(self) -> None:
        if self.assistant.paused:
            self.assistant.resume()
        else:
            self.assistant.pause()
        self._refresh()

    def _reload(self) -> None:
        try:
            self.assistant.reload_commands()
            self.icon.notify("Comandos recarregados.", "Jarvix")
        except Exception as exc:  # noqa: BLE001
            log.error("Falha ao recarregar comandos: %s", exc)
            self.icon.notify(f"Erro ao recarregar: {exc}", "Jarvix")

    def _open_log(self) -> None:
        path = LOGS_DIR / "jarvix.log"
        if path.exists():
            os.startfile(str(path))  # noqa: S606
        else:
            self.icon.notify("Ainda não há log.", "Jarvix")

    def _configure(self) -> None:
        """Abre o assistente de configuração numa janela própria."""
        from .setup_wizard import launch_in_console

        if not launch_in_console():
            self.icon.notify("Não consegui abrir a configuração; veja o log.", "Jarvix")

    def _quit(self) -> None:
        self.assistant.stop()
        self.icon.stop()

    # -- estado visual -------------------------------------------------

    def _refresh(self) -> None:
        if not self._ready:
            return
        paused = self.assistant.paused
        self.icon.icon = _make_icon(_PAUSED if paused else _LISTENING)
        self.icon.title = "Jarvix — pausado" if paused else "Jarvix — ouvindo"

    # -- execução ------------------------------------------------------

    def run(self) -> None:
        from .single_instance import watch_stop_request

        # "Encerrar o assistente" no assistente de configuração (ou o instalador).
        watch_stop_request(self._quit)
        worker = threading.Thread(target=self._worker, name="jarvix-assistant", daemon=True)
        worker.start()
        self.icon.run()
        self.assistant.stop()
        worker.join(timeout=5)

    def _worker(self) -> None:
        try:
            self.assistant.load()
            self._ready = True
            self._refresh()
            # Sem console, este aviso é a única confirmação de que os modelos
            # carregaram e ele já está ouvindo.
            with contextlib.suppress(Exception):
                self.icon.notify(
                    f"Pronto. Diga '{self.assistant.settings.activation.word}'.", "Jarvix"
                )
            self.assistant.run()
        except Exception as exc:  # noqa: BLE001
            log.exception("O assistente parou por causa de um erro.")
            try:
                self.icon.icon = _make_icon(_ERROR)
                self.icon.title = "Jarvix — erro (veja o log)"
                self.icon.notify(f"Jarvix parou: {exc}", "Jarvix")
            except Exception:  # noqa: BLE001
                pass
