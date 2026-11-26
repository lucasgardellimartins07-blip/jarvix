"""Qualidade da captura: ganho do microfone, ruído de fundo e saturação.

Analisa gravações BRUTAS (as do tools/record_dataset.py, ou uma gravação nova
do microfone padrão) e simula, bloco a bloco, o mesmo ganho automático e o
mesmo VAD do assistente. Para cada arquivo mostra:

  * pico e saturação do sinal bruto (o que o Windows entrega);
  * ruído de fundo (blocos sem fala) e nível da fala, em dBFS, e a relação
    fala/ruído;
  * o ganho que o Jarvix aplicaria: mediana, máximo, quanto tempo ficou no
    teto e qual era o ganho no INÍCIO de cada fala;
  * saturação DEPOIS do ganho, no geral e nos primeiros 300 ms de cada fala
    que vem depois de silêncio (o "Jarvix" estourado);
  * quantos blocos de ruído o VAD tomou por fala.

    .venv\\Scripts\\python tools\\capture_check.py --manifest bench\\dataset\\manifest.csv
    .venv\\Scripts\\python tools\\capture_check.py --gravar 20          (grava 20 s agora)
    .venv\\Scripts\\python tools\\capture_check.py --manifest ... --max-gain 30 10 5

Com vários --max-gain, compara os tetos de ganho nas mesmas gravações (o
assistente usa 30). Nada aqui muda a configuração: é só medição.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.audio import _MAX_GAIN, _MIN_PEAK_TO_ADAPT, AutoGain, resolve_input_device  # noqa: E402
from jarvix.config import LOGS_DIR, load_settings  # noqa: E402

SAMPLE_RATE = 16000
BLOCK = 512
BLOCK_S = BLOCK / SAMPLE_RATE
CLIP = 0.999
ONSET_WINDOW_BLOCKS = round(0.3 / BLOCK_S)  # primeiros 300 ms da fala
SILENCE_BEFORE_ONSET_BLOCKS = round(1.0 / BLOCK_S)  # fala que vem depois de >= 1 s de silêncio


def db(x: float) -> float:
    return float(20 * np.log10(max(x, 1e-9)))


def load_raw(path: Path) -> np.ndarray:
    from scipy.io import wavfile

    rate, data = wavfile.read(path)
    if data.ndim > 1:
        data = data[:, 0]
    if np.issubdtype(data.dtype, np.integer):
        data = data.astype(np.float32) / np.iinfo(data.dtype).max
    if rate != SAMPLE_RATE:
        raise SystemExit(f"{path}: {rate} Hz (esperado {SAMPLE_RATE}).")
    return data.astype(np.float32)


def record_now(seconds: float, channel: int) -> np.ndarray:
    import sounddevice as sd

    device = resolve_input_device(None, SAMPLE_RATE, channel + 1)
    print(f"Gravando {seconds:.0f} s do microfone padrão (fale um pouco, faça silêncio um pouco)...")
    data = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=channel + 1, dtype="float32",
                  device=device)
    sd.wait()
    return data[:, channel].copy()


def analyze(raw: np.ndarray, gain_setting, vad_model, threshold: float, max_gain: float) -> dict:  # noqa: ANN001
    import torch

    n = len(raw) // BLOCK
    blocks = raw[: n * BLOCK].reshape(n, BLOCK)
    agc = AutoGain(gain_setting, max_gain=max_gain)
    vad_model.reset_states()
    gains = np.empty(n)
    probs = np.empty(n)
    clipped_after = np.empty(n, dtype=int)
    for i, block in enumerate(blocks):
        out = agc.process(block)
        gains[i] = agc.value
        clipped_after[i] = int(np.sum(np.abs(out) >= CLIP))
        probs[i] = float(vad_model(torch.from_numpy(out), SAMPLE_RATE).item())
    speech = probs >= threshold
    rms = np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1))
    peaks = np.max(np.abs(blocks), axis=1)

    onsets = []
    run = 0
    for i, is_speech in enumerate(speech):
        if is_speech:
            if run >= SILENCE_BEFORE_ONSET_BLOCKS:
                onsets.append(i)
            run = 0
        else:
            run += 1
    onset_clip = sum(int(clipped_after[i:i + ONSET_WINDOW_BLOCKS].sum()) for i in onsets)
    onset_gain = [float(gains[i]) for i in onsets]

    noise = rms[~speech]
    voice = rms[speech]
    return {
        "duracao_s": round(n * BLOCK_S, 1),
        "pico_bruto_dbfs": round(db(float(peaks.max(initial=0))), 1),
        "saturadas_bruto": int(np.sum(np.abs(raw) >= CLIP)),
        "ruido_dbfs": round(db(float(np.median(noise))), 1) if noise.size else None,
        "ruido_p90_dbfs": round(db(float(np.percentile(noise, 90))), 1) if noise.size else None,
        "fala_dbfs": round(db(float(np.median(voice))), 1) if voice.size else None,
        "snr_db": (round(db(float(np.median(voice))) - db(float(np.median(noise))), 1)
                   if voice.size and noise.size else None),
        "fala_pct": round(100 * float(speech.mean()), 1),
        "ganho_mediana": round(float(np.median(gains)), 1),
        "ganho_max": round(float(gains.max()), 1),
        "ganho_no_teto_pct": round(100 * float(np.mean(gains >= max_gain - 1e-6)), 1),
        "ganho_no_silencio_mediana": round(float(np.median(gains[~speech])), 1) if (~speech).any() else None,
        "ganho_inicio_fala": [round(g, 1) for g in onset_gain],
        "inicios_de_fala": len(onsets),
        "saturadas_apos_ganho": int(clipped_after.sum()),
        "saturadas_inicio_fala": onset_clip,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--manifest", help="manifest.csv do tools/record_dataset.py")
    parser.add_argument("--wav", nargs="*", default=[], help="WAVs brutos (16 kHz).")
    parser.add_argument("--gravar", type=float, help="Grava N segundos do microfone agora e analisa.")
    parser.add_argument("--max-gain", type=float, nargs="+", default=[_MAX_GAIN],
                        help=f"Teto(s) do ganho automático a comparar (assistente: {_MAX_GAIN:.0f}).")
    parser.add_argument("--ambientes", help="Com --manifest: só estes ambientes (vírgula).")
    parser.add_argument("--out", default=str(LOGS_DIR / "captura"))
    args = parser.parse_args()

    settings = load_settings()
    sources: list[tuple[str, str, np.ndarray]] = []  # (nome, ambiente, áudio)
    if args.manifest:
        from jarvix.dataset import read_manifest

        manifest = Path(args.manifest)
        wanted = {a.strip() for a in args.ambientes.split(",")} if args.ambientes else None
        for row in read_manifest(manifest):
            if wanted and row.ambiente not in wanted:
                continue
            sources.append((row.id, row.ambiente, load_raw(manifest.parent / row.arquivo)))
    for path in args.wav:
        sources.append((Path(path).name, "-", load_raw(Path(path))))
    if args.gravar:
        sources.append(("gravacao_agora", "agora", record_now(args.gravar, max(0, settings.audio.input_channel))))
    if not sources:
        raise SystemExit("Informe --manifest, --wav ou --gravar.")

    from jarvix.vad import load_vad_model

    vad_model = load_vad_model()

    gain_setting = settings.audio.gain
    print(f"Ganho configurado: {gain_setting} | teto(s) testado(s): {args.max_gain} | "
          f"piso de adaptação {_MIN_PEAK_TO_ADAPT} ({db(_MIN_PEAK_TO_ADAPT):.0f} dBFS) | VAD {settings.audio.vad_threshold}")
    rows = []
    for max_gain in args.max_gain:
        for name, ambient, audio in sources:
            result = {"arquivo": name, "ambiente": ambient, "teto_ganho": max_gain,
                      **analyze(audio, gain_setting, vad_model, settings.audio.vad_threshold, max_gain)}
            rows.append(result)

    header = (f"{'arquivo':28s} {'amb':10s} {'teto':>4s} {'pico':>6s} {'ruído':>6s} {'fala':>6s} {'SNR':>5s} "
              f"{'fala%':>5s} {'g.med':>5s} {'g.max':>5s} {'%teto':>5s} {'g.silên':>7s} {'sat.':>6s} {'sat.início':>10s}")
    print(header)
    for r in rows:
        def f(key: str, fmt: str = "{:6.1f}") -> str:
            return fmt.format(r[key]) if r[key] is not None else "     -"

        print(f"{r['arquivo'][:28]:28s} {r['ambiente'][:10]:10s} {r['teto_ganho']:4.0f} {f('pico_bruto_dbfs')} "
              f"{f('ruido_dbfs')} {f('fala_dbfs')} {f('snr_db', '{:5.1f}')} {r['fala_pct']:5.1f} "
              f"{r['ganho_mediana']:5.1f} {r['ganho_max']:5.1f} {r['ganho_no_teto_pct']:5.1f} "
              f"{f('ganho_no_silencio_mediana', '{:7.1f}')} {r['saturadas_apos_ganho']:6d} {r['saturadas_inicio_fala']:10d}")

    # Resumo por ambiente e teto: o que importa para decidir o ajuste.
    print("\nResumo por ambiente (medianas; saturação somada):")
    groups: dict[tuple[str, float], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["ambiente"], r["teto_ganho"]), []).append(r)
    for (ambient, max_gain), items in sorted(groups.items()):
        def med(key: str) -> str:
            values = [i[key] for i in items if i[key] is not None]
            return f"{np.median(values):.1f}" if values else "-"

        print(f"  {ambient:12s} teto {max_gain:4.0f}: {len(items):3d} arquivos | ruído {med('ruido_dbfs')} dBFS | "
              f"fala {med('fala_dbfs')} dBFS | SNR {med('snr_db')} dB | ganho no silêncio {med('ganho_no_silencio_mediana')}"
              f" | no teto {med('ganho_no_teto_pct')}% | saturação {sum(i['saturadas_apos_ganho'] for i in items)}"
              f" (início de fala {sum(i['saturadas_inicio_fala'] for i in items)}) | bruto saturado "
              f"{sum(i['saturadas_bruto'] for i in items)}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"captura_{datetime.now():%Y-%m-%d_%H-%M-%S}.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nDetalhes em {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
