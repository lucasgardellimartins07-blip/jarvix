"""Localiza vídeos do YouTube em segundo plano para abrir no navegador padrão."""

from __future__ import annotations

import atexit
import logging
import threading
from urllib.parse import quote_plus, urlsplit

from .config import DATA_DIR
from .monitor import event
from .text import normalize

log = logging.getLogger(__name__)

PROFILE_DIR = DATA_DIR / "browser_profile"
WAIT_S = 12

YOUTUBE_HOME = "https://www.youtube.com"
YOUTUBE_SEARCH = "https://www.youtube.com/results?search_query={q}"
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}

# Links de vídeo em qualquer página do YouTube: resultados de busca
# (ytd-video-renderer), página inicial e canais (ytd-rich-item-renderer).
# Anúncios ficam em ytd-ad-slot-renderer e não casam com isto.
SEL_VIDEO_LINKS = "ytd-video-renderer a#video-title, ytd-rich-item-renderer a#video-title-link"

# Sobras da fala em volta do que procurar: "toca coldplay NO YOUTUBE",
# "abre o primeiro VIDEO DE receita de bolo".
_YT_LEADING = {"o", "a", "um", "uma", "video", "videos", "de", "do", "da", "sobre", "no", "youtube"}
_YT_TRAILING = {"no", "do", "youtube", "por", "favor", "ai", "pra", "mim"}


class BrowserError(Exception):
    """Mensagem pronta para ser falada."""


def clean_youtube_query(query: str) -> str:
    words = normalize(query).split()
    while words and words[0] in _YT_LEADING:
        words.pop(0)
    while words and words[-1] in _YT_TRAILING:
        words.pop()
    return " ".join(words)


class Browser:
    def __init__(self) -> None:
        self._driver = None
        self._lock = threading.Lock()
        self._page_url = YOUTUBE_HOME

    # ------------------------------------------------------------ sessão

    def _alive(self) -> bool:
        if self._driver is None:
            return False
        try:
            self._driver.window_handles  # noqa: B018 - só testa se responde
            return True
        except Exception:  # noqa: BLE001 - janela fechada, driver morto etc.
            return False

    def driver(self):
        """Abre a sessão de busca em segundo plano quando for preciso."""
        if self._alive():
            return self._driver

        from selenium import webdriver
        from selenium.common.exceptions import SessionNotCreatedException, WebDriverException

        options = webdriver.ChromeOptions()
        options.add_argument(f"--user-data-dir={PROFILE_DIR}")
        options.add_argument("--headless")
        options.add_argument("--window-size=1366,768")
        options.add_argument("--mute-audio")
        options.add_argument("--autoplay-policy=user-gesture-required")
        options.add_argument("--lang=pt-BR")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])

        event("info", "Iniciando a busca do YouTube em segundo plano...")
        try:
            self._driver = webdriver.Chrome(options=options)
        except SessionNotCreatedException as exc:
            log.warning("Chrome: sessão não criada: %s", exc)
            raise BrowserError(
                "Não consegui iniciar a busca do YouTube. Se o Chrome da versão anterior do Jarvix "
                "estiver aberto, feche aquela janela e tente de novo."
            ) from exc
        except WebDriverException as exc:
            log.warning("Chrome: falha ao abrir: %s", exc)
            raise BrowserError("Não consegui abrir o Chrome.") from exc
        return self._driver

    def close(self) -> None:
        with self._lock:
            if self._driver is not None:
                try:
                    self._driver.quit()
                except Exception:  # noqa: BLE001
                    pass
            self._driver = None
            self._page_url = YOUTUBE_HOME

    # ---------------------------------------------------------- comandos

    def remember_page(self, url: str) -> None:
        with self._lock:
            self._page_url = url

    def youtube_search(self, query: str) -> tuple[str, str]:
        """Busca no YouTube e devolve o link e o título do primeiro vídeo."""
        with self._lock:
            driver = self.driver()
            url = YOUTUBE_SEARCH.format(q=quote_plus(query))
            driver.get(url)
            self._page_url = url
            return self._first_video_link(driver, empty_message="A busca do YouTube não trouxe nenhum vídeo.")

    def youtube_first_video(self) -> tuple[str, str]:
        """Devolve o primeiro vídeo da última página que o Jarvix abriu no YouTube."""
        with self._lock:
            driver = self.driver()
            url = self._page_url if urlsplit(self._page_url).hostname in YOUTUBE_HOSTS else YOUTUBE_HOME
            if driver.current_url != url:
                driver.get(url)
            return self._first_video_link(
                driver,
                empty_message=(
                    "Não encontrei vídeos nessa página do YouTube. Diga, por exemplo, toca Coldplay no YouTube."
                ),
            )

    # ---------------------------------------------------------- interno

    def _first_video_link(self, driver, empty_message: str) -> tuple[str, str]:
        from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait

        def first_visible_video(driver) -> tuple[str, str] | None:
            for link in driver.find_elements(By.CSS_SELECTOR, SEL_VIDEO_LINKS):
                href = link.get_attribute("href") or ""
                url = urlsplit(href)
                if url.scheme != "https" or url.hostname not in YOUTUBE_HOSTS or url.path != "/watch":
                    continue
                if link.is_displayed():
                    title = (link.get_attribute("title") or link.text or "").strip()
                    return href, title
            return None

        try:
            wait = WebDriverWait(driver, WAIT_S, ignored_exceptions=(StaleElementReferenceException,))
            return wait.until(first_visible_video)
        except TimeoutException as exc:
            raise BrowserError(empty_message) from exc


browser = Browser()
atexit.register(browser.close)
