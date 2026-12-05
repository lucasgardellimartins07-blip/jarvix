"""Acompanha abas abertas pelo Jarvix em navegadores Chromium no Windows."""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from urllib.parse import parse_qsl, unquote, urlsplit

from comtypes import COMError

from .win_ui import ui_automation

log = logging.getLogger(__name__)


class BrowserTabError(Exception):
    """Falha ao controlar uma aba já aberta pelo Jarvix."""


def _same_page(address: str, url: str) -> bool:
    expected = urlsplit(url)
    current = urlsplit(address if "://" in address else f"{expected.scheme}://{address}")
    if not current.hostname or not expected.hostname:
        return False
    if current.hostname.removeprefix("www.") != expected.hostname.removeprefix("www."):
        return False
    if current.port != expected.port or unquote(current.path).rstrip("/") != unquote(expected.path).rstrip("/"):
        return False
    current_query = set(parse_qsl(current.query))
    expected_query = set(parse_qsl(expected.query))
    if current.hostname.removeprefix("www.") == "youtube.com" and expected.path == "/watch":
        expected_query = {pair for pair in expected_query if pair[0] == "v"}
    return expected_query <= current_query


class _ChromiumTabs:
    def __init__(self, api, uia) -> None:
        self.api = api
        self.uia = uia
        self.user32 = ctypes.windll.user32
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def _find_class(self, parent, name: str, scope):
        condition = self.uia.CreatePropertyCondition(self.api.UIA_ClassNamePropertyId, name)
        return parent.FindFirst(scope, condition)

    def tabs(self) -> dict[tuple[int, ...], tuple]:
        api = self.api
        window_class = self.uia.CreatePropertyCondition(api.UIA_ClassNamePropertyId, "Chrome_WidgetWin_1")
        tab_type = self.uia.CreatePropertyCondition(api.UIA_ControlTypePropertyId, api.UIA_TabItemControlTypeId)
        windows = self.uia.GetRootElement().FindAll(api.TreeScope_Children, window_class)
        result = {}
        for index in range(windows.Length):
            try:
                window = windows.GetElement(index)
                strip = self._find_class(window, "TabContainer", api.TreeScope_Descendants)
                if strip:
                    pid = window.CurrentProcessId
                    tabs = strip.FindAll(api.TreeScope_Descendants, tab_type)
                    for item in range(tabs.Length):
                        tab = tabs.GetElement(item)
                        result[(pid, *tab.GetRuntimeId())] = (window, tab)
            except COMError:
                # A janela pode ter sido fechada durante a enumeração.
                continue
        return result

    def _address(self, window):
        bar = self._find_class(window, "OmniboxViewViews", self.api.TreeScope_Descendants)
        if not bar:
            raise BrowserTabError("Não consegui acessar a barra de endereço dessa aba.")
        value = bar.GetCurrentPattern(self.api.UIA_ValuePatternId).QueryInterface(self.api.IUIAutomationValuePattern)
        return bar, value

    def new_tab(self, previous: set[tuple[int, ...]], url: str) -> tuple[int, ...] | None:
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            for ident, (window, tab) in self.tabs().items():
                if ident in previous:
                    continue
                try:
                    if tab.GetCurrentPropertyValue(self.api.UIA_SelectionItemIsSelectedPropertyId):
                        _, address = self._address(window)
                        if _same_page(address.CurrentValue, url):
                            return ident
                except (BrowserTabError, COMError, ValueError):
                    continue
            time.sleep(0.05)
        return None

    def _select(self, tab) -> None:
        pattern = tab.GetCurrentPattern(self.api.UIA_SelectionItemPatternId)
        pattern.QueryInterface(self.api.IUIAutomationSelectionItemPattern).Select()

    def navigate(self, window, tab, url: str) -> None:
        hwnd = window.CurrentNativeWindowHandle
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        self.user32.SetForegroundWindow(hwnd)
        self._select(tab)
        bar, address = self._address(window)
        bar.SetFocus()
        if hwnd != self.user32.GetForegroundWindow() or not bar.CurrentHasKeyboardFocus:
            raise BrowserTabError("Não consegui ativar a aba da música. Traga o navegador para frente e tente de novo.")
        address.SetValue(url)
        if (
            hwnd != self.user32.GetForegroundWindow()
            or not bar.CurrentHasKeyboardFocus
            or not tab.GetCurrentPropertyValue(self.api.UIA_SelectionItemIsSelectedPropertyId)
            or address.CurrentValue != url
        ):
            raise BrowserTabError("A aba da música mudou durante o comando.")
        if not self.user32.PostMessageW(hwnd, 0x0100, 0x0D, 0x001C0001):  # WM_KEYDOWN, Enter
            raise BrowserTabError("Não consegui abrir a música nessa aba.")
        self.user32.PostMessageW(hwnd, 0x0101, 0x0D, 0xC01C0001)  # WM_KEYUP, Enter

    def close_tab(self, tab) -> bool:
        api = self.api
        button = self._find_class(tab, "TabCloseButton", api.TreeScope_Children)
        if not button:
            self._select(tab)
            button = self._find_class(tab, "TabCloseButton", api.TreeScope_Children)
        if not button:
            return False
        button.GetCurrentPattern(api.UIA_InvokePatternId).QueryInterface(api.IUIAutomationInvokePattern).Invoke()
        return True


@contextmanager
def _controls():
    with ui_automation() as (api, uia):
        yield _ChromiumTabs(api, uia)


class BrowserTabs:
    def __init__(self) -> None:
        self._opened: set[tuple[int, ...]] = set()
        self._music: tuple[int, ...] | None = None
        self._lock = threading.Lock()

    def open(self, url: str, *, music: bool = False) -> None:
        with self._lock:
            launched = False
            try:
                with _controls() as controls:
                    current = controls.tabs()
                    if music and self._music in current:
                        controls.navigate(*current[self._music], url)
                        return

                    os.startfile(url)
                    launched = True
                    new = controls.new_tab(set(current), url)
                    if new is not None:
                        self._opened.add(new)
                        if music:
                            self._music = new
            except (COMError, ImportError) as exc:
                if music and self._music is not None and not launched:
                    raise BrowserTabError("Não consegui trocar a música na aba do navegador.") from exc
                if not launched:
                    os.startfile(url)
                log.debug("Controle de abas indisponível: %s", exc)

    def close_opened(self, *, music_only: bool = False) -> int:
        with self._lock:
            candidates = self._opened & {self._music} if music_only else self._opened.copy()
            if not candidates:
                return 0
            try:
                with _controls() as controls:
                    tabs = controls.tabs()
                    self._opened.intersection_update(tabs)
                    closed = 0
                    for ident in candidates & self._opened:
                        _, tab = tabs[ident]
                        if controls.close_tab(tab):
                            self._opened.remove(ident)
                            closed += 1
                    if self._music not in self._opened:
                        self._music = None
                    return closed
            except (COMError, ImportError) as exc:
                raise BrowserTabError("Não consegui fechar as abas do Jarvix.") from exc


browser_tabs = BrowserTabs()
