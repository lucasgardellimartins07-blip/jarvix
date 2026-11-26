"""Calcula WER/CER de uma ou mais transcrições contra uma referência.

Mesma normalização do tools/benchmark.py (jarvix/asr_eval.py). Serve para
pontuar texto de outras ferramentas (Google Docs, Windows, ChatGPT...) e para
re-pontuar resultados antigos depois de uma mudança na normalização.

    .venv\\Scripts\\python tools\\wer.py bench\\referencia_ditado_01.txt minha_transcricao.txt
    .venv\\Scripts\\python tools\\wer.py bench\\referencia_ditado_01.txt logs\\benchmark\\*\\texto.txt --errors
"""

from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.asr_eval import cer, describe_errors, wer  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reference")
    parser.add_argument("hypotheses", nargs="+")
    parser.add_argument("--errors", action="store_true", help="Lista cada erro com contexto.")
    args = parser.parse_args()

    reference = Path(args.reference).read_text(encoding="utf-8")
    paths = [p for pattern in args.hypotheses for p in (sorted(glob.glob(pattern)) or [pattern])]
    for path in paths:
        text = Path(path).read_text(encoding="utf-8")
        w, c = wer(reference, text), cer(reference, text)
        name = Path(path).parent.name if Path(path).name == "texto.txt" else Path(path).name
        print(f"{name:45s} WER {w.rate * 100:6.2f}%  ({w.errors:3d}/{w.ref_count}: S{w.substitutions} "
              f"D{w.deletions} I{w.insertions})  CER {c.rate * 100:5.2f}%")
        if args.errors:
            for line in describe_errors(w):
                print(f"    {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
