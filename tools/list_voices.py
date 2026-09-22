"""Lista as vozes disponíveis para o assistente.

    python tools/list_voices.py            # lista as vozes pt-BR do edge-tts
    python tools/list_voices.py --demo     # fala uma amostra com cada uma
    python tools/list_voices.py --sapi     # lista as vozes offline do Windows
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import TtsSettings, load_settings  # noqa: E402

SAMPLE = "Olá, eu sou o Jarvix. Modo trabalho ativado."


def main() -> int:
    parser = argparse.ArgumentParser(description="Lista as vozes do assistente.")
    parser.add_argument("--demo", action="store_true", help="Fala uma amostra com cada voz.")
    parser.add_argument("--sapi", action="store_true", help="Lista as vozes offline do Windows.")
    parser.add_argument("--locale", default="pt-BR", help="Filtro de idioma (padrão: pt-BR).")
    parser.add_argument("--text", default=SAMPLE, help="Texto da amostra.")
    args = parser.parse_args()

    if args.sapi:
        from jarvix.tts.sapi import installed_voices

        print("Vozes SAPI instaladas no Windows (usadas no modo offline):\n")
        for name in installed_voices():
            print(f"  {name}")
        print("\nUse o nome (ou parte dele) em 'tts.sapi_voice' no settings.yaml.")
        return 0

    from jarvix.tts.edge import EdgeTTS, list_voices

    try:
        voices = list_voices(args.locale)
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui buscar as vozes (precisa de internet): {exc}", file=sys.stderr)
        return 1

    if not voices:
        print(f"Nenhuma voz encontrada para '{args.locale}'.")
        return 1

    current = load_settings().tts.voice
    print(f"Vozes do edge-tts para {args.locale}:\n")
    for voice in voices:
        mark = "  <- a que está no settings.yaml" if voice["ShortName"] == current else ""
        print(f"  {voice['ShortName']:<28} {voice['Gender']:<8}{mark}")
    print("\nCopie o nome para 'tts.voice' no config/settings.yaml.")

    if args.demo:
        print("\nTocando amostras (Ctrl+C para parar)...\n")
        for voice in voices:
            print(f"  -> {voice['ShortName']}")
            try:
                EdgeTTS(TtsSettings(voice=voice["ShortName"])).say(args.text)
            except KeyboardInterrupt:
                break
            except Exception as exc:  # noqa: BLE001
                print(f"     falhou: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
