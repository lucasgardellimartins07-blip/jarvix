"""Mostra só o que o Whisper transcreve, sem executar comando nenhum.

Usa o mesmo caminho do Jarvix (microfone com ganho -> VAD -> Whisper com as
mesmas opções do settings.yaml), então o texto que aparece aqui é o texto que
o Jarvix receberia. Cada frase vira um .wav, para você passar exatamente o
mesmo áudio em outras ferramentas e comparar.

Ler um texto longo (comparar com outras ferramentas de transcrição):
    .venv\\Scripts\\python tools\\transcribe.py --ditado
    -> leia o texto, aperte Ctrl+C no fim e copie o "Texto completo".

Microfone (fala, pausa, ele transcreve; Ctrl+C para sair):
    .venv\\Scripts\\python tools\\transcribe.py
    .venv\\Scripts\\python tools\\transcribe.py --model small --model medium   (lado a lado)
    .venv\\Scripts\\python tools\\transcribe.py --beam 5 --no-hotwords
    .venv\\Scripts\\python tools\\transcribe.py --comando        (+ qual comando casaria)

Arquivos de áudio (wav, mp3, m4a, ogg...), em vez do microfone:
    .venv\\Scripts\\python tools\\transcribe.py --file gravacao1.wav gravacao2.mp3
    .venv\\Scripts\\python tools\\transcribe.py --file logs\\transcricoes\\2026-11-24_19-30-00\\*.wav

Saída gravada em logs/transcricoes/<data_hora>/:
    001.wav, 002.wav...   o áudio de cada frase (16 kHz mono, como o Whisper recebe)
    transcricoes.csv      arquivo; duração; modelo; texto; tempo; confiança...
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import glob
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import LOGS_DIR, apply_profile, load_settings  # noqa: E402

SAMPLE_RATE = 16000


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mostra o que o Whisper transcreve, sem executar comandos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--model", action="append", metavar="NOME",
                        help="tiny, base, small, medium, large-v3... Repita para comparar "
                             "(padrão: stt.command_model do settings.yaml).")
    parser.add_argument("--beam", type=int, help="beam_size (padrão: o do settings.yaml). 5 = mais preciso, mais lento.")
    parser.add_argument("--hotwords", help="Troca as hotwords (padrão: as do settings.yaml).")
    parser.add_argument("--no-hotwords", action="store_true", help="Desliga as hotwords para comparar.")
    parser.add_argument("--file", nargs="+", metavar="ARQUIVO", help="Transcreve arquivos em vez do microfone.")
    parser.add_argument("--ditado", action="store_true",
                        help="Para ler um texto longo: usa o perfil 'ditado' do settings.yaml (pausas de "
                             "até 1,5 s, trechos de até 30 s cortados numa pausa) e no fim junta tudo "
                             "num texto só (para colar e comparar).")
    parser.add_argument("--profile", metavar="NOME", help="Aplica um perfil da seção 'profiles' do settings.yaml.")
    parser.add_argument("--comando", action="store_true", help="Mostra também qual comando casaria (sem executar).")
    parser.add_argument("--no-save", action="store_true", help="Não grava .wav nem .csv.")
    return parser.parse_args()


# ------------------------------------------------------------------ saída


class Recorder:
    """Grava o .wav de cada frase e uma linha por modelo no CSV."""

    def __init__(self, enabled: bool, save_audio: bool) -> None:
        self.enabled = enabled
        self.save_audio = save_audio
        self.folder: Path | None = None
        self._csv = None
        self._writer = None
        if enabled:
            self.folder = LOGS_DIR / "transcricoes" / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            self.folder.mkdir(parents=True, exist_ok=True)
            self._csv = open(self.folder / "transcricoes.csv", "w", newline="", encoding="utf-8-sig")
            # ";" porque o Excel em português espera ponto e vírgula.
            self._writer = csv.writer(self._csv, delimiter=";")
            self._writer.writerow([
                "arquivo", "duracao_s", "modelo", "beam", "hotwords", "texto_jarvix",
                "texto_bruto", "descartado_por", "tempo_transcricao_s", "confianca_media",
            ])

    def save_wav(self, index: int, audio: np.ndarray) -> str:
        if not (self.enabled and self.save_audio and self.folder):
            return ""
        from scipy.io import wavfile

        name = f"{index:03d}.wav"
        pcm = np.clip(audio, -1.0, 1.0)
        wavfile.write(self.folder / name, SAMPLE_RATE, (pcm * 32767).astype(np.int16))
        return name

    def row(self, *values: object) -> None:
        if self._writer:
            self._writer.writerow(values)
            self._csv.flush()

    def close(self) -> None:
        if self._csv:
            self._csv.close()


# Texto de cada modelo, frase a frase, para o "Texto completo" do final.
full_text: dict[str, list[str]] = {}


def show(index: int, label: str, audio: np.ndarray, transcribers, recorder: Recorder,
         matcher, settings) -> None:
    duration = len(audio) / SAMPLE_RATE
    print(f"\n#{index:03d}  {label}  ({duration:.1f}s de áudio)")
    for name, transcriber in transcribers:
        started = time.monotonic()
        result = transcriber.transcribe_detailed(audio)
        elapsed = time.monotonic() - started

        confidences = [seg.avg_logprob for seg in result.segments]
        confidence = sum(confidences) / len(confidences) if confidences else float("nan")
        tag = f"[{name}]" if len(transcribers) > 1 else ""
        if result.text:
            full_text.setdefault(name, []).append(result.text)

        if result.text:
            print(f"  {tag} \"{result.text}\"   ({elapsed:.1f}s, confiança {confidence:.2f})")
        else:
            print(f"  {tag} (o Jarvix não usaria nada: {result.discard_reason or 'vazio'})   ({elapsed:.1f}s)")
        # Mostra o texto bruto quando o Jarvix descartou algum pedaço.
        if result.raw_text and result.raw_text != result.text:
            print(f"      Whisper escreveu: \"{result.raw_text}\"")
            for seg in result.segments:
                if seg.discarded:
                    print(f"      descartado: \"{seg.text}\" — {seg.discard_reason}")

        if matcher is not None and result.text:
            from jarvix.wakeword import WakeWordDetector

            wake = WakeWordDetector.from_settings(settings).detect(result.text)
            command_text = wake.remainder if wake and wake.remainder else result.text
            match = matcher.match(command_text)
            prefix = f"com '{settings.activation.word}', " if wake else ""
            if match:
                slots = "  ".join(f'{k}="{v}"' for k, v in match.slots.items())
                print(f"      comando: {prefix}{match.command.id} (nota {match.score:.0f}) {slots}")
            else:
                print(f"      comando: {prefix}nenhum casou")

        recorder.row(
            label, f"{duration:.2f}", name, transcriber.settings.beam_size,
            transcriber.settings.hotwords or "", result.text, result.raw_text,
            result.discard_reason, f"{elapsed:.2f}", f"{confidence:.2f}",
        )


# --------------------------------------------------------------- fontes


def from_files(patterns: list[str], transcribers, recorder, matcher, settings) -> None:
    from jarvix.audio_io import read_audio as decode_audio  # WAV; mp3/m4a com o PyAV opcional

    paths: list[str] = []
    for pattern in patterns:
        paths.extend(sorted(glob.glob(pattern)) or [pattern])
    for index, path in enumerate(paths, start=1):
        if not Path(path).is_file():
            print(f"\n#{index:03d}  {path}: arquivo não encontrado")
            continue
        audio = decode_audio(path, sampling_rate=SAMPLE_RATE)
        show(index, Path(path).name, audio, transcribers, recorder, matcher, settings)


def from_microphone(settings, transcribers, recorder, matcher) -> None:
    from jarvix.audio import Microphone
    from jarvix.vad import SpeechSegmenter

    # A fila guarda o áudio que chega enquanto o Whisper transcreve. O padrão
    # (250 blocos = 8 s) basta para comandos, mas um trecho de 30 s com beam 5
    # ou modelo maior pode levar mais que isso, e o excedente seria descartado.
    # 120 s de fila custam ~4 MB.
    block_s = settings.audio.block_size / settings.audio.sample_rate
    queued = max(250, round(120 / block_s))
    mic = Microphone(
        sample_rate=settings.audio.sample_rate,
        block_size=settings.audio.block_size,
        max_queued_blocks=queued,
        input_channel=settings.audio.input_channel,
        gain=settings.audio.gain,
        max_gain=settings.audio.max_gain,
    )
    segmenter = SpeechSegmenter(settings.audio)
    mic.start()
    print("\nOuvindo. Fale uma frase e faça uma pausa. Ctrl+C para sair.")
    print("(Nada é executado: é só para ver o que o Whisper escreve.)")
    index = 0
    try:
        for block in mic.blocks(timeout=0.2):
            if block is None:
                continue
            utterance = segmenter.push(block)
            if utterance is None:
                continue
            index += 1
            name = recorder.save_wav(index, utterance)
            # Enquanto transcreve, o microfone continua guardando áudio na
            # fila; ao voltar, o VAD pega do ponto em que parou.
            show(index, name or f"frase {index}", utterance, transcribers, recorder, matcher, settings)
    finally:
        mic.stop()
        if mic.dropped:
            print(f"\nATENÇÃO: {mic.dropped} blocos de áudio ({mic.dropped * block_s:.1f}s) foram "
                  "descartados porque a transcrição ficou para trás. O texto acima tem buracos.")


# ------------------------------------------------------------------ main


def main() -> int:
    args = parse_args()
    settings = load_settings()
    from jarvix import performance

    settings, _ = performance.apply(settings)
    profile = args.profile or ("ditado" if args.ditado else None)
    if profile:
        settings = apply_profile(settings, profile)

    stt = settings.stt
    if args.beam:
        stt = dataclasses.replace(stt, beam_size=args.beam)
    if args.no_hotwords:
        stt = dataclasses.replace(stt, hotwords=None)
    elif args.hotwords is not None:
        stt = dataclasses.replace(stt, hotwords=args.hotwords)

    names = args.model or [settings.stt.command_model]
    print("Configuração:")
    if profile:
        print(f"  perfil: {profile}")
    print(f"  modelo(s): {', '.join(names)} | beam {stt.beam_size} | {stt.quant or 'f16'} | "
          f"threads {stt.cpu_threads or 'padrão'} | idioma {stt.language} | hotwords: {stt.hotwords or '(nenhuma)'}")
    if not args.file:
        print(f"  microfone: ganho {settings.audio.gain}, VAD {settings.audio.vad_threshold}, "
              f"silêncio {settings.audio.silence_ms} ms, trecho máx {settings.audio.max_speech_ms} ms, "
              f"corte na pausa {settings.audio.cut_search_ms} ms")

    from jarvix.stt import create_transcriber

    transcribers = []
    for name in names:
        print(f"  carregando o modelo '{name}'... (offline: só de models/; prepare modelos novos com tools/warmup.py --model NOME)")
        transcribers.append((name, create_transcriber(name, stt)))

    matcher = None
    if args.comando:
        from jarvix.config import load_commands
        from jarvix.intents import IntentMatcher

        matcher = IntentMatcher(load_commands(), settings.behavior.intent_threshold)

    recorder = Recorder(enabled=not args.no_save, save_audio=not args.file)
    if recorder.folder:
        print(f"  gravando em: {recorder.folder}")

    try:
        if args.file:
            from_files(args.file, transcribers, recorder, matcher, settings)
        else:
            from_microphone(settings, transcribers, recorder, matcher)
    except KeyboardInterrupt:
        print("\nEncerrado.")
    finally:
        recorder.close()
        if args.ditado or args.file:
            for name, parts in full_text.items():
                joined = " ".join(parts)
                print(f"\n===== Texto completo ({name}) =====\n{joined}")
                if recorder.folder:
                    (recorder.folder / f"texto_completo_{name}.txt").write_text(joined + "\n", encoding="utf-8")
        if recorder.folder:
            print(f"Transcrições salvas em: {recorder.folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
