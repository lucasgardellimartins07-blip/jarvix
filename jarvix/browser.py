"""Navegador controlado pelo Jarvix (Selenium + Chrome).

Diferente da ação `web`, que só manda o Windows abrir um link no navegador
padrão, aqui o Jarvix PILOTA uma janela do Chrome: busca, espera a página
carregar e clica, como uma pessoa faria. É o que permite "abre o primeiro
vídeo" depois de "abre o YouTube".

Perfil próprio
--------------
O Selenium não consegue assumir o Chrome que você já usa: o Chrome trava o
perfil enquanto está aberto. Por isso o Jarvix usa um perfil só dele, em
browser_profile/ na pasta do projeto. Na primeira vez a janela vem sem login;
entre na sua conta do YouTube (e do que mais quiser) nela uma vez, e ele
lembra nas próximas. Seus favoritos e senhas do Chrome normal não são tocados.

Uma janela só
-------------
A sessão é aberta no primeiro comando e reaproveitada nos seguintes. Se você
fechar a janela, o próximo comando abre outra.
"""

from __future__ import annotations

import logging
import threading

from .config import DATA_DIR, ROOT
from .monitor import event
from .text import normalize

log = logging.getLogger(__name__)

PROFILE_DIR = DATA_DIR / "browser_profile"
WAIT_S = 12

YOUTUBE_HOME = "https://www.youtube.com"
YOUTUBE_SEARCH = "https://www.youtube.com/results?search_query={q}"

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
        """A sessão do Chrome, abrindo uma se ainda não houver (ou se foi fechada)."""
        if self._alive():
            return self._driver

        from selenium import webdriver
        from selenium.common.exceptions import SessionNotCreatedException, WebDriverException

        options = webdriver.ChromeOptions()
        options.add_argument(f"--user-data-dir={PROFILE_DIR}")
        options.add_argument("--start-maximized")
        options.add_argument("--lang=pt-BR")
        # Sem a faixa "O Chrome está sendo controlado por software automatizado".
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        # A janela continua aberta se o Jarvix for encerrado.
        options.add_experimental_option("detach", True)

        event("info", "Abrindo o Chrome do Jarvix (alguns segundos na primeira vez)...")
        try:
            self._driver = webdriver.Chrome(options=options)
        except SessionNotCreatedException as exc:
            log.warning("Chrome: sessão não criada: %s", exc)
            raise BrowserError(
                "O Chrome do Jarvix já está aberto por outra sessão. Feche aquela janela e tente de novo."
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

    # ---------------------------------------------------------- comandos

    def open(self, url: str) -> None:
        with self._lock:
            driver = self.driver()
            driver.get(url)
            event("open", f"{url}  (Chrome do Jarvix)")

    def youtube_search_and_play(self, query: str) -> str:
        """Busca no YouTube e clica no primeiro vídeo. Devolve o título."""
        from urllib.parse import quote_plus

        with self._lock:
            driver = self.driver()
            driver.get(YOUTUBE_SEARCH.format(q=quote_plus(query)))
            event("open", f"busca do YouTube: {query}")
            return self._click_first_video(driver, empty_message="A busca do YouTube não trouxe nenhum vídeo.")

    def youtube_first_video(self) -> str:
        """Clica no primeiro vídeo da página do YouTube que está aberta. Devolve o título."""
        with self._lock:
            driver = self.driver()
            if "youtube.com" not in (driver.current_url or ""):
                driver.get(YOUTUBE_HOME)
                event("open", f"{YOUTUBE_HOME}  (Chrome do Jarvix)")
            return self._click_first_video(
                driver,
                empty_message=(
                    "A página do YouTube está sem vídeos. Entre na sua conta na janela do Jarvix "
                    "ou diga, por exemplo: toca Coldplay no YouTube."
                ),
            )

    # ---------------------------------------------------------- interno

    def _click_first_video(self, driver, empty_message: str) -> str:
        from selenium.common.exceptions import TimeoutException, WebDriverException
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        try:
            WebDriverWait(driver, WAIT_S).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, SEL_VIDEO_LINKS))
            )
        except TimeoutException as exc:
            raise BrowserError(empty_message) from exc

        links = driver.find_elements(By.CSS_SELECTOR, SEL_VIDEO_LINKS)
        first = next(
            (a for a in links if a.is_displayed() and "/watch" in (a.get_attribute("href") or "")),
            None,
        )
        if first is None:
            raise BrowserError(empty_message)

        title = (first.get_attribute("title") or first.text or "").strip()
        href = first.get_attribute("href")
        try:
            first.click()
            WebDriverWait(driver, WAIT_S).until(EC.url_contains("/watch"))
        except (TimeoutException, WebDriverException) as exc:
            # Algo na frente do link (pop-up, banner): navega direto para ele.
            log.info("Clique no vídeo falhou (%s); abrindo o link direto.", exc.__class__.__name__)
            driver.get(href)
        event("open", f"{driver.current_url}  ({title or 'sem título'})")
        return title


# Uma janela só para o Jarvix inteiro.
browser = Browser()
