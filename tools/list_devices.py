"""Lista os microfones disponíveis e mostra qual é o padrão do Windows.

    python tools/list_devices.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.audio import default_input_device, list_input_devices  # noqa: E402


def main() -> int:
    devices = list_input_devices()
    if not devices:
        print("Nenhum microfone encontrado.")
        return 1

    default = default_input_device()
    print("Microfones disponíveis:\n")
    for index, name, channels, api in devices:
        mark = "  <- padrão do Windows" if index == default else ""
        print(f"  [{index:>2}] {name}")
        print(f"       {channels} canal(is), {api}{mark}")

    print("\nO Jarvix sempre ouve o padrão do Windows. Para trocar de microfone,")
    print("mude o padrão em Configurações > Som > Entrada.")
    print("\nPara conferir se ele está captando: python tools/mic_test.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
