"""Roda o benchmark.py --manifest para várias configurações e junta os resumos.

    .venv\\Scripts\\python tools\\bench_manifest_matrix.py --split dev --set candidatos --out logs\\benchmark\\dev_candidatos.csv

Cada configuração é um processo separado. O split "teste" deve ser usado só
uma vez, no fim, com as configurações já escolhidas no "dev".
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

W = ["--backend", "whispercpp"]
# As linhas do faster-whisper (antes_fw_small_retranscreve, fw_small...) foram
# removidas junto com o motor; os resultados delas continuam em logs/benchmark.
SETS: dict[str, list[tuple[str, list[str]]]] = {
    "candidatos": [
        ("wcpp_small_q8_0_cpu", W + ["--model", "small", "--quant", "q8_0", "--device", "cpu"]),
        ("wcpp_small_f16_cpu", W + ["--model", "small", "--quant", "f16", "--device", "cpu"]),
        ("wcpp_small_f16_gpu", W + ["--model", "small", "--quant", "f16", "--device", "gpu"]),
        ("wcpp_small_q8_0_gpu", W + ["--model", "small", "--quant", "q8_0", "--device", "gpu"]),
        ("wcpp_turbo_q4_0_gpu", W + ["--model", "large-v3-turbo", "--quant", "q4_0", "--device", "gpu"]),
        ("wcpp_turbo_q5_0_gpu", W + ["--model", "large-v3-turbo", "--quant", "q5_0", "--device", "gpu"]),
        ("wcpp_turbo_q8_0_gpu", W + ["--model", "large-v3-turbo", "--quant", "q8_0", "--device", "gpu"]),
        ("wcpp_medium_q8_0_gpu", W + ["--model", "medium", "--quant", "q8_0", "--device", "gpu"]),
    ],
}

GPU_T = W + ["--model", "large-v3-turbo", "--quant", "q4_0", "--device", "gpu"]
CPU_S = W + ["--model", "small", "--quant", "q8_0", "--device", "cpu"]
SETS["finais"] = [
    ("gpu_turbo_q4_sil700", GPU_T + ["--silence-ms", "700"]),
    ("gpu_turbo_q4_sil500", GPU_T + ["--silence-ms", "500"]),
    ("cpu_small_q8_sil700", CPU_S + ["--silence-ms", "700"]),
]
SETS["veredito"] = [
    ("final_gpu_turbo_q4", GPU_T + ["--silence-ms", "700"]),
    ("final_cpu_small_q8", CPU_S + ["--silence-ms", "700"]),
]
SETS["veredito_atlas"] = SETS["veredito"]
SETS["ajustes"] = [
    # um fator por vez, sobre os dois candidatos
    ("gpu_turbo_q4_beam5", GPU_T + ["--beam", "5"]),
    ("gpu_turbo_q4_ctx_auto", GPU_T + ["--audio-ctx", "-1"]),
    ("gpu_turbo_q4_sil500", GPU_T + ["--silence-ms", "500"]),
    ("gpu_turbo_q4_ganho10", GPU_T + ["--max-gain", "10"]),
    ("gpu_turbo_q4_nofa", GPU_T + ["--no-flash-attn"]),
    ("cpu_small_q8_beam5", CPU_S + ["--beam", "5"]),
    ("cpu_small_q8_ctx_auto", CPU_S + ["--audio-ctx", "-1"]),
    ("cpu_small_q8_t4", CPU_S + ["--cpu-threads", "4"]),
    ("cpu_small_q8_t12", CPU_S + ["--cpu-threads", "12"]),
    ("cpu_small_q8_sil500", CPU_S + ["--silence-ms", "500"]),
    ("cpu_small_q8_ganho10", CPU_S + ["--max-gain", "10"]),
    ("cpu_small_q5_0", W + ["--model", "small", "--quant", "q5_0", "--device", "cpu"]),
    ("cpu_base_q8_ctx_auto", W + ["--model", "base", "--quant", "q8_0", "--device", "cpu", "--audio-ctx", "-1"]),
]


def run(label: str, args: list[str], split: str, manifest: str, extra: list[str]) -> dict:
    cmd = [sys.executable, str(ROOT / "tools" / "benchmark.py"), "--manifest", manifest, "--split", split,
           "--label", label, *args, *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=False)
    match = re.search(r"salvo em (.+)$", proc.stdout, re.MULTILINE)
    if proc.returncode != 0 or not match:
        return {"label": label, "erro": (proc.stderr or proc.stdout)[-600:]}
    r = json.loads((Path(match[1].strip()) / "resultado.json").read_text(encoding="utf-8"))
    c, q = r.get("comandos", {}), r.get("sem_ativacao_total", {})
    iso = r.get("ativacao_isolada", {})
    row = {"label": label, "pasta": match[1].strip(),
           "cmd_n": c.get("n"), "ativou": c.get("ativou"), "certos": c.get("certos"),
           "errados_exec": c.get("comandos_errados_executados"), "fragmentados": c.get("fragmentados"),
           "inline_certos": c.get("por_forma", {}).get("inline", {}).get("certos"),
           "inline_n": c.get("por_forma", {}).get("inline", {}).get("n"),
           "duas_certos": c.get("por_forma", {}).get("duas_etapas", {}).get("certos"),
           "duas_n": c.get("por_forma", {}).get("duas_etapas", {}).get("n"),
           "lat_p50": c.get("latencia_p50_s"), "lat_p95": c.get("latencia_p95_s"),
           "lat_p99": c.get("latencia_p99_s"), "lat_max": c.get("latencia_max_s"),
           "fa_quase": q.get("ativacoes_falsas"), "quase_n": q.get("n"),
           "iso_ativou": iso.get("ativou"), "iso_n": iso.get("n"),
           "ram_mb": r.get("memoria_pico_mb"), "carga_s": r.get("carga_modelos_s"),
           "dispositivo": r["config"].get("dispositivo")}
    for cat in ("ditado", "numeros", "homofonos", "tecnicos"):
        s = r.get(cat) or {}
        row[f"{cat}_erros"] = s.get("erros")
        row[f"{cat}_palavras"] = s.get("palavras")
        row[f"{cat}_wer"] = s.get("wer")
        row[f"{cat}_cer"] = s.get("cer")
        if cat == "tecnicos":
            row["termos"] = f"{s.get('termos_ok')}/{s.get('termos')}"
    words = sum(row[f"{c}_palavras"] or 0 for c in ("ditado", "numeros", "homofonos", "tecnicos"))
    errors = sum(row[f"{c}_erros"] or 0 for c in ("ditado", "numeros", "homofonos", "tecnicos"))
    row["frases_wer"] = round(errors / words, 4) if words else None
    row["frases_erros"] = errors
    row["frases_palavras"] = words
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    from jarvix.config import DATA_DIR

    parser.add_argument("--manifest", default=str(DATA_DIR / "bench" / "dataset" / "manifest.csv"))
    parser.add_argument("--split", default="dev", choices=("dev", "teste", "todos"))
    parser.add_argument("--set", default="candidatos", choices=sorted(SETS))
    parser.add_argument("--only", help="regex nos labels")
    parser.add_argument("--extra", default="", help="argumentos extras para todas (entre aspas)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    rows = []
    for label, conf in SETS[args.set]:
        if args.only and not re.search(args.only, label):
            continue
        row = run(label, conf, args.split, args.manifest, args.extra.split())
        rows.append(row)
        if "erro" in row:
            print(f"{label}: FALHOU {row['erro']}", flush=True)
            continue
        print(f"{label:30s} cmd {row['certos']}/{row['cmd_n']} (inline {row['inline_certos']}/{row['inline_n']}, "
              f"2 etapas {row['duas_certos']}/{row['duas_n']}) ativou {row['ativou']} errados_exec "
              f"{row['errados_exec']} frag {row['fragmentados']} | lat p50 {row['lat_p50']} p95 {row['lat_p95']} | "
              f"FA {row['fa_quase']}/{row['quase_n']} | frases {row['frases_erros']}/{row['frases_palavras']} "
              f"(WER {row['frases_wer']}) termos {row['termos']} | {row['dispositivo']}", flush=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    print(f"tabela em {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
