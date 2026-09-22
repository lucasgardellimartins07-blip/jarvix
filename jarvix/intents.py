"""Casa o que foi falado com um comando do commands.yaml.

Comparação aproximada porque a transcrição varia: "ativar modo trabalho",
"ativa o modo trabalho" e "ativar o modo de trabalho" devem cair no mesmo lugar.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from .config import BehaviorSettings, Command
from .text import normalize, strip_fillers

log = logging.getLogger(__name__)


@dataclass
class IntentMatch:
    command: Command
    score: float
    phrase: str


class IntentMatcher:
    def __init__(self, commands: list[Command], threshold: int) -> None:
        self.threshold = threshold
        self._phrases: list[str] = []
        self._owners: list[Command] = []
        for command in commands:
            for phrase in command.phrases:
                clean = normalize(phrase)
                if not clean:
                    log.warning("Comando '%s': frase vazia ignorada.", command.id)
                    continue
                self._phrases.append(clean)
                self._owners.append(command)
        log.info("%d comandos carregados (%d frases).", len(commands), len(self._phrases))

    def match(self, text: str) -> IntentMatch | None:
        if not self._phrases:
            return None

        best: tuple[float, int] | None = None
        # Tenta com a frase crua e sem as muletas ("abre o youtube" / "abre youtube").
        for query in {normalize(text), strip_fillers(text)}:
            if not query:
                continue
            result = process.extractOne(query, self._phrases, scorer=fuzz.WRatio)
            if result is None:
                continue
            _, score, index = result
            if best is None or score > best[0]:
                best = (score, index)

        if best is None:
            return None

        score, index = best
        command = self._owners[index]
        if score < self.threshold:
            log.info("Sem comando para %r (melhor: '%s' = %.0f)", text, self._phrases[index], score)
            return None

        log.info("Comando '%s' (%.0f) para %r", command.id, score, text)
        return IntentMatch(command=command, score=score, phrase=self._phrases[index])


def read_confirmation(text: str, behavior: BehaviorSettings) -> bool | None:
    """Interpreta a resposta a um 'tem certeza?'. None = não deu para decidir."""
    words = set(normalize(text).split())
    if not words:
        return None
    if words & {normalize(w) for w in behavior.confirm_yes}:
        return True
    if words & {normalize(w) for w in behavior.confirm_no}:
        return False
    return None
