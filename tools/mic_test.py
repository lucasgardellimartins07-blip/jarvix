"""Testa o microfone de ponta a ponta: nível, detecção de fala e transcrição.

Grava alguns segundos, mostra o medidor de nível ao vivo e depois diz o que o
Jarvix teria entendido. É a forma mais rápida de descobrir se o problema é o
microfone, o volume de entrada ou o reconhecimento.

    python tools/mic_test.py
    python tools/mic_test.py --seconds 8
    python tools/mic_test.py --device 17
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.audio import list_input_devices, resolve_input_device  # noqa: E402
from jarvix.config import load_settings  # noqa: E402

SAMPLE_RATE = 16000
BLOCK = 512

# Faixas de nível RMS calibradas para fala normal a ~30 cm do microfone.
MUITO_BAIXO = 0.005
BAIXO = 0.015
ALTO = 0.30


def bar(level: float, width: int = 40) -> str:
    filled = min(width, int(level * width / 0.25))
    return "#" * filled + "-" * (width - filled)


def main() -> int:
    parser = argparse.ArgumentParser(description="Testa o microfone do Jarvix.")
    parser.add_argument("--seconds", type=float, default=6.0, help="Duração da gravação.")
    parser.add_argument("--device", default=None, help="Índice ou nome do microfone.")
    args = parser.parse_args()

    settings = load_settings()
    spec = args.device if args.device is not None else settings.audio.input_device
    canal = max(0, settings.audio.input_channel)
    try:
        device = resolve_input_device(spec, SAMPLE_RATE, canal + 1)
    except Exception as exc:  # noqa: BLE001
        print(f"ERRO: {exc}")
        return 1

    entry = next((d for d in list_input_devices() if d[0] == device), None)
    if device is None:
        print("Microfone: padrão do Windows")
    elif entry:
        print(f"Microfone: [{entry[0]}] {entry[1]}  ({entry[3]})")
    else:
        print(f"Microfone: [{device}]")
    print(f"Canal: {canal}")

    print(f"\nFale normalmente por {args.seconds:.0f} segundos.")
    print('Sugestão: diga "Jarvix, ativar modo trabalho".\n')
    for value in (3, 2, 1):
        print(f"  {value}...", end="\r", flush=True)
        time.sleep(1)

    frames: list[np.ndarray] = []

    def callback(indata, frame_count, time_info, status) -> None:  # noqa: ANN001
        if status:
            print(f"\n  aviso do driver: {status}")
        frames.append(indata[:, canal].copy())

    try:
        with sd.InputStream(
            device=device,
            channels=canal + 1,
            samplerate=SAMPLE_RATE,
            blocksize=BLOCK,
            dtype="float32",
            callback=callback,
        ):
            # Sem terminal de verdade (log redirecionado), o "\r" viraria uma
            # linha por atualização. Aí basta um resumo por segundo.
            live = sys.stdout.isatty()
            started = time.monotonic()
            ultimo_resumo = 0.0
            while (agora := time.monotonic() - started) < args.seconds:
                time.sleep(0.08)
                if not frames:
                    continue
                recent = np.concatenate(frames[-8:])
                level = float(np.sqrt(np.mean(recent**2)))
                if live:
                    print(f"  [{bar(level)}] {level:.4f}   ", end="\r", flush=True)
                elif agora - ultimo_resumo >= 1.0:
                    ultimo_resumo = agora
                    print(f"  {agora:.0f}s  nível {level:.4f}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"\nERRO ao abrir o microfone: {exc}")
        print("Rode 'python tools/list_devices.py' e escolha outro dispositivo.")
        return 1

    print(" " * 70, end="\r")
    if not frames:
        print("Não chegou áudio nenhum do driver.")
        return 1

    audio = np.concatenate(frames)
    rms = float(np.sqrt(np.mean(audio**2)))
    peak = float(np.max(np.abs(audio)))

    print("--- Nível ---")
    print(f"  RMS (médio): {rms:.4f}")
    print(f"  Pico:        {peak:.4f}")

    if rms < MUITO_BAIXO:
        print("  VEREDITO: praticamente silêncio.")
        print("\n  ANTES DE MAIS NADA: confira o mute FÍSICO do headset.")
        print("  Botão no fio, no fone, ou o braço do microfone erguido — muitos")
        print("  headsets mutam ao levantar o boom. É a causa mais comum, e nesse")
        print("  estado nenhum programa grava (nem o WhatsApp, nem o Discord).")
        if peak > 0.1:
            # Pico alto com média quase zero: chegou sinal, mas quase nada dele.
            print(f"  Mas o pico chegou a {peak:.3f} — ou seja, ALGUM sinal chega.")
            print("  Isso costuma ser o canal errado (mic de headset em entrada")
            print("  estéreo às vezes só usa o canal 1) ou o volume muito baixo.")
        print("\n  Rode o diagnóstico completo, que testa cada driver e cada canal:")
        print("      python tools/mic_diagnose.py")
        return 1
    if rms < BAIXO:
        print("  VEREDITO: baixo. Vai funcionar, mas com mais erros.")
        print("  Suba o volume do microfone no Windows ou aproxime-o da boca.")
    elif peak >= 0.99:
        print("  VEREDITO: está estourando (clipping).")
        print("  Baixe o volume de entrada no Windows, senão a fala distorce.")
    elif rms > ALTO:
        print("  VEREDITO: bem alto. Funciona, mas dá para baixar um pouco.")
    else:
        print("  VEREDITO: nível bom.")

    # O assistente amplifica antes de tudo; o teste tem que fazer o mesmo,
    # senão ele mede uma coisa e o Jarvix ao vivo recebe outra.
    from jarvix.audio import normalize_peak

    sugerido = min(30.0, 0.5 / peak) if peak > 1e-5 else 1.0
    if str(settings.audio.gain).lower() == "auto":
        ganho = sugerido
        print(f"\n  Ganho automático aplicado: {ganho:.1f}x")
        print(f"  (para travar num valor fixo: gain: {ganho:.1f} no settings.yaml)")
    else:
        ganho = max(1.0, float(settings.audio.gain))
        print(f"\n  Ganho fixo do settings.yaml: {ganho:.1f}x  (sugerido: {sugerido:.1f}x)")

    audio = np.clip(audio * ganho, -1.0, 1.0).astype(np.float32)
    print(f"  Depois do ganho: RMS {float(np.sqrt(np.mean(audio**2))):.4f} "
          f"pico {float(np.max(np.abs(audio))):.4f}")

    print("\n--- Detecção de fala (o mesmo VAD do Jarvix) ---")
    from jarvix.vad import SpeechSegmenter

    import torch

    segmenter = SpeechSegmenter(settings.audio)
    frases = []
    probs = []
    for start in range(0, len(audio) - BLOCK, BLOCK):
        bloco = audio[start : start + BLOCK]
        with torch.no_grad():
            probs.append(segmenter.model(torch.from_numpy(bloco.copy()), SAMPLE_RATE).item())
        trecho = segmenter.push(bloco)
        if trecho is not None:
            frases.append(trecho)
    # O áudio acabou: fecha a frase que ficou pendente, senão ela se perde.
    restante = segmenter.flush()
    if restante is not None:
        frases.append(restante)

    if probs:
        acima = sum(1 for p in probs if p >= settings.audio.vad_threshold)
        print(f"  Blocos com voz: {acima}/{len(probs)} ({acima / len(probs) * 100:.0f}%)")
        print("  Perfil (0-9 = chance de ser fala, um dígito por 32ms):")
        perfil = "".join(str(min(9, int(p * 10))) for p in probs)
        for i in range(0, len(perfil), 60):
            print(f"    {perfil[i : i + 60]}")

    print(f"  Frases recortadas: {len(frases)}")
    for i, f in enumerate(frases, 1):
        print(f"    frase {i}: {len(f) / SAMPLE_RATE:.1f}s")
    if not frases:
        print("  O VAD não encontrou fala nem com o ganho. Se o perfil acima tem")
        print("  dígitos altos, baixe o 'audio.vad_threshold' no settings.yaml")
        print("  (ex: 0.35). Se está tudo em 0, o áudio não tem voz reconhecível.")

    # Daqui em diante, transcreve o que o VAD recortou — exatamente como o
    # assistente faz. Sem frases, cai para o áudio inteiro só para diagnóstico.
    audio = normalize_peak(np.concatenate(frases)) if frases else audio

    print("\n--- Transcrição (o que o Jarvix entenderia) ---")
    from jarvix.stt import Transcriber

    transcriber = Transcriber(settings.stt.command_model, settings.stt)
    texto = transcriber.transcribe(audio)
    print(f"  {texto!r}" if texto else "  (nada reconhecido)")

    if texto:
        from jarvix.intents import IntentMatcher
        from jarvix.wakeword import WakeWordDetector

        deteccao = WakeWordDetector(settings.wake).detect(texto)
        if deteccao:
            print(f"\n  Palavra de ativação: OK ('{deteccao.matched}', score {deteccao.score:.0f})")
            if deteccao.remainder:
                from jarvix.config import load_commands

                intent = IntentMatcher(load_commands(), settings.behavior.intent_threshold).match(
                    deteccao.remainder
                )
                if intent:
                    print(f"  Comando reconhecido: '{intent.command.id}' (score {intent.score:.0f})")
                else:
                    print(f"  Nenhum comando casou com {deteccao.remainder!r}.")
        else:
            print("\n  Palavra de ativação: NÃO detectada.")
            print(f"  O Whisper escreveu {texto!r}. Se aí dentro tem a sua tentativa de")
            print("  dizer 'Jarvix', copie como ele escreveu para 'wake.variants'")
            print("  no config/settings.yaml.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
