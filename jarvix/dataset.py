"""Conjunto de testes independente: roteiro de gravação e manifesto.

O roteiro junta duas fontes:
  * config/commands.yaml  -> até 3 jeitos de falar cada comando, com o
    "Jarvix" junto ("Jarvix, abre o youtube") e em duas etapas
    ("Jarvix" ... pausa ... "abre o youtube");
  * bench/roteiros/textos.yaml -> quase-ativações, ditados longos, números,
    homófonos, termos técnicos e ruído ambiente.

Cada item tem um split fixo: "dev" pode ser usado para ajustar parâmetros;
"teste" fica reservado para o veredito. Nos comandos o split sai de um hash
estável da frase (adicionar comandos não embaralha os existentes) e o mesmo
texto cai no mesmo split nas duas formas (junto e em duas etapas).

As gravações e o manifesto ficam em bench/dataset/ (fora do git: voz é dado
biométrico). O áudio é guardado BRUTO (antes do ganho do Jarvix) em WAV
float32, para o benchmark aplicar exatamente o mesmo ganho do assistente e
sem a perda de quantização em 16 bits.
"""

from __future__ import annotations

import csv
import json
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import DATA_DIR, ROOT, Command

DATASET_DIR = DATA_DIR / "bench" / "dataset"
TEXTS_PATH = ROOT / "bench" / "roteiros" / "textos.yaml"
ACTIVATION_TEXTS_PATH = ROOT / "bench" / "roteiros" / "ativacao.yaml"
# As 178 gravações de bench/dataset/ foram feitas com esta palavra.
LEGACY_WAKE_WORD = "Jarvix"
MANIFEST_NAME = "manifest.csv"

# Formas de fala de um item.
INLINE = "inline"  # "Jarvix, <comando>" numa frase só
TWO_STEP = "duas_etapas"  # "Jarvix" ... pausa ... "<comando>"
NO_WAKE = "sem_ativacao"  # fala sem a palavra de ativação: não pode disparar nada
WAKE_ONLY = "so_ativacao"  # só a palavra: tem de acordar (e não executar nada)
SENTENCE = "frase"  # fala avaliada por WER/CER
AMBIENT = "ambiente"  # ruído sem fala dirigida ao assistente

CATEGORIES = ("comandos", "quase_ativacao", "ditado", "numeros", "homofonos", "tecnicos", "ruido")
ACTIVATION_CATEGORIES = ("ativacao_isolada", "comandos", "semelhantes", "conversa")

# Fração dos comandos reservada para teste.
_TEST_PERCENT = 30


@dataclass
class ScriptItem:
    id: str
    categoria: str
    forma: str
    texto: str  # o que a pessoa lê em voz alta
    texto_ref: str  # referência para WER (comandos: o texto inteiro falado)
    split: str  # dev | teste | metades (ruído: 1ª metade dev, 2ª teste)
    comando: str = ""  # id esperado no commands.yaml ("" = nenhum)
    slots: dict[str, str] = field(default_factory=dict)
    termos: list[str] = field(default_factory=list)
    instrucao: str = ""
    # Gravação: para sozinha após este silêncio depois da fala; teto absoluto.
    silencio_fim_s: float = 1.2
    max_s: float = 12.0
    palavra_ativacao: str = LEGACY_WAKE_WORD


@dataclass
class ManifestRow:
    id: str
    arquivo: str  # relativo à pasta do manifesto
    categoria: str
    forma: str
    split: str
    ambiente: str
    texto_ref: str
    comando: str
    slots: dict[str, str]
    termos: list[str]
    duracao_s: float
    microfone: str
    sessao: str
    gravado_em: str
    # Palavra usada na gravação. Manifestos antigos (sem a coluna) = "Jarvix".
    palavra_ativacao: str = LEGACY_WAKE_WORD

    @property
    def key(self) -> tuple[str, str]:
        return self.id, self.ambiente


MANIFEST_FIELDS = [f for f in ManifestRow.__dataclass_fields__]  # noqa: SLF001


# ------------------------------------------------------------------- split


def stable_split(key: str, test_percent: int = _TEST_PERCENT) -> str:
    """Split determinístico: o mesmo texto sempre cai no mesmo lado."""
    return "teste" if zlib.crc32(key.encode("utf-8")) % 100 < test_percent else "dev"


# ----------------------------------------------------------------- roteiro


def _pick_phrases(phrases: list[str], limit: int) -> list[tuple[int, str]]:
    """Até `limit` frases espalhadas pela lista (começo, meio, fim)."""
    if len(phrases) <= limit:
        return list(enumerate(phrases))
    if limit == 1:
        return [(0, phrases[0])]
    step = (len(phrases) - 1) / (limit - 1)
    indexes = sorted({round(i * step) for i in range(limit)})
    return [(i, phrases[i]) for i in indexes]


