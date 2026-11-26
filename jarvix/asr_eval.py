"""Métricas de reconhecimento de fala: WER, CER e alinhamento palavra a palavra.

Usado pelo tools/benchmark.py para comparar configurações do Whisper com um
texto de referência. Nada aqui executa comando nenhum nem acessa a rede.

A normalização é propositalmente CONSERVADORA e reproduzível:
  - caixa e pontuação são ignoradas;
  - acentos são PRESERVADOS ("sessão" != "seção", "é" != "e");
  - números escritos com algarismos viram extenso em pt-BR ("23" -> "vinte e
    três"), porque o Whisper escreve "23" e a referência "vinte e três" — isso
    é formatação, não erro de reconhecimento;
  - horário ("7h15", "7:15") vira "sete e quinze" e valor em reais ("45,50
    reais", "R$ 45,50") vira "quarenta e cinco reais e cinquenta centavos".
Nenhuma palavra "difícil" é removida ou trocada: homófonos errados continuam
contando como erro.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# ------------------------------------------------------------- números

_UNITS = [
    "zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito", "nove",
    "dez", "onze", "doze", "treze", "catorze", "quinze", "dezesseis", "dezessete",
    "dezoito", "dezenove",
]
_TENS = ["", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa"]
_HUNDREDS = [
    "", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos", "seiscentos",
    "setecentos", "oitocentos", "novecentos",
]


def _below_thousand(n: int) -> str:
    if n < 20:
        return _UNITS[n]
    if n < 100:
        tens, unit = divmod(n, 10)
        return _TENS[tens] + (f" e {_UNITS[unit]}" if unit else "")
    if n == 100:
        return "cem"
    hundreds, rest = divmod(n, 100)
    return _HUNDREDS[hundreds] + (f" e {_below_thousand(rest)}" if rest else "")


def number_to_words(n: int) -> str:
    """Inteiro (0 a 999 999) por extenso em pt-BR. Fora disso devolve os algarismos."""
    if n < 0 or n > 999_999:
        return str(n)
    if n < 1000:
        return _below_thousand(n)
    thousands, rest = divmod(n, 1000)
    head = "mil" if thousands == 1 else f"{_below_thousand(thousands)} mil"
    if rest == 0:
        return head
    # "mil e cem", "mil e vinte", mas "mil duzentos e trinta".
    joiner = " e " if rest < 100 or rest % 100 == 0 else " "
    return head + joiner + _below_thousand(rest)


# Variantes ortográficas equivalentes (não são correções de reconhecimento).
_SPELLING = {"quatorze": "catorze"}

_TIME = re.compile(r"\b(\d{1,2})\s*(?:h|:)\s*(\d{2})\b", re.IGNORECASE)
_HOUR_ONLY = re.compile(r"\b(\d{1,2})\s*h\b", re.IGNORECASE)
# "às 7.15": horário com ponto. Só depois de "às/as", para não pegar decimal.
_TIME_DOT = re.compile(r"\b(às|as)\s+(\d{1,2})\.(\d{2})\b", re.IGNORECASE)
_MONEY_PREFIX = re.compile(r"R\$\s*(\d{1,6})(?:,(\d{2}))?")
_MONEY_SUFFIX = re.compile(r"\b(\d{1,6}),(\d{2})\s+reais\b", re.IGNORECASE)
_THOUSANDS_DOT = re.compile(r"\b(\d{1,3})\.(\d{3})\b")
_DECIMAL = re.compile(r"\b(\d{1,6}),(\d{1,2})\b")
_INTEGER = re.compile(r"\d+")


def _money(reais: str, cents: str | None) -> str:
    text = f"{number_to_words(int(reais))} {'real' if int(reais) == 1 else 'reais'}"
    if cents and int(cents):
        text += f" e {number_to_words(int(cents))} {'centavo' if int(cents) == 1 else 'centavos'}"
    return text


def _expand_numbers(text: str) -> str:
    text = _TIME_DOT.sub(lambda m: f"{m[1]} {m[2]}:{m[3]}", text)
    text = _TIME.sub(lambda m: f"{number_to_words(int(m[1]))} e {number_to_words(int(m[2]))}"
                     if int(m[2]) else f"{number_to_words(int(m[1]))} horas", text)
    text = _HOUR_ONLY.sub(lambda m: f"{number_to_words(int(m[1]))} horas", text)
    # Milhar com ponto antes do dinheiro: "R$ 1.250,00" -> "R$ 1250,00".
    text = _THOUSANDS_DOT.sub(lambda m: m[1] + m[2], text)
    text = _MONEY_PREFIX.sub(lambda m: _money(m[1], m[2]), text)
    text = _MONEY_SUFFIX.sub(lambda m: _money(m[1], m[2]), text)
    text = _DECIMAL.sub(lambda m: f"{number_to_words(int(m[1]))} vírgula {number_to_words(int(m[2]))}", text)
    return _INTEGER.sub(lambda m: f" {number_to_words(int(m[0]))} ", text)


def normalize_for_wer(text: str) -> str:
    """Normaliza para comparação: minúsculas, sem pontuação, acentos mantidos."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = _expand_numbers(text)
    text = text.lower()
    # Qualquer coisa que não seja letra (com acento) ou algarismo vira espaço.
    chars = [c if (c.isalnum()) else " " for c in text]
    words = "".join(chars).split()
    return " ".join(_SPELLING.get(w, w) for w in words)


