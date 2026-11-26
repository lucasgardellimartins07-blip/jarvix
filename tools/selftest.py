"""Autoteste do Jarvix — verifica a cadeia inteira sem precisar de microfone.

Ele gera uma fala com a voz do Windows, salva num WAV e passa esse áudio pelo
mesmo caminho que o microfone usaria: VAD -> Whisper -> palavra de ativação ->
casamento de comando. Assim dá para saber se o problema é o reconhecimento ou
o microfone.

    python tools/selftest.py
"""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import load_commands, load_settings  # noqa: E402

SAMPLE_RATE = 16000
PASS = "  [ok]  "
FAIL = "  [XX]  "

failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> bool:
    print(f"{PASS if condition else FAIL}{label}{(' — ' + detail) if detail else ''}")
    if not condition:
        failures.append(label)
    return condition


def section(title: str) -> None:
    print(f"\n--- {title} ---")


def synthesize_wav(text: str) -> np.ndarray | None:
    """Gera fala com o SAPI e devolve o áudio em 16 kHz mono float32."""
    import pyttsx3
    from scipy.io import wavfile
    from scipy.signal import resample_poly

    path = Path(tempfile.gettempdir()) / "jarvix_selftest.wav"
    engine = pyttsx3.init()
    try:
        for voice in engine.getProperty("voices"):
            if "maria" in voice.name.lower():
                engine.setProperty("voice", voice.id)
                break
        engine.save_to_file(text, str(path))
        engine.runAndWait()
    finally:
        engine.stop()

    if not path.exists() or path.stat().st_size < 1000:
        return None

    rate, data = wavfile.read(path)
    path.unlink(missing_ok=True)

    if data.ndim > 1:
        data = data[:, 0]
    if np.issubdtype(data.dtype, np.integer):
        data = data.astype(np.float32) / np.iinfo(data.dtype).max
    else:
        data = data.astype(np.float32)
    if rate != SAMPLE_RATE:
        data = resample_poly(data, SAMPLE_RATE, rate).astype(np.float32)
    return np.ascontiguousarray(data)


