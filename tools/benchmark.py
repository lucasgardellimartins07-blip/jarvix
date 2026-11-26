"""Benchmark offline do reconhecimento: WER, CER, tempo e memória.

Passa WAVs gravados pelo MESMO caminho do Jarvix (Transcriber do jarvix/stt.py
e, no modo stream, o SpeechSegmenter do jarvix/vad.py) e compara o texto com
uma transcrição de referência. Não executa comando nenhum, não acessa a rede
(o modelo precisa já estar em models/; prepare com tools/warmup.py --model NOME).

Modos:
  files   cada WAV é transcrito como está (reproduz exatamente uma gravação
          feita pelo tools/transcribe.py)
  stream  os WAVs são emendados e re-segmentados pelo VAD com a configuração
          pedida — é o modo para testar segmentação, VAD e silêncio

Exemplos (troque um fator por vez):
    .venv\\Scripts\\python tools\\benchmark.py --ref bench\\referencia_ditado_01.txt ^
        --wav logs\\transcricoes\\2026-11-24_19-49-02\\*.wav --label A_baseline
    ... --mode stream --profile ditado --label seg_legado
    ... --mode stream --profile ditado --cut-search-ms 3000 --label seg_pausa
    ... --beam 5 --label beam5
    ... --model medium --label medium

Saída em logs/benchmark/<data_hora>_<label>/ (resultado.json, segmentos.csv,
texto.txt) e uma linha a mais em logs/benchmark/resumo.csv para comparar.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import dataclasses
import glob
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvix.asr_eval import cer, describe_errors, wer  # noqa: E402
from jarvix.config import LOGS_DIR, apply_profile, load_settings  # noqa: E402

SAMPLE_RATE = 16000


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--wav", nargs="+", metavar="ARQUIVO", help="WAVs (aceita curinga).")
    p.add_argument("--ref", help="Arquivo .txt com a transcrição de referência.")
    p.add_argument("--manifest", help="manifest.csv do tools/record_dataset.py (avalia comandos, "
                                      "ativações falsas, WER por categoria e latência).")
    p.add_argument("--split", choices=("dev", "teste", "todos"), default="dev",
                   help="Com --manifest: quais itens (padrão dev; 'teste' só para o veredito).")
    p.add_argument("--categorias", help="Com --manifest: lista separada por vírgula.")
    p.add_argument("--ambientes", help="Com --manifest: só estes ambientes (vírgula).")
    p.add_argument("--wake-model", help="Com --manifest: modelo da palavra de ativação (padrão stt.wake_model).")
    p.add_argument("--activation-config", help="Com --manifest: YAML com 'activation:' (ex.: "
                                               "bench/roteiros/ativacao_jarvix.yaml). Padrão: o da palavra das gravações.")
    p.add_argument("--ditado-config", choices=("perfil", "comando"), default="perfil",
                   help="Com --manifest: ditados com o perfil 'ditado' (padrão) ou com a config de comandos.")
    p.add_argument("--ditado-model", help="Com --manifest: modelo do ditado (padrão: o mesmo dos comandos).")
    p.add_argument("--ditado-quant", help="Com --manifest: quantização do ditado (padrão: a mesma).")
    p.add_argument("--legado-retranscrever", action="store_true",
                   help="Com --manifest: simula o comportamento antigo (retranscrevia o comando "
                        "inline mesmo com o mesmo modelo).")
    p.add_argument("--mode", choices=("files", "stream"), default="files")
    p.add_argument("--label", default="", help="Nome curto do experimento.")
    p.add_argument("--profile", help="Perfil do settings.yaml (ex.: ditado).")
    p.add_argument("--model", help="tiny, base, small, medium, large-v3-turbo...")
    p.add_argument("--beam", type=int)
    p.add_argument("--performance", choices=("auto", "economico", "equilibrado", "alta_precisao", "manual"),
                   help="stt.performance (aplicado antes de --profile e dos demais ajustes)")
    p.add_argument("--backend", choices=("whispercpp",), help="stt.backend (só whispercpp; o faster-whisper "
                                                                  "foi removido, os resultados antigos ficam em logs/benchmark)")
    p.add_argument("--quant", help="whispercpp: f16, q8_0, q5_1, q5_0, q4_0...")
    p.add_argument("--audio-ctx", type=int, help="whispercpp: 0 = janela inteira, -1 = proporcional à fala")
    p.add_argument("--gpu-device", type=int, help="whispercpp: índice da GPU (-1 = automático)")
    p.add_argument("--no-flash-attn", action="store_true", help="whispercpp: desliga o flash attention")
    p.add_argument("--device", choices=("cpu", "cuda", "auto", "gpu", "vulkan"))
    p.add_argument("--cpu-threads", type=int)
    p.add_argument("--hotwords")
    p.add_argument("--no-hotwords", action="store_true")
    p.add_argument("--prompt", help="initial_prompt do Whisper.")
    p.add_argument("--empty-retry-ms", type=int,
                   help="stt.empty_retry_lead_ms (retentativa de trecho longo que volta vazio; 0 = desliga).")
    p.add_argument("--vad", type=float, help="audio.vad_threshold (modo stream).")
    p.add_argument("--max-gain", type=float, help="audio.max_gain (teto do ganho automático).")
    p.add_argument("--silence-ms", type=int, help="audio.silence_ms (modo stream).")
    p.add_argument("--max-speech-ms", type=int, help="audio.max_speech_ms (modo stream).")
    p.add_argument("--cut-search-ms", type=int, help="audio.cut_search_ms (modo stream).")
    p.add_argument("--repeat", type=int, default=1, help="Repetições aquecidas para medir tempo (mediana).")
    p.add_argument("--save-segments", action="store_true", help="Grava os WAVs dos trechos (modo stream).")
    p.add_argument("--out", default=str(LOGS_DIR / "benchmark"))
    return p.parse_args()


# ------------------------------------------------------------- memória


def peak_memory_mb() -> float | None:
    """Pico de memória do processo (Windows). None em outro sistema."""
    if sys.platform != "win32":
        return None

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    from ctypes import wintypes

    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    get_info = kernel32.K32GetProcessMemoryInfo
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    if not get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return None
    return counters.PeakWorkingSetSize / 2**20


# --------------------------------------------------------------- áudio


def load_wavs(patterns: list[str]) -> list[tuple[str, np.ndarray]]:
    from jarvix.audio_io import read_audio as decode_audio

    paths: list[str] = []
    for pattern in patterns:
        paths.extend(sorted(glob.glob(pattern)) or [pattern])
    out = []
    for path in paths:
        if not Path(path).is_file():
            raise SystemExit(f"Arquivo não encontrado: {path}")
        out.append((Path(path).name, decode_audio(path, sampling_rate=SAMPLE_RATE)))
    if not out:
        raise SystemExit("Nenhum WAV informado.")
    return out


@dataclasses.dataclass
class Piece:
    name: str
    audio: np.ndarray
    forced_cut: bool = False
    cut_in_speech: bool = False
    # Espera depois do último bloco de fala até o trecho ser fechado
    # (silêncio que o VAD aguardou + o que foi carregado adiante).
    wait_after_speech_s: float = 0.0


def segment_stream(wavs: list[tuple[str, np.ndarray]], audio_settings) -> list[Piece]:  # noqa: ANN001
    from jarvix.vad import SpeechSegmenter

    block_s = audio_settings.block_size / SAMPLE_RATE
    stream = np.concatenate([a for _, a in wavs]).astype(np.float32)
    usable = len(stream) // audio_settings.block_size * audio_settings.block_size
    segmenter = SpeechSegmenter(audio_settings)
    pieces: list[Piece] = []

    def emit(audio: np.ndarray | None) -> None:
        if audio is None:
            return
        cut = segmenter.last_cut
        wait = (cut.trailing_silence_blocks + cut.carried_blocks) * block_s if cut else 0.0
        pieces.append(Piece(f"seg{len(pieces) + 1:03d}", audio, bool(cut and cut.forced),
                            bool(cut and cut.in_speech), wait))

    for start in range(0, usable, audio_settings.block_size):
        emit(segmenter.push(np.ascontiguousarray(stream[start:start + audio_settings.block_size])))
    emit(segmenter.flush())
    return pieces


# ------------------------------------------------------------------ main


def configure(args: argparse.Namespace):  # noqa: ANN201
    """Settings + overrides da linha de comando (um fator por vez)."""
    settings = load_settings()
    if args.performance:
        from jarvix import performance

        settings.stt.performance = args.performance
        settings, resolved = performance.apply(settings)
        print(f"perfil de desempenho: {resolved.name} ({resolved.target or 'manual'}) — {resolved.reason}")
    if args.profile:
        settings = apply_profile(settings, args.profile)

    stt, audio = settings.stt, settings.audio
    model_name = args.model or stt.command_model
    overrides = {
        "beam_size": args.beam, "device": args.device,
        "cpu_threads": args.cpu_threads, "initial_prompt": args.prompt,
        "empty_retry_lead_ms": args.empty_retry_ms, "backend": args.backend,
        "quant": None if args.quant is None else ("" if args.quant == "f16" else args.quant),
        "audio_ctx": args.audio_ctx, "gpu_device": args.gpu_device,
        "flash_attn": False if args.no_flash_attn else None,
    }
    stt = dataclasses.replace(stt, **{k: v for k, v in overrides.items() if v is not None})
    if args.no_hotwords:
        stt = dataclasses.replace(stt, hotwords=None)
    elif args.hotwords is not None:
        stt = dataclasses.replace(stt, hotwords=args.hotwords)
    audio_overrides = {"max_gain": args.max_gain, "vad_threshold": args.vad, "silence_ms": args.silence_ms,
                       "max_speech_ms": args.max_speech_ms, "cut_search_ms": args.cut_search_ms}
    audio = dataclasses.replace(audio, **{k: v for k, v in audio_overrides.items() if v is not None})
    return settings, stt, audio, model_name


def main() -> int:  # noqa: PLR0915
    args = parse_args()
    if args.manifest:
        from benchmark_manifest import run_manifest

        return run_manifest(args, *configure(args))
    if not args.wav or not args.ref:
        raise SystemExit("Informe --wav e --ref (ou --manifest).")
    settings, stt, audio, model_name = configure(args)

    reference = Path(args.ref).read_text(encoding="utf-8").strip()
    wavs = load_wavs(args.wav)

    if args.mode == "files":
        pieces = [Piece(name, a) for name, a in wavs]
    else:
        pieces = segment_stream(wavs, audio)
    total_audio = sum(len(p.audio) for p in pieces) / SAMPLE_RATE

    # Offline sempre: o Transcriber só lê models/ e falha se o modelo faltar.
    from jarvix import stt as stt_module

    from perf_sampler import PerfSampler, vram_used_mb

    vram_before = vram_used_mb()
    started = time.perf_counter()
    try:
        transcriber = stt_module.create_transcriber(model_name, stt)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Não consegui carregar o modelo '{model_name}': {exc}") from exc
    load_s = time.perf_counter() - started

    precision = stt.quant or "f16"
    print(f"[{args.label or 'sem label'}] {transcriber.describe()} | {precision} | "
          f"beam {stt.beam_size} | threads {stt.cpu_threads or 'padrão'} | hotwords {stt.hotwords or '-'} | "
          f"prompt {'sim' if stt.initial_prompt else '-'}")
    if args.mode == "stream":
        print(f"  stream: VAD {audio.vad_threshold}, silêncio {audio.silence_ms} ms, máx {audio.max_speech_ms} ms, "
              f"busca de pausa {audio.cut_search_ms} ms -> {len(pieces)} trechos")
    print(f"  modelo carregado em {load_s:.1f}s; {total_audio:.1f}s de áudio")

    # Primeira passada = "fria" no sentido de primeira inferência após carregar.
    rows = []
    run_totals: list[float] = []
    texts: list[str] = []
    perf = PerfSampler()
    perf.__enter__()
    for run in range(max(1, args.repeat)):
        run_total = 0.0
        for piece in pieces:
            t0 = time.perf_counter()
            result = transcriber.transcribe_detailed(piece.audio)
            elapsed = time.perf_counter() - t0
            run_total += elapsed
            if run == 0:
                texts.append(result.text)
                rows.append({
                    "trecho": piece.name, "duracao_s": round(len(piece.audio) / SAMPLE_RATE, 3),
                    "corte_forcado": piece.forced_cut, "corte_na_fala": piece.cut_in_speech,
                    "texto": result.text, "texto_bruto": result.raw_text,
                    "descartado_por": result.discard_reason,
                    "avg_logprob": [round(s.avg_logprob, 3) for s in result.segments],
                    "no_speech_prob": [round(s.no_speech_prob, 3) for s in result.segments],
                    "inferencia_s": [round(elapsed, 3)],
                    "espera_vad_s": round(piece.wait_after_speech_s, 3),
                })
            else:
                rows[pieces.index(piece)]["inferencia_s"].append(round(elapsed, 3))
        run_totals.append(run_total)
    vram_after = vram_used_mb()
    perf.__exit__(None, None, None)

    hypothesis = " ".join(t for t in texts if t).strip()
    w = wer(reference, hypothesis)
    c = cer(reference, hypothesis)
    infer_s = statistics.median(run_totals)
    per_piece_median = [statistics.median(r["inferencia_s"]) for r in rows]
    latencies = [r["espera_vad_s"] + m for r, m in zip(rows, per_piece_median)] if args.mode == "stream" else []

    summary = {
        "label": args.label, "quando": datetime.now().isoformat(timespec="seconds"),
        "modo": args.mode, "wavs": [n for n, _ in wavs],
        "config": {
            "modelo": model_name, "dispositivo": transcriber.device,
            "beam_size": stt.beam_size, "cpu_threads": stt.cpu_threads, "language": stt.language,
            "temperature": 0.0, "hotwords": stt.hotwords, "initial_prompt": stt.initial_prompt,
            "min_avg_logprob": stt.min_avg_logprob, "profile": args.profile, "backend": stt.backend,
            "quant": stt.quant, "audio_ctx": stt.audio_ctx, "descricao": transcriber.describe(),
            "empty_retry_lead_ms": stt.empty_retry_lead_ms,
            "audio": dataclasses.asdict(audio) if args.mode == "stream" else None,
        },
        "trechos": len(pieces), "cortes_forcados": sum(p.forced_cut for p in pieces),
        "cortes_dentro_da_fala": sum(p.cut_in_speech for p in pieces),
        "audio_s": round(total_audio, 2), "carga_modelo_s": round(load_s, 2),
        "inferencia_total_s": round(infer_s, 2), "inferencia_primeira_passada_s": round(run_totals[0], 2),
        "rtf": round(infer_s / total_audio, 3) if total_audio else None,
        "latencia_fim_fala_mediana_s": round(statistics.median(latencies), 2) if latencies else None,
        "latencia_fim_fala_max_s": round(max(latencies), 2) if latencies else None,
        "memoria_pico_mb": round(peak_memory_mb() or 0, 0) or None,
        "vram_modelo_mb": {k: vram_after[k] - vram_before.get(k, 0) for k in vram_after} or None,
        **perf.result(),
        "palavras_ref": w.ref_count, "substituicoes": w.substitutions, "delecoes": w.deletions,
        "insercoes": w.insertions, "wer": round(w.rate, 4), "cer": round(c.rate, 4),
        "erros": describe_errors(w), "texto": hypothesis, "segmentos": rows,
    }

    out_root = Path(args.out)
    folder = out_root / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{args.label or 'run'}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "resultado.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "texto.txt").write_text(hypothesis + "\n", encoding="utf-8")
    with open(folder / "segmentos.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["trecho", "duracao_s", "corte_forcado", "corte_na_fala", "inferencia_s", "texto"])
        for r, m in zip(rows, per_piece_median):
            writer.writerow([r["trecho"], r["duracao_s"], r["corte_forcado"], r["corte_na_fala"], m, r["texto"]])
    if args.save_segments and args.mode == "stream":
        from scipy.io import wavfile

        for piece in pieces:
            pcm = (np.clip(piece.audio, -1, 1) * 32767).astype(np.int16)
            wavfile.write(folder / f"{piece.name}.wav", SAMPLE_RATE, pcm)

    resumo = out_root / "resumo.csv"
    new = not resumo.exists()
    with open(resumo, "a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        keys = ["quando", "label", "modo", "trechos", "cortes_dentro_da_fala", "wer", "cer", "substituicoes",
                "delecoes", "insercoes", "audio_s", "inferencia_total_s", "rtf", "latencia_fim_fala_mediana_s",
                "carga_modelo_s", "memoria_pico_mb"]
        if new:
            writer.writerow(keys + ["modelo", "beam", "threads", "hotwords", "prompt", "pasta", "motor", "vram_mb",
                                    "cpu_nucleos", "gpu_pct_media"])
        cfg = summary["config"]
        vram = summary["vram_modelo_mb"]
        writer.writerow([summary[k] for k in keys] + [cfg["modelo"], cfg["beam_size"], cfg["cpu_threads"],
                                                      cfg["hotwords"] or "", "sim" if cfg["initial_prompt"] else "",
                                                      folder.name, cfg["descricao"],
                                                      max(vram.values()) if vram else "",
                                                      summary["cpu_nucleos_media"], summary["gpu_pct_media"]])

    print(f"  WER {w.rate * 100:.2f}% ({w.errors}/{w.ref_count}: S{w.substitutions} D{w.deletions} "
          f"I{w.insertions}) | CER {c.rate * 100:.2f}%")
    print(f"  inferência {infer_s:.1f}s (1ª passada {run_totals[0]:.1f}s) | RTF {summary['rtf']} | "
          f"carga {load_s:.1f}s | RAM pico {summary['memoria_pico_mb']} MB | VRAM {summary['vram_modelo_mb']} | "
          f"CPU {summary['cpu_nucleos_media']} núcleos | GPU média {summary['gpu_pct_media']}% pico "
          f"{summary['gpu_pct_pico']}%")
    if latencies:
        print(f"  latência fim da fala -> texto: mediana {summary['latencia_fim_fala_mediana_s']}s, "
              f"máx {summary['latencia_fim_fala_max_s']}s | cortes forçados {summary['cortes_forcados']} "
              f"(dentro da fala: {summary['cortes_dentro_da_fala']})")
    for line in summary["erros"]:
        print(f"    {line}")
    print(f"  salvo em {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
