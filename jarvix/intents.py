"""Casa o que foi falado com um comando do commands.yaml.

Comparação aproximada porque a transcrição varia: "ativar modo trabalho",
"ativa o modo trabalho" e "ativar o modo de trabalho" devem cair no mesmo lugar.

Frases com lacuna
-----------------
Uma frase pode terminar com uma lacuna entre chaves, que captura o resto da fala:

    phrases: ["abrir {alvo}", "previsao do tempo em {cidade}"]

"abre o mercado livre" casa com "abrir {alvo}" e entrega alvo="mercado livre".
O valor vira disponível no `reply` e nas ações como "{alvo}".

A lacuna só pode ficar no FIM da frase. O começo ("abrir", "previsao do tempo
em") é comparado com o começo do que foi dito, ignorando artigos.

Quem ganha
----------
Frase fixa (nota em _phrase_score) e frase com lacuna disputam assim: a fixa só ganha se for quase
exata (STRONG_FIXED) e tiver nota maior ou igual. Sem isso, "abrir gitlab"
cairia no comando fixo "abrir github" (nota ~83) em vez de abrir o GitLab, e
"previsao do tempo em curitiba" ignoraria a cidade e cairia em "qual a previsao
do tempo". Entre duas lacunas com a mesma nota, vence o começo mais longo:
"abrir site {alvo}" ganha de "abrir {alvo}".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz, process

from .config import BehaviorSettings, Command
from .monitor import event
from .text import FILLERS, normalize, strip_fillers, tokens

log = logging.getLogger(__name__)

_SLOT = re.compile(r"\{(\w+)\}")

# Nota mínima para uma frase fixa vencer uma lacuna (ver docstring).
STRONG_FIXED = 90

# Ditas antes do valor da lacuna e que não fazem parte dele:
# "previsao do tempo EM curitiba", "abrir O youtube".
_SLOT_LEADING = FILLERS | {"de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas"}


@dataclass
class IntentMatch:
    command: Command
    score: float
    phrase: str
    slots: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MusicRequest:
    query: str
    service: str | None = None


def music_service(text: str) -> str | None:
    words = set(normalize(text).replace("you tube", "youtube").replace("spotifai", "spotify").split())
    services = words & {"youtube", "spotify"}
    return services.pop() if len(services) == 1 else None


def music_request(intent: IntentMatch) -> MusicRequest | None:
    phrase = normalize(intent.phrase)
    query = normalize(intent.slots.get("termo", ""))
    if intent.command.id == "abrir_spotify" and strip_fillers(phrase) == "coloca musica":
        return MusicRequest(query)
    if intent.command.id != "youtube_tocar" or not phrase.startswith(("toca ", "tocar ", "reproduz ", "reproduzir ")):
        return None

    service = music_service(phrase)
    if service is None:
        words = query.split()
        prepositions = {"no", "na", "pelo", "pela", "em"}
        if len(words) > 1 and words[0] in prepositions and music_service(words[1]):
            words.pop(0)
        for index in (0, -1):
            if words and (declared := music_service(words[index])):
                service = declared
                words.pop(index)
                if words and words[index] in prepositions:
                    words.pop(index)
                query = " ".join(words)
                break
    if query in {"a musica", "uma musica", "musica", "a faixa", "uma faixa", "faixa"}:
        query = ""
    return MusicRequest(query, service)


@dataclass
class _Template:
    command: Command
    prefix: list[str]  # tokens antes da lacuna, sem artigos
    slot: str
    phrase: str


def _trim_value(value: list[str]) -> list[str]:
    while value and value[0] in _SLOT_LEADING:
        value = value[1:]
    while value and value[-1] in {"favor", "por", "ai"}:  # "... por favor"
        value = value[:-1]
    return value


class IntentMatcher:
    def __init__(self, commands: list[Command], threshold: int) -> None:
        self.threshold = threshold
        self._phrases: list[str] = []
        self._owners: list[Command] = []
        self._templates: list[_Template] = []

        for command in commands:
            for phrase in command.phrases:
                slots = _SLOT.findall(phrase)
                if slots:
                    self._add_template(command, phrase, slots)
                    continue
                clean = normalize(phrase)
                if not clean:
                    log.warning("Comando '%s': frase vazia ignorada.", command.id)
                    continue
                # Guarda também a versão sem artigos: assim "abre youtube" bate
                # 100 com "abre o youtube", e não 92.
                for variant in {clean, strip_fillers(clean)}:
                    self._phrases.append(variant)
                    self._owners.append(command)

        log.info(
            "%d comandos carregados (%d frases, %d com lacuna).",
            len(commands), len(self._phrases), len(self._templates),
        )

    def _add_template(self, command: Command, phrase: str, slots: list[str]) -> None:
        if len(slots) > 1 or not phrase.rstrip().endswith("}"):
            log.warning(
                "Comando '%s': frase %r ignorada. Use uma lacuna só, no fim da frase.",
                command.id, phrase,
            )
            return
        prefix = [t for t in tokens(_SLOT.sub(" ", phrase)) if t not in FILLERS]
        if not prefix:
            log.warning("Comando '%s': frase %r não tem nada antes da lacuna.", command.id, phrase)
            return
        self._templates.append(_Template(command, prefix, slots[0], phrase))

    # ----------------------------------------------------------------

    def match(self, text: str) -> IntentMatch | None:
        fixed = self._match_fixed(text)
        slotted = self._match_template(text)

        if slotted and slotted.score >= self.threshold:
            if not (fixed and fixed.score >= STRONG_FIXED and fixed.score >= slotted.score):
                log.info(
                    "Comando '%s' (%.0f) para %r, %s",
                    slotted.command.id, slotted.score, text, slotted.slots,
                )
                _report(slotted, fixed)
                return slotted

        if fixed is None:
            event("nomatch", "nenhum comando cadastrado")
            return None
        if fixed.score < self.threshold:
            log.info("Sem comando para %r (melhor: '%s' = %.0f)", text, fixed.phrase, fixed.score)
            event(
                "nomatch",
                f"o mais parecido foi '{fixed.command.id}' (\"{fixed.phrase}\", nota {fixed.score:.0f}; "
                f"precisa de {self.threshold})",
            )
            return None
        log.info("Comando '%s' (%.0f) para %r", fixed.command.id, fixed.score, text)
        _report(fixed, None)
        return fixed

    def _match_fixed(self, text: str) -> IntentMatch | None:
        if not self._phrases:
            return None
        best: tuple[float, int] | None = None
        # Tenta com a frase crua e sem as muletas ("abre o youtube" / "abre youtube").
        for query in {normalize(text), strip_fillers(text)}:
            if not query:
                continue
            result = process.extractOne(query, self._phrases, scorer=_phrase_score)
            if result is None:
                continue
            _, score, index = result
            if best is None or score > best[0]:
                best = (score, index)
        if best is None:
            return None
        score, index = best
        return IntentMatch(command=self._owners[index], score=score, phrase=self._phrases[index])

    def _match_template(self, text: str) -> IntentMatch | None:
        words = tokens(text)
        # Posições das palavras "de conteúdo", para alinhar o começo da frase
        # ignorando artigos, mas recortar o valor da fala original.
        content = [i for i, w in enumerate(words) if w not in FILLERS]

        best: tuple[float, int, int, _Template, str] | None = None
        for template in self._templates:
            size = len(template.prefix)
            wanted = " ".join(template.prefix)
            # O Whisper às vezes engole ou inventa uma palavra no começo
            # ("previsando o tempo sorocaba", sem o "do"). Por isso testa o
            # começo com uma palavra a menos e uma a mais, além do tamanho exato.
            for k in (size, size - 1, size + 1):
                if k < 1 or len(content) <= k:
                    continue  # sem nada para a lacuna
                spoken = " ".join(words[i] for i in content[:k])
                score = fuzz.ratio(spoken, wanted)
                if k != size:
                    score -= 3  # empate fica com o tamanho exato
                value = _trim_value(words[content[k - 1] + 1:])
                if not value:
                    continue
                key = (score, size, -abs(k - size))
                if best is None or key > best[:3]:
                    best = (score, size, -abs(k - size), template, " ".join(value))

        if best is None:
            return None
        score, _, _, template, value = best
        return IntentMatch(
            command=template.command, score=score, phrase=template.phrase,
            slots={template.slot: value},
        )


# Cada palavra de diferença entre a fala e a frase cadastrada custa isto.
EXTRA_WORD_PENALTY = 8


def _phrase_score(query: str, phrase: str, **_: object) -> float:
    """Nota de 0 a 100 entre o que foi dito e uma frase fixa do YAML.

    O WRatio, usado antes, dava nota alta para qualquer fala que CONTIVESSE
    algo parecido: "esse é o primeiro vídeo do youtube" tirava 86 contra
    "abrir youtube" e reabria o YouTube; "o que houve amanhã em sorocaba"
    chegou a ativar o modo trabalho. Agora vale o maior de:
      - comparação direta (pega erro de transcrição: "ta frio" x "esta frio")
      - comparação por palavras, perdendo pontos por palavra sobrando
        ("que horas sao agora" ainda casa com "que horas sao"; "toca o
        primeiro video do youtube" não casa com "toca").
    """
    direct = fuzz.ratio(query, phrase)
    # Conta palavras sobrando E faltando: sem o abs(), "toca" tirava 100 contra
    # "toca primeiro video" (subconjunto) e empatava com o "toca" do play/pause.
    extra = abs(len(query.split()) - len(phrase.split()))
    by_words = fuzz.token_set_ratio(query, phrase) - EXTRA_WORD_PENALTY * extra
    return max(direct, by_words)


def _report(chosen: IntentMatch, rival: IntentMatch | None) -> None:
    slots = "  ".join(f'{k}="{v}"' for k, v in chosen.slots.items())
    text = f"{chosen.command.id}  (nota {chosen.score:.0f}, frase \"{chosen.phrase}\")"
    if slots:
        text += f"  {slots}"
    # Só vale mostrar quando a disputa foi apertada (a frase fixa quase ganhou).
    if rival and rival.command is not chosen.command and rival.score >= STRONG_FIXED:
        text += f"  [venceu '{rival.command.id}', nota {rival.score:.0f}]"
    event("match", text)


def fill_slots(value: object, slots: dict[str, str]) -> object:
    """Troca "{alvo}" pelo valor capturado em strings, listas e dicts.

    Lacuna sem valor vira "" — é o caso de "previsao do tempo" (frase fixa)
    usando a mesma ação de "previsao do tempo em {cidade}".
    """
    if isinstance(value, str):
        return _SLOT.sub(lambda m: slots.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [fill_slots(v, slots) for v in value]
    if isinstance(value, dict):
        return {k: fill_slots(v, slots) for k, v in value.items()}
    return value


def read_confirmation(text: str, behavior: BehaviorSettings) -> bool | None:
    """Interpreta a resposta a um 'tem certeza?'. None = não deu para decidir.

    Qualquer palavra de "não" vence: "não pode desligar" contém "pode" (que é
    um "sim"), mas é recusa. Antes o "sim" era testado primeiro e essa frase
    CONFIRMAVA o desligamento. Na dúvida, a ação destrutiva não roda.
    """
    words = set(normalize(text).split())
    if not words:
        return None
    if words & {normalize(w) for w in behavior.confirm_no}:
        return False
    if words & {normalize(w) for w in behavior.confirm_yes}:
        return True
    return None
