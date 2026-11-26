"""Valida que o reconhecimento de voz do Jarvix funciona SEM rede.

Antes de importar qualquer coisa, bloqueia toda conexão e resolução de nomes
DENTRO deste processo (socket.connect, create_connection, getaddrinfo): uma
tentativa de acesso vira erro e fica registrada. Depois roda o caminho real:

    VAD (Silero) -> Whisper (models/) -> palavra de ativação -> casamento de comando
    -> voz da resposta (TTS)

O comando casado NÃO é executado: só o despacho (qual comando seria) é checado.
A voz é sintetizada para um arquivo (não toca). tts.engine: edge reprova, porque
o edge-tts é um serviço online. Também confere que um modelo ausente gera erro
explícito, sem tentar baixar.

    .venv\\Scripts\\python tools\\offline_check.py
    .venv\\Scripts\\python tools\\offline_check.py --model large-v3-turbo --wav gravacao.wav

Para validar com o Windows realmente desconectado, desligue o Wi-Fi/cabo e
rode o mesmo comando: o resultado deve ser igual.
"""

from __future__ import annotations

import socket
import sys

# ----------------------------------------------------- bloqueio de rede
attempts: list[str] = []


def _blocked(kind: str):  # noqa: ANN202
    def guard(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        target = args[1] if kind == "connect" and len(args) > 1 else (args[0] if args else kwargs)
        attempts.append(f"{kind} {target!r}")
        raise OSError(f"rede bloqueada pelo offline_check ({kind} {target!r})")

    return guard


socket.socket.connect = _blocked("connect")  # type: ignore[method-assign]
socket.socket.connect_ex = _blocked("connect")  # type: ignore[method-assign]
socket.create_connection = _blocked("create_connection")  # type: ignore[assignment]
socket.getaddrinfo = _blocked("getaddrinfo")  # type: ignore[assignment]

# -------------------------------------------------------------- resto
import argparse  # noqa: E402
import dataclasses  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvix.config import load_commands, load_settings  # noqa: E402

SAMPLE_RATE = 16000
failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'ok' if ok else 'XX'}]  {label}{(' — ' + detail) if detail else ''}")
    if not ok:
        failures.append(label)


