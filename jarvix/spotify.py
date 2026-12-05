"""Busca e reprodução pelo aplicativo do Spotify para Windows."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from urllib.parse import quote, unquote_plus, urlsplit

from comtypes import COMError, GUID, IUnknown

from .text import normalize
from .win_ui import ui_automation

_SEARCH_GRIDS = {"search results", "resultados da busca", "resultados da pesquisa"}
_SEARCH_TITLES = ("busque", "buscar", "pesquisar", "resultados para", "search", "search for", "search results for")
_SEARCH_FIELDS = {"o que voce quer ouvir", "what do you want to play", "search", "buscar", "pesquisar"}
_PLAY = {"play", "tocar", "reproduzir"}
_PAUSE = {"pause", "pausar", "pausa"}
_started_track: str | None = None


class SpotifyError(Exception):
    """Mensagem sobre o Spotify que pode ser falada."""


@dataclass(frozen=True)
class _Track:
    id: str
    title: str
    artists: list[str]
    button: object
    playing: bool

    def matches(self, query: str) -> bool:
        query_words = set(normalize(query).split()) - {"a", "da", "de", "do", "por", "by"}
        track_words = set(normalize(" ".join((self.title, *self.artists))).split())
        return bool(query_words) and query_words <= track_words


def _is_spotify(pid: int) -> bool:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        path = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(path))
        return bool(kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))) and (
            os.path.basename(path.value).lower() == "spotify.exe"
        )
    finally:
        kernel.CloseHandle(handle)


def _matches_title(title: str, query: str) -> bool:
    heading = normalize(unquote_plus(title.rsplit(" | ", 1)[0]))
    return any(heading == f"{prefix} {normalize(query)}" for prefix in _SEARCH_TITLES)


def _matches_search(api, uia, document, query: str) -> bool:
    if _matches_title(document.CurrentName, query):
        return True
    for role in ("combobox", "searchbox"):
        for field in _elements(api, uia, document, api.UIA_AriaRolePropertyId, role):
            if normalize(field.CurrentName) in _SEARCH_FIELDS:
                value = field.GetCurrentPropertyValue(api.UIA_ValueValuePropertyId)
                if isinstance(value, str) and normalize(unquote_plus(value)) == normalize(query):
                    return True
    return False


def _renderers(hwnd: int) -> list[int]:
    user = ctypes.windll.user32
    renderers = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(child, _):
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(child, name, len(name))
        if name.value == "Chrome_RenderWidgetHostHWND" and user.IsWindowVisible(child):
            renderers.append(child)
        return True

    user.EnumChildWindows(hwnd, visit, 0)
    return renderers


def _renderer_document(api, uia, hwnd: int, condition):
    element = uia.ElementFromHandle(hwnd)
    document = element.FindFirst(api.TreeScope_Subtree, condition)
    if document:
        return document
    # Alguns renderizadores CEF só habilitam a árvore depois de uma consulta MSAA.
    accessible = ctypes.POINTER(IUnknown)()
    iid_accessible = GUID("{618736E0-3C3D-11CF-810C-00AA00389B71}")
    get_object = ctypes.windll.oleacc.AccessibleObjectFromWindow
    get_object.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(type(accessible)))
    if get_object(hwnd, 0xFFFFFFFC, ctypes.byref(iid_accessible), ctypes.byref(accessible)) == 0:  # OBJID_CLIENT
        return uia.ElementFromHandle(hwnd).FindFirst(api.TreeScope_Subtree, condition)
    return None


def _document(api, uia, *, query: str | None = None):
    frames = uia.CreatePropertyCondition(api.UIA_ClassNamePropertyId, "Chrome_WidgetWin_1")
    documents = uia.CreatePropertyCondition(api.UIA_ControlTypePropertyId, api.UIA_DocumentControlTypeId)
    windows = uia.GetRootElement().FindAll(api.TreeScope_Children, frames)
    for index in range(windows.Length):
        window = windows.GetElement(index)
        if not _is_spotify(window.CurrentProcessId):
            continue
        document = window.FindFirst(api.TreeScope_Descendants, documents)
        if document and (query is None or _matches_search(api, uia, document, query)):
            return document
        for hwnd in _renderers(window.CurrentNativeWindowHandle):
            document = _renderer_document(api, uia, hwnd, documents)
            if document and (query is None or _matches_search(api, uia, document, query)):
                return document
    return None


def _elements(api, uia, node, prop, value):
    condition = uia.CreatePropertyCondition(prop, value)
    found = node.FindAll(api.TreeScope_Descendants, condition)
    for i in range(found.Length):
        yield found.GetElement(i)


def _track_control(api, uia, document, wanted_id: str | None = None) -> _Track | None:
    for grid in _elements(api, uia, document, api.UIA_AriaRolePropertyId, "grid"):
        if normalize(grid.CurrentName) not in _SEARCH_GRIDS:
            continue
        for row in _elements(api, uia, grid, api.UIA_AriaRolePropertyId, "row"):
            track_id, title, artists = "", "", []
            for link in _elements(api, uia, row, api.UIA_ControlTypePropertyId, api.UIA_HyperlinkControlTypeId):
                url = urlsplit(str(link.GetCurrentPropertyValue(api.UIA_ValueValuePropertyId)))
                resource = url.path.rstrip("/").split("/")[-2:]
                if url.hostname not in {"open.spotify.com", "xpui.app.spotify.com"} or len(resource) != 2:
                    continue
                if resource[0] == "track" and not track_id:
                    track_id, title = resource[1], link.CurrentName.strip()
                elif resource[0] == "artist":
                    artists.append(link.CurrentName)
            if not track_id or (wanted_id is not None and track_id != wanted_id):
                continue
            title_words = normalize(title)
            for button in _elements(api, uia, row, api.UIA_ControlTypePropertyId, api.UIA_ButtonControlTypeId):
                name = normalize(button.CurrentName)
                verb = name.removesuffix(f" {title_words}")
                if verb in _PLAY or verb in _PAUSE:
                    return _Track(track_id, title, artists, button, verb in _PAUSE)
    return None


def _invoke(api, button) -> None:
    button.GetCurrentPattern(api.UIA_InvokePatternId).QueryInterface(api.IUIAutomationInvokePattern).Invoke()


def _wait_playing(api, uia, query: str, track_id: str) -> None:
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        try:
            document = _document(api, uia, query=query)
            track = _track_control(api, uia, document, track_id) if document else None
            if track and track.playing:
                return
        except (COMError, ValueError):
            pass  # O botão da faixa muda enquanto a reprodução é iniciada.
        time.sleep(0.15)
    raise SpotifyError("Encontrei a faixa, mas o Spotify não confirmou o início da reprodução.")


def play(query: str) -> str:
    global _started_track

    with ui_automation() as (api, uia):
        previous_track = None
        try:
            previous_page = _document(api, uia)
            if previous_page and not _matches_search(api, uia, previous_page, query):
                previous_track = _track_control(api, uia, previous_page)
        except (COMError, ValueError):
            pass  # O aplicativo pode ainda estar abrindo ou recarregando.
        try:
            os.startfile(f"spotify:search:{quote(query, safe='')}")
        except OSError as exc:
            raise SpotifyError("Não consegui abrir o aplicativo do Spotify para Windows.") from exc

        page_loaded = False
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                document = _document(api, uia, query=query)
                if document:
                    page_loaded = True
                    track = _track_control(api, uia, document)
                    if track and (previous_track is None or track.id != previous_track.id or track.matches(query)):
                        break
            except (COMError, ValueError):
                pass  # O Spotify pode recriar os controles enquanto carrega a página.
            time.sleep(0.15)
        else:
            if page_loaded:
                raise SpotifyError(f"Não encontrei uma faixa para {query} no Spotify.")
            raise SpotifyError("O Spotify abriu, mas não consegui ler os resultados da busca.")

        if not track.playing:
            try:
                _invoke(api, track.button)
            except COMError as exc:
                raise SpotifyError("Encontrei a faixa, mas não consegui iniciar a reprodução no Spotify.") from exc
            _wait_playing(api, uia, query, track.id)
        _started_track = track.id
        return track.title


def pause_started_track() -> None:
    global _started_track

    if _started_track is None:
        return
    with ui_automation() as (api, uia):
        document = _document(api, uia)
        track = _track_control(api, uia, document, _started_track) if document else None
        if track and track.playing:
            _invoke(api, track.button)
    _started_track = None