def main() -> int:
    print("Autoteste do Jarvix\n" + "=" * 62)

    # ---------------------------------------------------------- config
    section("Configuração")
    try:
        settings = load_settings()
        commands = load_commands()
    except Exception as exc:  # noqa: BLE001
        print(f"{FAIL}Não consegui carregar a config: {exc}")
        return 1
    check("settings.yaml carrega", True, f"voz '{settings.tts.voice}'")
    check("commands.yaml carrega", True, f"{len(commands)} comandos ativos")

    from jarvix.actions import known_types

    unknown = {
        str(action.get("type"))
        for command in commands
        for action in command.actions
        if str(action.get("type")) not in known_types()
    }
    check("todas as ações têm handler", not unknown, ", ".join(sorted(unknown)) or "ok")

    # ------------------------------------------------------ wake word
    section("Palavra de ativação (sem áudio)")
    from jarvix.wakeword import WakeWordDetector

    detector = WakeWordDetector.from_settings(settings)
    word = settings.activation.word
    for text, expected in [
        (word, True),
        (word.lower(), True),
        (f"{word}, ativar modo trabalho", True),
        (f"Ei {word}, que horas são?", True),
        ("boa tarde, tudo bem?", False),
        ("preciso comprar pão na padaria", False),
        # O nome do software não acorda, a menos que esteja em activation.aliases.
        (f"{settings.assistant.name}, ativar modo trabalho",
         settings.assistant.name.lower() in [word.lower(), *[a.lower() for a in settings.activation.aliases]]),
    ]:
        got = detector.detect(text) is not None
        check(f"{text!r} -> {'ativa' if expected else 'ignora'}", got == expected)

    inline = detector.detect(f"{word} ativar modo trabalho")
    check(
        "extrai o comando dito na mesma frase",
        inline is not None and inline.remainder == "ativar modo trabalho",
        repr(inline.remainder) if inline else "não detectou",
    )

    # --------------------------------------------------------- intents
    section("Casamento de comandos (sem áudio)")
    from jarvix.intents import IntentMatcher

    matcher = IntentMatcher(commands, settings.behavior.intent_threshold)
    for text, expected in [
        ("ativar modo trabalho", "modo_trabalho"),
        ("ativa o modo trabalho", "modo_trabalho"),
        ("que horas sao", "que_horas"),
        ("abre o youtube", "abrir_youtube"),
        ("abre o mercado livre", "abrir_site"),
        ("pesquisa receita de bolo", "pesquisar"),
        ("vai chover amanha em curitiba", "chuva_amanha"),
        ("previsao do tempo em campinas", "tempo_hoje"),
        ("quantos graus esta fazendo", "temperatura_agora"),
        ("aumenta o volume", "volume_mais"),
        ("banana com chocolate azul", None),
    ]:
        if expected and expected not in {c.id for c in commands}:
            continue  # comando desligado nesta instalação (ex.: modo_trabalho na distribuição)
        match = matcher.match(text)
        got = match.command.id if match else None
        check(f"{text!r} -> {expected}", got == expected, f"veio {got}")

    # ------------------------------------------------------------- VAD
    section("Detecção de fala (Silero VAD)")
    try:
        from jarvix.vad import SpeechSegmenter

        segmenter = SpeechSegmenter(settings.audio)
        silence = np.zeros(settings.audio.block_size, dtype=np.float32)
        segmenter.push(silence)
        check("modelo do VAD carrega e processa um bloco", True)
    except Exception as exc:  # noqa: BLE001
        check("modelo do VAD carrega e processa um bloco", False, str(exc))
        traceback.print_exc()
        segmenter = None

    # ------------------------------------------------ fala -> Whisper
    section("Reconhecimento ponta a ponta (voz do Windows -> Whisper)")
    spoken = f"{settings.activation.word}, que horas são?"
    audio = None
    try:
        audio = synthesize_wav(spoken)
        check("gerou áudio de teste com o SAPI", audio is not None,
              f"{len(audio) / SAMPLE_RATE:.1f}s" if audio is not None else "falhou")
    except Exception as exc:  # noqa: BLE001
        check("gerou áudio de teste com o SAPI", False, str(exc))

    if audio is not None and segmenter is not None:
        block_size = settings.audio.block_size
        frases = []
        for start in range(0, len(audio) - block_size, block_size):
            trecho = segmenter.push(audio[start : start + block_size])
            if trecho is not None:
                frases.append(trecho)
        # Sem o flush a última frase fica presa esperando um silêncio que
        # nunca vem, porque a gravação acabou.
        restante = segmenter.flush()
        if restante is not None:
            frases.append(restante)
        total = sum(len(f) for f in frases) / SAMPLE_RATE
        check(
            "o VAD recortou a fala do áudio gerado",
            bool(frases),
            f"{len(frases)} frase(s), {total:.1f}s",
        )

    if audio is not None:
        from jarvix.stt import create_transcriber

        transcriber = create_transcriber(settings.stt.command_model, settings.stt)
        text = transcriber.transcribe(audio)
        check("o Whisper transcreveu algo", bool(text), repr(text))

        match = detector.detect(text)
        check("achou a palavra de ativação na transcrição", match is not None,
              f"score {match.score:.0f}" if match else f"transcrição: {text!r}")

        if match and match.remainder:
            intent = matcher.match(match.remainder)
            check("chegou no comando certo", intent is not None and intent.command.id == "que_horas",
                  f"'{intent.command.id}' ({intent.score:.0f})" if intent else f"não casou: {match.remainder!r}")

    # ----------------------------------------------------- voz (ECAPA)
    if settings.speaker.enabled and audio is not None:
        section("Identificação de voz (ECAPA)")
        try:
            from jarvix.speaker import SpeakerVerifier

            verifier = SpeakerVerifier(settings.speaker)
            embedding = verifier.embed(audio)
            check("gerou a impressão vocal", embedding.shape[0] > 0, f"{embedding.shape[0]} dimensões")
            count = verifier.load_profiles()
            print(f"{PASS if count else '  [--]  '}perfis cadastrados: {count}"
                  + ("" if count else " (rode tools/enroll.py)"))
        except Exception as exc:  # noqa: BLE001
            check("gerou a impressão vocal", False, str(exc))
            traceback.print_exc()

    # ----------------------------------------------------- microfone
    section("Microfone")
    try:
        from jarvix.audio import list_input_devices, resolve_input_device

        devices = list_input_devices()
        check("existe pelo menos um microfone", bool(devices), f"{len(devices)} encontrado(s)")

        chosen = resolve_input_device()
        entry = next((d for d in devices if d[0] == chosen), None)
        if entry:
            print(f"         será usado: [{entry[0]}] {entry[1]} ({entry[3]})")
        else:
            print(f"         será usado: [{chosen}] (nome não identificado)")
        print("         confira a captação com: python tools/mic_test.py")
    except Exception as exc:  # noqa: BLE001
        check("microfone padrão do Windows é utilizável", False, str(exc))

    # ------------------------------------------------------------ fim
    print("\n" + "=" * 62)
    if failures:
        print(f"{len(failures)} verificação(ões) falharam:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print(f"Tudo certo. Abra o Jarvix e diga '{settings.activation.word}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