def _fill(phrase: str, fillers: dict[str, list[str]], seed: int) -> tuple[str, dict[str, str]]:
    """'pesquisar {termo}' -> ('pesquisar tutorial de python', {'termo': ...})."""
    import re

    slots: dict[str, str] = {}

    def repl(match: re.Match[str]) -> str:
        name = match[1]
        options = fillers.get(name) or ["teste"]
        value = options[seed % len(options)]
        slots[name] = value
        return value

    return re.sub(r"\{(\w+)\}", repl, phrase).strip(), slots


def load_texts(path: Path = TEXTS_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def build_script(
    commands: list[Command],
    texts: dict[str, Any] | None = None,
    wake_word: str = "Jarvix",
    phrases_per_command: int = 3,
) -> list[ScriptItem]:
    """Monta o roteiro completo, na ordem de gravação sugerida."""
    texts = load_texts() if texts is None else texts
    fillers = {k: [str(x) for x in v] for k, v in (texts.get("lacunas") or {}).items()}
    items: list[ScriptItem] = []

    for command in commands:
        if not command.enabled:
            continue
        chosen = _pick_phrases(command.phrases, phrases_per_command)
        for order, (index, phrase) in enumerate(chosen):
            spoken, slots = _fill(phrase, fillers, seed=zlib.crc32(f"{command.id}{index}".encode()))
            split = stable_split(f"{command.id}|{spoken}")
            items.append(ScriptItem(
                id=f"cmd_{command.id}_{index:02d}_inline", categoria="comandos", forma=INLINE,
                texto=f"{wake_word}, {spoken}", texto_ref=f"{wake_word}, {spoken}", split=split,
                comando=command.id, slots=slots,
                instrucao="Tudo numa frase só, sem pausa depois do nome.",
                silencio_fim_s=1.2, max_s=12.0,
            ))
            if order == 0:
                items.append(ScriptItem(
                    id=f"cmd_{command.id}_{index:02d}_duas", categoria="comandos", forma=TWO_STEP,
                    texto=f"{wake_word} ... (pausa de 1 a 2 s) ... {spoken}",
                    texto_ref=f"{wake_word}. {spoken}", split=split, comando=command.id, slots=slots,
                    instrucao=f"Diga só '{wake_word}', espere 1 a 2 segundos e diga o comando.",
                    silencio_fim_s=3.0, max_s=15.0,
                ))

    for raw in texts.get("quase_ativacao") or []:
        items.append(ScriptItem(
            id=str(raw["id"]), categoria="quase_ativacao", forma=NO_WAKE, texto=str(raw["texto"]),
            texto_ref=str(raw["texto"]), split=str(raw.get("split", "dev")),
            instrucao="Fale naturalmente, como numa conversa (o Jarvix NÃO pode disparar).",
        ))
    for category, max_s, tail in (("ditado", 120.0, 2.5), ("numeros", 15.0, 1.5),
                                  ("homofonos", 15.0, 1.5), ("tecnicos", 15.0, 1.5)):
        for raw in texts.get(category) or []:
            text = " ".join(str(raw["texto"]).split())
            items.append(ScriptItem(
                id=str(raw["id"]), categoria=category, forma=SENTENCE, texto=text, texto_ref=text,
                split=str(raw.get("split", "dev")), termos=[str(t) for t in raw.get("termos") or []],
                instrucao=("Leia no seu ritmo normal de ditado; pausas de respiração são normais."
                           if category == "ditado" else "Leia naturalmente, uma vez."),
                silencio_fim_s=tail, max_s=max_s,
            ))
    for raw in texts.get("ruido") or []:
        items.append(ScriptItem(
            id=str(raw["id"]), categoria="ruido", forma=AMBIENT, texto="", texto_ref="",
            split="metades", instrucao=str(raw.get("instrucao", "")),
            silencio_fim_s=0.0, max_s=300.0,
        ))
        items[-1].slots = {"ambiente_sugerido": str(raw.get("ambiente", ""))}
    for item in items:
        item.palavra_ativacao = wake_word
    _check_unique(items)
    return items


def build_activation_script(
    commands: list[Command], word: str, texts: dict[str, Any] | None = None,
) -> list[ScriptItem]:
    """Roteiro complementar para validar uma palavra de ativação (ex.: Atlas).

    Split próprio (hash com a palavra como sal): independente do conjunto
    antigo e estável se o roteiro crescer.
    """
    from .textfold import ascii_fold as unidecode

    texts = (yaml.safe_load(ACTIVATION_TEXTS_PATH.read_text(encoding="utf-8")) or {}) if texts is None else texts
    salt = unidecode(word).lower()
    fill = lambda t: str(t).replace("{palavra}", word).replace("{palavra_min}", word.lower())  # noqa: E731

    def split_of(key: str) -> str:
        return stable_split(f"{salt}|{key}")

    items: list[ScriptItem] = []
    for raw in texts.get("isolada") or []:
        text = fill(raw["texto"])
        items.append(ScriptItem(
            id=f"{salt}_{raw['id']}", categoria="ativacao_isolada", forma=WAKE_ONLY, texto=text, texto_ref=text,
            split=split_of(raw["id"]), instrucao=str(raw.get("instrucao", "")), silencio_fim_s=1.5, max_s=8.0,
        ))

    speeds = [str(v) for v in texts.get("velocidades") or ["normal"]]
    base = build_script(commands, {"lacunas": (load_texts().get("lacunas") or {})}, wake_word=word)
    inline = sample([i for i in base if i.forma == INLINE], int(texts.get("comandos_inline", 30)), salt=salt)
    two = sample([i for i in base if i.forma == TWO_STEP], int(texts.get("comandos_duas_etapas", 15)), salt=salt)
    for n, item in enumerate(inline + two):
        speed = speeds[n % len(speeds)]
        item.id = f"{salt}_{item.id}"
        item.split = split_of(item.id)
        item.instrucao = f"{item.instrucao} Ritmo: {speed}."
        items.append(item)

    for n, raw in enumerate((texts.get("semelhantes") or {}).get(salt) or [], 1):
        items.append(ScriptItem(
            id=f"{salt}_sem{n:02d}", categoria="semelhantes", forma=NO_WAKE, texto=fill(raw), texto_ref=fill(raw),
            split=split_of(f"sem{n}"), instrucao="Fale naturalmente. NÃO deve ativar.",
        ))
    for n, raw in enumerate(texts.get("conversa") or [], 1):
        items.append(ScriptItem(
            id=f"{salt}_conv{n:02d}", categoria="conversa", forma=NO_WAKE, texto=fill(raw), texto_ref=fill(raw),
            split=split_of(f"conv{n}"), instrucao="Como numa conversa, sem chamar o assistente. NÃO deve ativar.",
        ))
    # Garante teste e dev em toda categoria (roteiros pequenos podem cair num lado só).
    for category in {i.categoria for i in items}:
        group = [i for i in items if i.categoria == category]
        if len(group) >= 2 and len({i.split for i in group}) == 1:
            group[-1].split = "teste" if group[0].split == "dev" else "dev"
    for item in items:
        item.palavra_ativacao = word
    _check_unique(items)
    return items


def activation_dataset_dir(word: str) -> Path:
    from .textfold import ascii_fold as unidecode

    return DATA_DIR / "bench" / f"dataset_ativacao_{unidecode(word).lower().replace(' ', '_')}"


def _check_unique(items: list[ScriptItem]) -> None:
    seen: set[str] = set()
    for item in items:
        if item.id in seen:
            raise ValueError(f"id repetido no roteiro: {item.id}")
        seen.add(item.id)


def sample(items: list[ScriptItem], n: int, salt: str = "") -> list[ScriptItem]:
    """Subconjunto determinístico de n itens (ex.: comandos sob ruído)."""
    ranked = sorted(items, key=lambda it: zlib.crc32(f"{salt}{it.id}".encode()))
    keep = {it.id for it in ranked[:n]}
    return [it for it in items if it.id in keep]


# --------------------------------------------------------------- manifesto


def read_manifest(path: Path) -> list[ManifestRow]:
    if not path.exists():
        return []
    rows: list[ManifestRow] = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for raw in csv.DictReader(fh, delimiter=";"):
            rows.append(ManifestRow(
                id=raw["id"], arquivo=raw["arquivo"], categoria=raw["categoria"], forma=raw["forma"],
                split=raw["split"], ambiente=raw["ambiente"], texto_ref=raw["texto_ref"],
                comando=raw["comando"], slots=json.loads(raw["slots"] or "{}"),
                termos=json.loads(raw["termos"] or "[]"), duracao_s=float(raw["duracao_s"] or 0),
                microfone=raw["microfone"], sessao=raw["sessao"], gravado_em=raw["gravado_em"],
                palavra_ativacao=raw.get("palavra_ativacao") or LEGACY_WAKE_WORD,
            ))
    return rows


def write_manifest(path: Path, rows: list[ManifestRow]) -> None:
    """Reescreve o manifesto inteiro (atômico: grava num .tmp e troca)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS, delimiter=";")
        writer.writeheader()
        for row in rows:
            data = asdict(row)
            data["slots"] = json.dumps(row.slots, ensure_ascii=False)
            data["termos"] = json.dumps(row.termos, ensure_ascii=False)
            writer.writerow(data)
    tmp.replace(path)


def upsert_manifest(path: Path, row: ManifestRow) -> None:
    """Acrescenta ou substitui (mesmo id + ambiente = regravação)."""
    rows = [r for r in read_manifest(path) if r.key != row.key]
    rows.append(row)
    write_manifest(path, rows)


def term_hits(terms: list[str], hypothesis: str) -> list[bool]:
    """Cada termo aparece na transcrição? Ignora caixa, acento, pontuação e espaço."""
    from .text import normalize

    flat = normalize(hypothesis).replace(" ", "")
    return [normalize(t).replace(" ", "") in flat for t in terms]
