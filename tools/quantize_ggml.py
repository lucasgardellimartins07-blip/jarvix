"""Gera quantizações ggml que o repositório oficial não publica (ex.: q4_0).

SÓ NO AMBIENTE DE DESENVOLVIMENTO: usa o whisper-quantize.exe compilado do
whisper.cpp oficial, a partir do modelo f16 já baixado e conferido pelo
tools/warmup.py. É uma conversão local e determinística; nada é baixado.

    .venv\\Scripts\\python tools\\quantize_ggml.py small q4_0 q5_0
    .venv\\Scripts\\python tools\\quantize_ggml.py large-v3-turbo q4_0 --exe C:\\caminho\\whisper-quantize.exe
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.stt_whispercpp import model_path  # noqa: E402

DEFAULT_EXE = Path(r"C:\DEV\whispercpp_poc\whisper.cpp\build-vulkan\bin\Release\whisper-quantize.exe")
TYPES = ("q8_0", "q5_0", "q5_1", "q4_0", "q4_1")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("model", help="tiny, base, small, medium, large-v3-turbo")
    parser.add_argument("types", nargs="+", choices=TYPES)
    parser.add_argument("--exe", default=str(DEFAULT_EXE))
    args = parser.parse_args()

    source = model_path(args.model)
    if not source.exists():
        raise SystemExit(f"{source} não existe. Baixe antes: tools\\warmup.py --whispercpp {args.model} --quant f16")
    for qtype in args.types:
        target = model_path(args.model, qtype)
        if target.exists():
            print(f"{target.name}: já existe")
            continue
        part = target.with_name(target.name + ".part")
        result = subprocess.run([args.exe, str(source), str(part), qtype], capture_output=True, text=True,
                                check=False)
        if result.returncode != 0 or not part.exists():
            part.unlink(missing_ok=True)
            raise SystemExit(f"whisper-quantize falhou ({qtype}):\n{result.stderr[-2000:]}")
        part.replace(target)
        print(f"{target.name}: {target.stat().st_size / 2**20:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
