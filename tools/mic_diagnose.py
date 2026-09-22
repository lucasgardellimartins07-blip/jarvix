"""Diagnóstico profundo do microfone: compara drivers, taxas e canais.

Use quando o mic_test.py disser que está mudo mas o microfone funcionar em
outros programas. Ele grava com várias combinações e mostra o nível de CADA
canal separadamente — mic de headset em entrada estéreo costuma mandar sinal
só num dos dois.

    python tools/mic_diagnose.py
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.audio import list_input_devices  # noqa: E402
from jarvix.config import load_settings  # noqa: E402


def gravar(device: int, sample_rate: int, channels: int, seconds: float) -> np.ndarray | None:
    blocos: list[np.ndarray] = []

    def callback(indata, frame_count, time_info, status) -> None:  # noqa: ANN001
        blocos.append(indata.copy())

    try:
        with sd.InputStream(
            device=device,
            channels=channels,
            samplerate=sample_rate,
            blocksize=1024,
            dtype="float32",
            callback=callback,
        ):
            time.sleep(seconds)
    except Exception as exc:  # noqa: BLE001
        print(f"      não abriu: {exc}")
        return None
    return np.concatenate(blocos) if blocos else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnóstico do microfone.")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--name", default=None, help="Filtro pelo nome do microfone.")
    args = parser.parse_args()

    settings = load_settings()
    alvo = (args.name or str(settings.audio.input_device or "")).strip().lower()

    dispositivos = [d for d in list_input_devices() if not alvo or alvo in d[1].lower()]
    if not dispositivos:
        print(f"Nenhum microfone com '{alvo}' no nome.")
        return 1

    print("=" * 66)
    print("DIAGNÓSTICO DO MICROFONE")
    print("=" * 66)
    print("\nFALE SEM PARAR durante todo o teste, no volume normal.")
    print("Conte em voz alta, leia qualquer coisa — o que importa é não ficar")
    print(f"em silêncio. Serão {len(dispositivos)} testes de {args.seconds:.0f} segundos.\n")
    input("Enter para começar...")

    resultados = []
    for index, nome, canais, api in dispositivos:
        # WASAPI recusa 16k; nas outras a taxa nativa serve de comparação.
        taxas = [16000, 48000] if api == "Windows WASAPI" else [16000]
        for taxa in taxas:
            n_canais = min(2, canais)
            print(f"\n[{index}] {nome}")
            print(f"      {api} | {taxa} Hz | {n_canais} canal(is)")
            print("      FALE AGORA...", flush=True)

            audio = gravar(index, taxa, n_canais, args.seconds)
            if audio is None:
                continue

            for canal in range(audio.shape[1]):
                dados = audio[:, canal]
                rms = float(np.sqrt(np.mean(dados**2)))
                pico = float(np.max(np.abs(dados)))
                # Fração do tempo acima do ruído de fundo: separa "tem fala"
                # de "tem um estalo isolado".
                ativo = float(np.mean(np.abs(dados) > 0.02)) * 100
                marca = "  <<< SINAL FORTE" if rms > 0.01 else ""
                print(
                    f"      canal {canal}: RMS {rms:.4f}  pico {pico:.4f}  "
                    f"ativo {ativo:5.1f}%{marca}"
                )
                resultados.append((rms, index, nome, api, taxa, canal, ativo))

    print("\n" + "=" * 66)
    print("RESULTADO")
    print("=" * 66)
    if not resultados:
        print("Nenhuma combinação conseguiu gravar.")
        return 1

    resultados.sort(reverse=True)
    print("\nMelhores captações:\n")
    for rms, index, nome, api, taxa, canal, ativo in resultados[:5]:
        print(f"  RMS {rms:.4f} | [{index}] {nome}")
        print(f"              {api}, {taxa} Hz, canal {canal}, ativo {ativo:.1f}%")

    melhor = resultados[0]
    rms, index, nome, api, taxa, canal, _ = melhor
    print()
    if rms < 0.005:
        print("Nenhuma combinação captou fala. Se você falou mesmo durante o teste,")
        print("o problema está fora do Jarvix: veja se o app tem permissão de")
        print("microfone (Configurações > Privacidade > Microfone) e se o nível de")
        print("entrada do dispositivo não está em zero.")
        return 1

    print(f"Melhor combinação: [{index}] {api}, {taxa} Hz, canal {canal}.")
    if canal != 0:
        print(f"\nATENÇÃO: o sinal está no canal {canal}, não no 0.")
        print("Ponha isto no config/settings.yaml:")
        print(f"\n  audio:\n    input_channel: {canal}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