# ---------------------------------------------------------- alinhamento


@dataclass
class EditOp:
    op: str  # "ok" | "sub" | "del" | "ins"
    ref: str | None
    hyp: str | None


@dataclass
class ErrorRate:
    ref_count: int
    substitutions: int
    deletions: int
    insertions: int
    ops: list[EditOp] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def rate(self) -> float:
        if self.ref_count == 0:
            return 0.0 if self.errors == 0 else float("inf")
        return self.errors / self.ref_count

    def error_ops(self) -> list[EditOp]:
        return [op for op in self.ops if op.op != "ok"]


def align(ref: list[str], hyp: list[str]) -> ErrorRate:
    """Levenshtein com recuperação do caminho (substituição, deleção, inserção).

    Em empate, prefere substituição a deleção+inserção — o mesmo critério das
    ferramentas usuais de WER, para que os números sejam comparáveis.
    """
    n, m = len(ref), len(hyp)
    dist = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dist[i][0] = i
    for j in range(1, m + 1):
        dist[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dist[i][j] = min(dist[i - 1][j - 1] + cost, dist[i - 1][j] + 1, dist[i][j - 1] + 1)

    ops: list[EditOp] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            if dist[i][j] == dist[i - 1][j - 1] + cost:
                ops.append(EditOp("ok" if cost == 0 else "sub", ref[i - 1], hyp[j - 1]))
                i, j = i - 1, j - 1
                continue
        if i > 0 and dist[i][j] == dist[i - 1][j] + 1:
            ops.append(EditOp("del", ref[i - 1], None))
            i -= 1
        else:
            ops.append(EditOp("ins", None, hyp[j - 1]))
            j -= 1
    ops.reverse()
    return ErrorRate(
        ref_count=n,
        substitutions=sum(op.op == "sub" for op in ops),
        deletions=sum(op.op == "del" for op in ops),
        insertions=sum(op.op == "ins" for op in ops),
        ops=ops,
    )


def wer(reference: str, hypothesis: str) -> ErrorRate:
    """Taxa de erro de palavras, depois de normalize_for_wer() nos dois textos."""
    return align(normalize_for_wer(reference).split(), normalize_for_wer(hypothesis).split())


def cer(reference: str, hypothesis: str) -> ErrorRate:
    """Taxa de erro de caracteres (espaços contam), sem guardar o caminho."""
    ref = list(normalize_for_wer(reference))
    hyp = list(normalize_for_wer(hypothesis))
    result = align(ref, hyp)
    result.ops = []
    return result


def describe_errors(result: ErrorRate, context: int = 2) -> list[str]:
    """Trechos legíveis de cada erro, com um pouco de contexto: 'a [b->c] d'."""
    lines: list[str] = []
    ops = result.ops
    k = 0
    while k < len(ops):
        if ops[k].op == "ok":
            k += 1
            continue
        start = k
        while k < len(ops) and ops[k].op != "ok":
            k += 1
        before = [o.ref for o in ops[max(0, start - context):start] if o.ref]
        after = [o.ref for o in ops[k:k + context] if o.ref]
        expected = " ".join(o.ref for o in ops[start:k] if o.ref) or "∅"
        got = " ".join(o.hyp for o in ops[start:k] if o.hyp) or "∅"
        lines.append(f"{' '.join(before)} [{expected} -> {got}] {' '.join(after)}".strip())
    return lines
