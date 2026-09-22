"""Gera o assets/jarvix.ico usado nos atalhos do Windows.

    python tools/make_icon.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import ROOT  # noqa: E402
from jarvix.icon import save_ico  # noqa: E402


def main() -> int:
    destino = save_ico(ROOT / "assets" / "jarvix.ico")
    print(f"Ícone gravado em {destino} ({destino.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
