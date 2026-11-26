"""Amostras das vozes offline (Piper e SAPI) para escolher a do Jarvix.

Gera um WAV por voz com as mesmas frases (respostas típicas do Jarvix), mede
o tempo de síntese e roda com a REDE BLOQUEADA neste processo: se alguma voz
tentasse acessar a internet, o script acusaria.

    .venv\\Scripts\\python tools\\tts_samples.py               (gera em logs/tts_amostras/)
    .venv\\Scripts\\python tools\\tts_samples.py --tocar       (gera e toca uma por uma)
    .venv\\Scripts\\python tools\\tts_samples.py --velocidade 1.1

Depois de escolher, ponha no config/settings.yaml:
    tts:
      engine: piper
      piper_voice: pt_BR-faber-medium
"""

from __future__ import annotations

import socket
import sys

attempts: list[str] = []


def _blocked(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
    attempts.append(repr(args[:2]))
    raise OSError("rede bloqueada pelo tts_samples")


socket.socket.connect = _blocked  # type: ignore[method-assign]
socket.create_connection = _blocked  # type: ignore[assignment]
socket.getaddrinfo = _blocked  # type: ignore[assignment]

import argparse  # noqa: E402
import dataclasses  # noqa: E402
import time  # noqa: E402
import wave  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import LOGS_DIR, load_settings  # noqa: E402

PHRASES = [
    "Pois não?",
    "Abrindo o YouTube.",
    "Ok, ativando o modo trabalho.",
    "Agora são 14 horas e 35 minutos.",
    "Em Curitiba, hoje: máxima de 23 graus, mínima de 12, com 60 por cento de chance de chuva.",
    "Tem certeza que quer desligar o computador?",
    "Desligando em quinze segundos. Diga Jarvix, cancelar desligamento, para abortar.",
    "Não entendi o comando.",
]


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            data = data[:: w.getnchannels()]
    return data, rate


def write_wav(path: Path, data: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.astype(np.int16).tobytes())


def sapi_to(text: str, path: Path, voice: str) -> None:
    import pyttsx3

    engine = pyttsx3.init()
    try:
        for v in engine.getProperty("voices"):
            if voice.lower() in v.name.lower():
                engine.setProperty("voice", v.id)
                break
        engine.save_to_file(text, str(path))
        engine.runAndWait()
    finally:
        engine.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Gera amostras das vozes offline.")
    parser.add_argument("--tocar", action="store_true")
    parser.add_argument("--velocidade", type=float, default=1.0, help="piper_speed (1.0 = normal).")
    parser.add_argument("--out", default=str(LOGS_DIR / "tts_amostras"))
    args = parser.parse_args()

    from jarvix.tts.piper import PiperTTS, installed_voices

    settings = load_settings()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "_tmp.wav"
    voices = installed_voices()
    if not voices:
        print("Nenhuma voz Piper em models/piper/. Rode: .venv\\Scripts\\python tools\\warmup.py --piper-ptbr")
    results = []
    for name in [*voices, "sapi"]:
        started = time.perf_counter()
        if name == "sapi":
            engine = None
            load_s = 0.0
        else:
            engine = PiperTTS(dataclasses.replace(settings.tts, piper_voice=name, piper_speed=args.velocidade))
            load_s = time.perf_counter() - started
        chunks: list[np.ndarray] = []
        synth: list[float] = []
        audio_s = 0.0
        rate = 22050
        for phrase in PHRASES:
            t0 = time.perf_counter()
            if engine is None:
                sapi_to(phrase, tmp, settings.tts.sapi_voice)
            else:
                engine.synthesize_to(phrase, tmp)
            synth.append(time.perf_counter() - t0)
            data, rate = read_wav(tmp)
            audio_s += len(data) / rate
            chunks += [data, np.zeros(int(0.6 * rate), np.int16)]
        tmp.unlink(missing_ok=True)
        path = out / f"{name}.wav"
        write_wav(path, np.concatenate(chunks), rate)
        results.append((name, load_s, synth, audio_s, path))
        print(f"{name:22s} carga {load_s:4.1f}s | síntese por frase: mediana {np.median(synth):.2f}s, "
              f"máx {max(synth):.2f}s | RTF {sum(synth) / audio_s:.3f} | {path}")

    print(f"\nTentativas de rede: {len(attempts)} {'(OK: tudo local)' if not attempts else attempts[:3]}")
    print(f"Frases (iguais em todas as vozes): {PHRASES}")
    if args.tocar:
        import winsound

        for name, *_rest, path in results:
            print(f"Tocando {name}...")
            winsound.PlaySound(str(path), winsound.SND_FILENAME)
    return 1 if attempts else 0


if __name__ == "__main__":
    sys.exit(main())
