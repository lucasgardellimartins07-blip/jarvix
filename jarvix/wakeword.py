"""Detecção da palavra de ativação ("Jarvix").

"Jarvix" não é uma palavra real, então o Whisper transcreve como "Jarvis",
"Jarves", "jar vix"... Por isso a comparação é aproximada (fuzzy) em cima de
cada palavra da frase, e não uma igualdade exata.

Comparar token a token em vez de usar `partial_ratio` na frase inteira importa:
`partial_ratio` acha "jarvix" dentro de qualquer frase longa e dispara falso
positivo o tempo todo.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz

from .config import WakeSettings
from .text import normalize, tokens

log = logging.getLogger(__name__)

# Palavras curtas demais ("ja", "vi") casariam com meio dicionário.
_MIN_CANDIDATE_LEN = 4


@dataclass
class WakeMatch:
    score: float
    matched: str
    """O que veio depois da palavra de ativação — permite dizer tudo de uma vez:
    "Jarvix, ativar modo trabalho". Vazio se o usuário só chamou o nome."""
    remainder: str


class WakeWordDetector:
    def __init__(self, settings: WakeSettings) -> None:
        self.settings = settings
        self.variants = [normalize(v) for v in settings.variants if normalize(v)]
        if not self.variants:
            self.variants = [normalize(settings.word)]
        log.debug("Variantes da palavra de ativação: %s", self.variants)

    def detect(self, text: str) -> WakeMatch | None:
        words = tokens(text)
        if not words:
            return None

        best_score = 0.0
        best_index = -1
        best_span = 1
        best_candidate = ""

        for index, word in enumerate(words):
            candidates = [(word, 1)]
            if index + 1 < len(words):
                pair = words[index + 1]
                # "jar vix" -> "jarvix"; e a versão com espaço, para "já vi x".
                candidates.append((word + pair, 2))
                candidates.append((f"{word} {pair}", 2))

            for candidate, span in candidates:
                if len(candidate.replace(" ", "")) < _MIN_CANDIDATE_LEN:
                    continue
                score = max(fuzz.ratio(candidate, variant) for variant in self.variants)
                if score > best_score:
                    best_score = score
                    best_index = index
                    best_span = span
                    best_candidate = candidate

        if best_score < self.settings.threshold:
            if best_score > 0:
                log.debug("Sem ativação (melhor: %r = %.0f)", best_candidate, best_score)
            return None

        remainder = ""
        if self.settings.allow_inline_command:
            remainder = " ".join(words[best_index + best_span :]).strip()

        log.info("Ativação detectada: %r (%.0f)", best_candidate, best_score)
        return WakeMatch(score=best_score, matched=best_candidate, remainder=remainder)
