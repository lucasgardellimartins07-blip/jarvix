"""O que o WINDOWS enxerga do microfone: mute, volume e medidor de pico.

Serve para separar culpa. O medidor de pico é o mesmo que a barrinha de
"Testar o microfone" nas Configurações do Windows usa — ele lê o sinal antes
de qualquer coisa que o Jarvix faça. Se ele ficar zerado enquanto você fala,
o problema está no hardware ou no driver, não no Jarvix.

Microfone mutado é a causa nº 1 de "não me escuta": o driver entrega silêncio
digital perfeito e nenhum programa contorna. E atenção: mute e volume são
controles separados — dá para estar em 100% e mudo ao mesmo tempo.

    python tools/mic_mute.py            # mostra mute e volume
    python tools/mic_mute.py --meter    # medidor ao vivo (fale durante!)
    python tools/mic_mute.py --unmute   # desliga o mute e sobe o volume
"""

from __future__ import annotations

import argparse
import ctypes
import sys
from ctypes import POINTER, byref, c_float, c_int, c_uint
from ctypes.wintypes import BOOL, DWORD, LPCWSTR

import comtypes
from comtypes import COMMETHOD, GUID, IUnknown, CoCreateInstance
from comtypes.automation import VARIANT

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

E_RENDER, E_CAPTURE = 0, 1
ROLE_CONSOLE = 0


