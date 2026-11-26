"""Detecção da palavra de ativação (configurável em `activation:`; padrão "Atlas").

O nome do software (assistant.name, "Jarvix") e a palavra que o acorda são
coisas separadas: cada usuário pode escolher a própria palavra, sem mexer no
código. Tudo é determinístico (normalização + comparação de tokens), sem
modelo extra:

  * a fala é normalizada conforme `case_sensitive` e `normalize_accents`;
  * modo exato (padrão, `fuzzy_matching: false`): a palavra ou um alias tem de
    aparecer como token(s) inteiro(s). Aceita a palavra partida em dois tokens
    pelo Whisper ("at las" = "atlas"), nunca um pedaço de outra palavra;
  * modo aproximado (`fuzzy_matching: true`): nota de similaridade (rapidfuzz)
    >= `fuzzy_threshold`, comparando token a token (nunca `partial_ratio` na
    frase inteira, que acharia a palavra dentro de qualquer frase longa);
  * posição (`max_position`): a palavra tem de estar entre as primeiras da
    fala (depois de "ei", "oi"...). "Atlas, abre o YouTube" ativa; "comprei um
    atlas de geografia" não. -1 = em qualquer posição (comportamento antigo).

O que vem depois da palavra é o comando ("Atlas, que horas são?"). Se não vier
nada, o assistente pergunta "Pois não?" e espera o comando (duas etapas).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .config import ActivationSettings, Settings
from .textfold import ascii_fold

log = logging.getLogger(__name__)

# Palavras curtas demais casariam com meio dicionário no modo aproximado.
_MIN_CANDIDATE_LEN = 4
# Chamamentos e cumprimentos antes do nome que não contam como posição
# ("Ei, Atlas", "Bom dia, Atlas", "Por favor, Atlas"). Sem "o"/"e"/"um":
# "o atlas de geografia" e "comprei um atlas" não podem virar ativação.
_LEADING = frozenset({"ei", "hey", "oi", "ok", "okay", "alo", "ola", "por", "favor", "bom", "boa", "dia",
                      "tarde", "noite"})
_WORD = re.compile(r"\w+", re.UNICODE)
# Logo antes da palavra, estes indicam que ela é SUBSTANTIVO, não chamado:
# "o atlas está na estante", "comprei um atlas", "meu atlas". Medido: "O Atlas
# está na estante da sala" ativava (conjunto dev do Atlas).
_DETERMINERS = frozenset({"o", "a", "os", "as", "um", "uma", "uns", "umas", "esse", "essa", "este", "esta",
                          "aquele", "aquela", "isso", "meu", "minha", "seu", "sua", "teu", "tua", "nosso",
                          "nossa", "do", "da", "dos", "das", "no", "na", "nos", "nas", "pelo", "pela", "ao",
                          "num", "numa", "dum", "duma", "de", "em", "pro", "pra", "com", "sem", "sobre"})


@dataclass
class WakeMatch:
    score: float
    matched: str
    """O que veio depois da palavra de ativação — permite dizer tudo de uma vez:
    "Atlas, abre o navegador". Vazio se o usuário só chamou o nome."""
    remainder: str


def normalize_tokens(text: str, case_sensitive: bool = False, strip_accents: bool = True) -> list[str]:
    """Tokens para comparar a palavra de ativação (só letras e dígitos)."""
    if strip_accents:
        text = ascii_fold(text)
    if not case_sensitive:
        text = text.lower()
    return [t for t in _WORD.findall(text) if t != "_"]


class WakeWordDetector:
    def __init__(self, activation: ActivationSettings, allow_inline_command: bool = True) -> None:
        self.settings = activation
        self.allow_inline = allow_inline_command
        self._norm = lambda s: normalize_tokens(s, activation.case_sensitive, activation.normalize_accents)
        patterns = [activation.word, *(activation.aliases or [])]
        self.patterns: list[list[str]] = []
        for raw in patterns:
            toks = self._norm(str(raw))
            if toks and toks not in self.patterns:
                self.patterns.append(toks)
        if not self.patterns:
            raise ValueError("activation.word está vazio.")
        log.debug("Palavra de ativação: %s (exato=%s, posição máx=%s)", self.patterns,
                  not activation.fuzzy_matching, activation.max_position)

    @classmethod
    def from_settings(cls, settings: Settings) -> WakeWordDetector:
        return cls(settings.activation, settings.wake.allow_inline_command)

    @property
    def word(self) -> str:
        return self.settings.word

    def _start_index(self, words: list[str]) -> int:
        lowered = [w.lower() for w in words]
        i = 0
        while i < len(lowered) and lowered[i] in _LEADING:
            i += 1
        return i

    def detect(self, text: str) -> WakeMatch | None:
        words = self._norm(text)
        if not words:
            return None
        start = self._start_index(words)
        max_pos = self.settings.max_position
        last = len(words) - 1 if max_pos is None or max_pos < 0 else min(len(words) - 1, start + max_pos)

        best: tuple[float, int, int, str] | None = None  # (nota, índice, tamanho, candidato)
        for index in range(0, last + 1):
            if index > 0 and words[index - 1].lower() in _DETERMINERS and max_pos is not None and max_pos >= 0:
                continue  # "o atlas", "um atlas": substantivo, não chamado
            for pattern in self.patterns:
                for span, candidate in self._candidates(words, index, pattern):
                    score = self._score(candidate, " ".join(pattern))
                    if score is not None and (best is None or score > best[0]):
                        best = (score, index, span, candidate)
            if best and best[0] >= 100:
                break  # exato e o mais cedo possível
        if best is None:
            return None
        score, index, span, candidate = best
        remainder = " ".join(words[index + span:]).strip() if self.allow_inline else ""
        log.info("Ativação detectada: %r (%.0f)", candidate, score)
        return WakeMatch(score=score, matched=candidate, remainder=remainder)

    @staticmethod
    def _candidates(words: list[str], index: int, pattern: list[str]):  # noqa: ANN205
        """(tokens consumidos, texto) que podem ser a palavra começando em index."""
        n = len(pattern)
        if index + n <= len(words):
            yield n, " ".join(words[index:index + n])
        # Whisper partiu a palavra: "at las" -> "atlas" (só junta, nunca corta).
        if n == 1 and index + 1 < len(words):
            yield 2, words[index] + words[index + 1]

    def _score(self, candidate: str, pattern: str) -> float | None:
        if candidate.replace(" ", "") == pattern.replace(" ", ""):
            return 100.0
        if not self.settings.fuzzy_matching:
            return None
        if len(candidate.replace(" ", "")) < _MIN_CANDIDATE_LEN:
            return None
        score = fuzz.ratio(candidate, pattern)
        return score if score >= self.settings.fuzzy_threshold else None


def prompt_words(settings: Settings) -> str | None:
    """Texto de prompt do Whisper com a palavra de ativação (None = sem).

    O Whisper erra nomes que não conhece; ter a palavra no prompt inicial (ou
    nos hotwords) puxa a grafia certa. Só a palavra principal:
    aliases normalmente são grafias erradas que não queremos reforçar.
    """
    words = []
    if settings.activation.whisper_prompt and settings.activation.word.strip():
        words.append(settings.activation.word.strip())
    extra = (settings.stt.hotwords or "").split()
    words += [w for w in extra if w.lower() not in {x.lower() for x in words}]
    return " ".join(words) or None
