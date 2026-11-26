"""Roda o benchmark.py numa matriz de configurações e junta tudo numa tabela.

Cada combinação é um processo separado (RAM e VRAM medidas sem interferência
de uma na outra). Os mesmos WAVs e a mesma referência para todas.

    .venv\\Scripts\\python tools\\bench_matrix.py --ref bench\\referencia_ditado_01.txt ^
        --wav logs\\transcricoes\\<pasta>\\*.wav --set modelos --out logs\\benchmark\\matriz.csv

Conjuntos (--set): modelos (5 modelos x quantizações, GPU e CPU, beam 1),
beam (beam 1 x 5 nos melhores), ditado (modo stream com o perfil de ditado).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

QUANTS = {
    "tiny": ["f16", "q8_0", "q5_1", "q4_0"],
    "base": ["f16", "q8_0", "q5_1", "q5_0", "q4_0"],
    "small": ["f16", "q8_0", "q5_1", "q5_0", "q4_0"],
    "medium": ["f16", "q8_0", "q5_0", "q4_0"],
    "large-v3-turbo": ["f16", "q8_0", "q5_1", "q5_0", "q4_0"],
}


def configs(name: str) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    if name == "modelos":
        for model, quants in QUANTS.items():
            for quant in quants:
                for device in ("gpu", "cpu"):
                    if device == "cpu" and model in ("medium", "large-v3-turbo") and quant not in ("q8_0", "q5_0"):
                        continue  # CPU com modelos grandes: só as quantizações mais prováveis
                    out.append((f"wcpp_{model}_{quant}_{device}_b1",
                                ["--backend", "whispercpp", "--model", model, "--quant", quant, "--device", device,
                                 "--beam", "1"]))
    elif name == "beam":
        for model, quant in (("small", "q8_0"), ("small", "f16"), ("large-v3-turbo", "q8_0"),
                             ("large-v3-turbo", "q5_0"), ("medium", "q5_0")):
            out.append((f"wcpp_{model}_{quant}_gpu_b5", ["--backend", "whispercpp", "--model", model, "--quant",
                                                         quant, "--device", "gpu", "--beam", "5"]))
    elif name == "ditado":
        base = ["--mode", "stream", "--profile", "ditado"]
        for model, quant, device in (("small", "f16", "gpu"), ("small", "q8_0", "gpu"), ("small", "q8_0", "cpu"),
                                     ("large-v3-turbo", "f16", "gpu"), ("large-v3-turbo", "q8_0", "gpu"),
                                     ("large-v3-turbo", "q5_0", "gpu"), ("medium", "q5_0", "gpu")):
            out.append((f"ditado_wcpp_{model}_{quant}_{device}",
                        base + ["--backend", "whispercpp", "--model", model, "--quant", quant, "--device", device]))
    else:
        raise SystemExit(f"conjunto desconhecido: {name}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", required=True)
    parser.add_argument("--wav", nargs="+", required=True)
    parser.add_argument("--set", default="modelos", choices=("modelos", "beam", "ditado"))
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", help="regex: só os labels que casarem")
    args = parser.parse_args()

    rows = []
    for label, extra in configs(args.set):
        if args.only and not re.search(args.only, label):
            continue
        cmd = [PY, str(ROOT / "tools" / "benchmark.py"), "--ref", args.ref, "--wav", *args.wav,
               "--label", label, "--repeat", str(args.repeat), *extra]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"}, check=False)
        match = re.search(r"salvo em (.+)$", proc.stdout, re.MULTILINE)
        if proc.returncode != 0 or not match:
            print(f"{label}: FALHOU\n{(proc.stderr or proc.stdout)[-800:]}")
            rows.append({"label": label, "erro": (proc.stderr or proc.stdout)[-300:]})
            continue
        r = json.loads((Path(match[1].strip()) / "resultado.json").read_text(encoding="utf-8"))
        vram = r.get("vram_modelo_mb") or {}
        row = {
            "label": label, "motor": r["config"].get("descricao"), "beam": r["config"]["beam_size"],
            "erros": r["substituicoes"] + r["delecoes"] + r["insercoes"], "palavras": r["palavras_ref"],
            "wer": r["wer"], "cer": r["cer"], "inferencia_s": r["inferencia_total_s"], "rtf": r["rtf"],
            "carga_s": r["carga_modelo_s"], "ram_pico_mb": r["memoria_pico_mb"],
            "vram_mb": max(vram.values()) if vram else 0, "cpu_nucleos": r.get("cpu_nucleos_media"),
            "gpu_pct": r.get("gpu_pct_media"), "audio_s": r["audio_s"],
        }
        rows.append(row)
        print(f"{label:34s} erros {row['erros']:3d} WER {row['wer'] * 100:5.2f}% CER {row['cer'] * 100:5.2f}% | "
              f"inf {row['inferencia_s']:6.2f}s | carga {row['carga_s']:4.1f}s | RAM {row['ram_pico_mb']:5.0f} | "
              f"VRAM {row['vram_mb']:5.0f} | CPU {row['cpu_nucleos']} | GPU {row['gpu_pct']}% | {row['motor']}",
              flush=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted({k for r in rows for k in r}, key=lambda k: list(rows[0]).index(k) if k in rows[0] else 99)
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    print(f"tabela em {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