class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "RegisterControlChangeNotify",
                  (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], ctypes.HRESULT, "UnregisterControlChangeNotify",
                  (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelCount",
                  (["out"], POINTER(c_uint), "pnChannelCount")),
        COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevel",
                  (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevelScalar",
                  (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevel",
                  (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevelScalar",
                  (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevel",
                  (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevelDB"),
                  (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevelScalar",
                  (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevel"),
                  (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevel",
                  (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevelScalar",
                  (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], ctypes.HRESULT, "SetMute",
                  (["in"], BOOL, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetMute",
                  (["out"], POINTER(BOOL), "pbMute")),
    )


class IAudioMeterInformation(IUnknown):
    _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "pfPeak")),
    )


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "GetCount", (["out"], POINTER(DWORD), "cProps")),
        COMMETHOD([], ctypes.HRESULT, "GetAt",
                  (["in"], DWORD, "iProp"), (["out"], ctypes.c_void_p, "pkey")),
        COMMETHOD([], ctypes.HRESULT, "GetValue",
                  (["in"], ctypes.c_void_p, "key"), (["out"], POINTER(VARIANT), "pv")),
    )


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "Activate",
                  (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "dwClsCtx"),
                  (["in"], POINTER(VARIANT), "pActivationParams"),
                  (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
        COMMETHOD([], ctypes.HRESULT, "OpenPropertyStore",
                  (["in"], DWORD, "stgmAccess"),
                  (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties")),
        COMMETHOD([], ctypes.HRESULT, "GetId", (["out"], POINTER(LPCWSTR), "ppstrId")),
        COMMETHOD([], ctypes.HRESULT, "GetState", (["out"], POINTER(DWORD), "pdwState")),
    )


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "GetCount", (["out"], POINTER(c_uint), "pcDevices")),
        COMMETHOD([], ctypes.HRESULT, "Item",
                  (["in"], c_uint, "nDevice"), (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
    )


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = (
        COMMETHOD([], ctypes.HRESULT, "EnumAudioEndpoints",
                  (["in"], DWORD, "dataFlow"), (["in"], DWORD, "dwStateMask"),
                  (["out"], POINTER(POINTER(IMMDeviceCollection)), "ppDevices")),
        COMMETHOD([], ctypes.HRESULT, "GetDefaultAudioEndpoint",
                  (["in"], DWORD, "dataFlow"), (["in"], DWORD, "role"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
    )


def _default_capture():
    enumerator = CoCreateInstance(
        CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_ALL
    )
    return enumerator.GetDefaultAudioEndpoint(E_CAPTURE, ROLE_CONSOLE)


def _activate(device, interface_type):
    handle = device.Activate(byref(interface_type._iid_), comtypes.CLSCTX_ALL, None)
    return ctypes.cast(handle, POINTER(interface_type))


def endpoint_volume():
    """Devolve o controle de volume do microfone padrão."""
    return _activate(_default_capture(), IAudioEndpointVolume)


def endpoint_meter():
    """Devolve o medidor de pico do microfone padrão."""
    return _activate(_default_capture(), IAudioMeterInformation)


def run_meter(seconds: float) -> int:
    import time

    try:
        meter = endpoint_meter()
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui abrir o medidor: {exc}")
        return 1

    print(f"Medidor de pico do Windows — FALE ALTO durante {seconds:.0f} segundos.\n")
    live = sys.stdout.isatty()
    maximo = 0.0
    inicio = time.monotonic()
    ultimo = 0.0
    while (agora := time.monotonic() - inicio) < seconds:
        pico = float(meter.GetPeakValue())
        maximo = max(maximo, pico)
        if live:
            barra = "#" * int(pico * 45) + "-" * (45 - int(pico * 45))
            print(f"  [{barra}] {pico:.4f}", end="\r", flush=True)
        elif agora - ultimo >= 1.0:
            ultimo = agora
            print(f"  {agora:.0f}s  pico {pico:.4f}")
        time.sleep(0.05)

    print(" " * 70, end="\r")
    print(f"\nPico máximo visto pelo Windows: {maximo:.4f}\n")
    if maximo < 0.001:
        print("O PRÓPRIO WINDOWS não viu sinal nenhum. O problema está antes do")
        print("Jarvix — nenhum programa conseguiria gravar agora. Verifique:")
        print("  1. O mute FÍSICO do headset (botão no fio, ou erguer o microfone")
        print("     do braço costuma mutar). É a causa mais comum.")
        print("  2. Se o plugue está na entrada certa (rosa/microfone, não a verde).")
        print("  3. Configurações > Som > Entrada > Microphone > Testar o microfone:")
        print("     a barrinha de lá tem que mexer quando você fala.")
        return 1
    if maximo < 0.05:
        print("O Windows viu sinal, mas fraquíssimo. Aumente o volume de entrada")
        print("ou aproxime o microfone da boca.")
        return 0
    print("O Windows está recebendo áudio normalmente.")
    print("Se mesmo assim o mic_test.py acusar silêncio, o problema é qual")
    print("dispositivo o Jarvix abre — rode: python tools/mic_diagnose.py")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="O que o Windows vê do microfone.")
    parser.add_argument("--unmute", action="store_true",
                        help="Desliga o mute e garante volume mínimo de 80%%.")
    parser.add_argument("--meter", action="store_true",
                        help="Medidor de pico ao vivo — fale durante o teste.")
    parser.add_argument("--seconds", type=float, default=8.0, help="Duração do medidor.")
    args = parser.parse_args()

    comtypes.CoInitialize()

    if args.meter:
        return run_meter(args.seconds)

    try:
        volume = endpoint_volume()
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui falar com a API de áudio do Windows: {exc}")
        return 1

    mutado = bool(volume.GetMute())
    nivel = float(volume.GetMasterVolumeLevelScalar())

    print("Microfone padrão do Windows")
    print(f"  Mute:   {'LIGADO (silenciado)' if mutado else 'desligado'}")
    print(f"  Volume: {nivel * 100:.0f}%")

    if not args.unmute:
        if mutado:
            print("\nÉ por isso que o Jarvix não ouve nada: o driver entrega")
            print("silêncio digital perfeito, e nenhum programa consegue contornar.")
            print("\nPara corrigir:  python tools/mic_mute.py --unmute")
        elif nivel < 0.3:
            print(f"\nO volume está baixo ({nivel * 100:.0f}%). Suba com:")
            print("  python tools/mic_mute.py --unmute")
        else:
            print("\nEstado normal: o mute não é o problema.")
        return 0

    mudou = False
    if mutado:
        volume.SetMute(0, None)
        print("\n  Mute desligado.")
        mudou = True
    if nivel < 0.8:
        volume.SetMasterVolumeLevelScalar(0.8, None)
        print("  Volume ajustado para 80%.")
        mudou = True

    if not mudou:
        print("\nNada a mudar — já estava sem mute e com volume bom.")
    else:
        print("\nPronto. Confira com: python tools/mic_test.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