def main() -> int:
    parser = argparse.ArgumentParser(description="Valida o reconhecimento com a rede bloqueada.")
    parser.add_argument("--model", help="Modelo Whisper (padrão: stt.command_model).")
    parser.add_argument("--wav", help="WAV com '<palavra de ativação>, <comando>' (padrão: voz do Windows).")
    parser.add_argument("--phrase", help="Padrão: '<activation.word>, que horas são?' (existe em toda instalação).")
    parser.add_argument("--device", choices=("auto", "cpu", "gpu"), help="stt.device (padrão: o do settings).")
    parser.add_argument("--tts-engine", choices=("piper", "sapi", "edge"),
                        help="Motor de voz a validar (padrão: tts.engine do settings).")
    parser.add_argument("--piper-voice", help="Voz Piper a validar (padrão: tts.piper_voice).")
    args = parser.parse_args()

    print("Validação offline do Jarvix (rede bloqueada neste processo)\n" + "=" * 62)
    settings = load_settings()
    if args.device:
        settings.stt.device = args.device
    from jarvix import performance

    settings, resolved = performance.apply(settings)
    print(f"Perfil de desempenho: {resolved.name} ({resolved.target or 'manual'}) — {resolved.reason}")
    commands = load_commands()

    from jarvix.vad import SpeechSegmenter

    started = time.perf_counter()
    segmenter = SpeechSegmenter(settings.audio)
    check("VAD Silero carregou", True, f"{time.perf_counter() - started:.1f}s")

    from jarvix.stt import ModelMissingError, create_transcriber

    model = args.model or settings.stt.command_model
    started = time.perf_counter()
    try:
        transcriber = create_transcriber(model, settings.stt)
        check(f"Whisper '{model}' carregou de models/", True, f"{time.perf_counter() - started:.1f}s")
    except Exception as exc:  # noqa: BLE001
        check(f"Whisper '{model}' carregou de models/", False, str(exc))
        return report()

    if args.wav:
        from jarvix.audio_io import read_audio as decode_audio

        audio = decode_audio(args.wav, sampling_rate=SAMPLE_RATE)
        source = args.wav
    else:
        from selftest import synthesize_wav

        args.phrase = args.phrase or f"{settings.activation.word}, que horas são?"
        audio = synthesize_wav(args.phrase)
        source = f"voz SAPI: {args.phrase!r}"
        if audio is None:
            check("gerar fala com o SAPI", False, "pyttsx3 não gerou áudio")
            return report()
    # Um pouco de silêncio antes e depois, como no microfone.
    pad = np.zeros(SAMPLE_RATE, dtype=np.float32)
    stream = np.concatenate([pad, audio.astype(np.float32), pad, pad])

    utterances = []
    block = settings.audio.block_size
    for i in range(0, len(stream) - block + 1, block):
        out = segmenter.push(np.ascontiguousarray(stream[i:i + block]))
        if out is not None:
            utterances.append(out)
    if (out := segmenter.flush()) is not None:
        utterances.append(out)
    check("VAD achou a fala", bool(utterances), f"{len(utterances)} trecho(s) de {source}")

    text = " ".join(transcriber.transcribe(u) for u in utterances).strip()
    check("Whisper transcreveu", bool(text), repr(text))

    from jarvix.intents import IntentMatcher
    from jarvix.wakeword import WakeWordDetector

    wake = WakeWordDetector.from_settings(settings).detect(text)
    if args.wav and wake is None:
        # Ditado/conversa sem "Jarvix": o certo é NÃO despachar nada.
        check("sem palavra de ativação: nenhum comando seria despachado", True)
    else:
        check("palavra de ativação reconhecida", wake is not None,
              f"'{wake.matched}' nota {wake.score:.0f}" if wake else "")
        command_text = wake.remainder if wake and wake.remainder else text
        match = IntentMatcher(commands, settings.behavior.intent_threshold).match(command_text)
        check("comando casado (não executado)", match is not None,
              f"{match.command.id} nota {match.score:.0f}" if match else repr(command_text))

    check_tts(settings, args)

    try:
        # Nome válido que o install não baixa: tem de falhar sem tentar a rede.
        missing = "tiny.en"
        create_transcriber(missing, dataclasses.replace(settings.stt, hotwords=None))
        check("modelo ausente gera erro explícito", False, "carregou?!")
    except ModelMissingError as exc:
        check("modelo ausente gera erro explícito", True, str(exc).split(". ")[0])
    except Exception as exc:  # noqa: BLE001
        check("modelo ausente gera erro explícito", False, f"{type(exc).__name__}: {exc}")

    return report()


def check_tts(settings, args) -> None:  # noqa: ANN001
    """A voz da resposta também tem de sair sem rede."""
    import tempfile

    engine = args.tts_engine or settings.tts.engine
    if engine == "edge":
        check("voz offline", False, "tts.engine = edge (serviço online da Microsoft). Use piper ou sapi.")
        return
    tts_settings = dataclasses.replace(settings.tts, engine=engine,
                                       piper_voice=args.piper_voice or settings.tts.piper_voice)
    path = Path(tempfile.gettempdir()) / "jarvix_offline_tts.wav"
    path.unlink(missing_ok=True)
    started = time.perf_counter()
    try:
        if engine == "piper":
            from jarvix.tts.piper import PiperTTS

            PiperTTS(tts_settings).synthesize_to("Ok, ativando o modo trabalho.", path)
            label = f"voz Piper '{tts_settings.piper_voice}'"
        else:
            import pyttsx3

            voice = pyttsx3.init()
            voice.save_to_file("Ok, ativando o modo trabalho.", str(path))
            voice.runAndWait()
            voice.stop()
            label = "voz SAPI"
        ok = path.exists() and path.stat().st_size > 1000
        check(f"{label} sintetizou", ok, f"{time.perf_counter() - started:.1f}s")
    except Exception as exc:  # noqa: BLE001
        check(f"voz '{engine}' sintetizou", False, f"{type(exc).__name__}: {exc}")
    finally:
        path.unlink(missing_ok=True)


def report() -> int:
    check("nenhuma tentativa de acesso à rede", not attempts, "; ".join(attempts[:5]))
    print("\n" + ("TUDO OK: reconhecimento 100% local." if not failures else f"FALHOU: {', '.join(failures)}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
