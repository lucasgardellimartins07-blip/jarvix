"""Remove acentos e leva o texto para ASCII, só com a biblioteca padrão.

Substitui o pacote Unidecode (GPL) nas normalizações do Jarvix. A decomposição
Unicode (NFKD) tira os acentos de todas as letras do português ("ação" ->
"acao"); a tabela abaixo cobre letras de outras línguas que a NFKD não separa
("ß" -> "ss", "ø" -> "o"). Símbolos sem equivalente viram espaço: depois disso
as normalizações do Jarvix só guardam letras e dígitos, então o resultado final
é o mesmo do Unidecode (conferido por tests/test_textfold.py no texto real do
projeto e nas transcrições dos benchmarks).
"""

from __future__ import annotations

import unicodedata

_EXTRA = {
    "ß": "ss", "ẞ": "SS", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O",
    "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th", "ł": "l", "Ł": "L",
    "ı": "i", "ħ": "h", "Ħ": "H", "ŧ": "t", "Ŧ": "T", "ŋ": "ng", "Ŋ": "NG", "ĸ": "k",
    "ŀ": "l", "Ŀ": "L", "ŉ": "'n", "µ": "u", "×": "x", "÷": "/", "º": "o", "ª": "a",
}
_TABLE = str.maketrans(_EXTRA)


def ascii_fold(text: str) -> str:
    """'Ação Nº 1 — ok' -> 'Acao No 1 ok' (aprox.). Só caracteres ASCII na saída."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.translate(_TABLE))
    out = []
    for ch in decomposed:
        if unicodedata.combining(ch):
            continue
        out.append(ch if ord(ch) < 128 else " ")
    return "".join(out)
