"""Prepara o ambiente: baixa os modelos para models/ (precisa de internet).

É o ÚNICO ponto do Jarvix que acessa a rede para buscar pesos. Depois disso o
assistente, o transcribe.py e o benchmark.py rodam offline e falham com erro
explícito se faltar algum modelo — nunca baixam sozinhos.

    python tools/warmup.py                          (modelos do assistente)
    python tools/warmup.py --model large-v3-turbo   (+ um modelo extra, ~1,6 GB)
    python tools/warmup.py --profiles               (+ os modelos citados nos perfis)
    python tools/warmup.py --piper-voice pt_BR-faber-medium   (+ uma voz Piper, ~63 MB)
    python tools/warmup.py --piper-ptbr             (+ as 4 vozes Piper pt-BR, ~250 MB)
    python tools/warmup.py --whispercpp small --quant q8_0   (+ um modelo ggml do whisper.cpp)

Com stt.backend: whispercpp, os modelos ggml de stt.wake_model/command_model
(na quantização stt.quant) são baixados do repositório oficial
(huggingface.co/ggerganov/whisper.cpp) e conferidos pelo SHA-256 publicado.

Com tts.engine: piper, a voz configurada em tts.piper_voice é baixada sempre.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# Tem de vir antes de importar o jarvix: libera o download só neste processo.
os.environ["JARVIX_ALLOW_DOWNLOAD"] = "1"
os.environ.pop("HF_HUB_OFFLINE", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix.config import ROOT as ROOT_DIR  # noqa: E402
from jarvix.config import load_settings  # noqa: E402

PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{path}"
GGML_REPO = "https://huggingface.co/ggerganov/whisper.cpp"


def download_ggml(name: str, quant: str = "") -> None:
    """Baixa models/whispercpp/ggml-<nome>[-<quant>].bin e confere o SHA-256."""
    import hashlib
    import json
    import urllib.request

    from jarvix.stt_whispercpp import model_path

    target = model_path(name, quant)
    # Quantizações que o repositório oficial não publica (ex.: o turbo q4_0 do
    # perfil equilibrado) vêm prontas no pacote do Jarvix; aqui só conferimos
    # o arquivo contra o SHA-256 registrado em native/modelos_gerados.json.
    generated = json.loads((ROOT_DIR / "native" / "modelos_gerados.json").read_text(encoding="utf-8"))["arquivos"]
    if target.name in generated:
        expected = generated[target.name]["sha256"]
        if not target.exists():
            raise SystemExit(f"{target.name} não é publicado no repositório oficial: ele vem no pacote do Jarvix "
                             "(package.ps1 -IncludeModels). No desenvolvimento, gere com "
                             f"tools\\quantize_ggml.py {name} {quant} (a partir do f16 oficial).")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != expected:
            raise SystemExit(f"SHA-256 de {target.name} não confere com native/modelos_gerados.json.")
        print(f"    {target.name}: {target.stat().st_size / 2**20:.0f} MB, SHA-256 conferido (gerado localmente)")
        return
    tree = json.load(urllib.request.urlopen(f"{GGML_REPO.replace('.co/', '.co/api/models/')}/tree/main", timeout=60))
    entry = next((e for e in tree if e["path"] == target.name), None)
    if entry is None:
        published = sorted(e["path"] for e in tree if e["path"].startswith(f"ggml-{name}"))
        raise SystemExit(f"{target.name} não é publicado no repositório oficial (há: {', '.join(published)}). "
                         "Outras quantizações: gere com tools\\quantize_ggml.py no ambiente de desenvolvimento.")
    expected = entry["lfs"]["oid"]
    if not (target.exists() and target.stat().st_size == entry["size"]):
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with urllib.request.urlopen(f"{GGML_REPO}/resolve/main/{target.name}", timeout=60) as resp, \
                open(part, "wb") as fh:
            while chunk := resp.read(1 << 22):
                fh.write(chunk)
        part.replace(target)
    digest = hashlib.sha256()
    with open(target, "rb") as fh:
        while chunk := fh.read(1 << 24):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        target.unlink(missing_ok=True)
        raise SystemExit(f"SHA-256 de {target.name} não confere com o publicado; arquivo apagado.")
    print(f"    {target.name}: {target.stat().st_size / 2**20:.0f} MB, SHA-256 conferido")


def download_piper_voice(name: str) -> None:
    """Baixa .onnx, .onnx.json e MODEL_CARD (licença) para models/piper/."""
    import hashlib
    import urllib.request

    from jarvix.tts.piper import PIPER_DIR, voice_files

    lang, speaker, quality = name.split("-", 2)
    family = lang.split("_")[0]
    base = f"{family}/{lang}/{speaker}/{quality}"
    model, config = voice_files(name)
    card = PIPER_DIR / f"{name}.MODEL_CARD.txt"
    PIPER_DIR.mkdir(parents=True, exist_ok=True)
    for remote, local in ((f"{base}/{name}.onnx.json", config), (f"{base}/MODEL_CARD", card),
                          (f"{base}/{name}.onnx", model)):
        if local.exists() and local.stat().st_size > 0:
            continue
        part = local.with_name(local.name + ".part")
        with urllib.request.urlopen(PIPER_URL.format(path=remote), timeout=60) as resp, open(part, "wb") as fh:
            while chunk := resp.read(1 << 20):
                fh.write(chunk)
        part.replace(local)
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    print(f"    {model.name}: {model.stat().st_size / 2**20:.1f} MB, sha256 {digest[:16]}...")


def verify_offline() -> int:
    """Instalação sem internet: os modelos que o Jarvix vai usar já estão aqui?"""
    import hashlib
    import json

    from jarvix.performance import PROFILES
    from jarvix.stt_whispercpp import model_path
    from jarvix.tts.piper import voice_files

    settings = load_settings()
    generated = json.loads((ROOT_DIR / "native" / "modelos_gerados.json").read_text(encoding="utf-8"))["arquivos"]
    needed = {(c.model, c.quant) for tier in PROFILES["equilibrado"].values() for c in (tier.comando, tier.ditado)}
    needed.add((PROFILES["economico"]["cpu"].comando.model, PROFILES["economico"]["cpu"].comando.quant))
    problems, ok = [], []
    for name, quant in sorted(needed):
        path = model_path(name, quant)
        if not path.exists():
            problems.append(f"falta {path.name}")
            continue
        if path.name in generated and hashlib.sha256(path.read_bytes()).hexdigest() != generated[path.name]["sha256"]:
            problems.append(f"{path.name} corrompido (SHA-256 não confere)")
            continue
        ok.append(path.name)
    if settings.tts.engine == "piper":
        model, config = voice_files(settings.tts.piper_voice)
        (ok if model.exists() and config.exists() else problems).append(f"voz Piper {settings.tts.piper_voice}")
    # Instalação: confere TODOS os modelos contra o SHA-256 registrado no build.
    manifest = ROOT_DIR / "modelos.json"
    if manifest.exists():
        from jarvix.config import MODELS_DIR

        for rel, info in json.loads(manifest.read_text(encoding="utf-8")).items():
            path = MODELS_DIR / rel
            if not path.exists():
                problems.append(f"falta {rel}")
            elif path.stat().st_size != info["bytes"] or hashlib.sha256(path.read_bytes()).hexdigest() != info["sha256"]:
                problems.append(f"{rel} corrompido (SHA-256 não confere)")
    for item in ok:
        print(f"  ok   {item}")
    for item in problems:
        print(f"  FALTA {item}")
    cpu = PROFILES["equilibrado"]["cpu"].comando
    if not model_path(cpu.model, cpu.quant).exists():
        print("O modelo da CPU é obrigatório: o reconhecimento não funciona sem ele.")
        return 1
    if any("corrompido" in p for p in problems):
        print("Há modelo corrompido: reinstale o Jarvix.")
        return 1
    if problems:
        print("Faltam modelos opcionais: o Jarvix funciona, mas pode usar um perfil menor (veja o log).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Baixa os modelos do Jarvix para models/.")
    parser.add_argument("--model", action="append", default=[], metavar="NOME",
                        help="Modelo Whisper extra (ex.: medium, large-v3-turbo). Pode repetir.")
    parser.add_argument("--profiles", action="store_true",
                        help="Baixa também os modelos citados na seção 'profiles' do settings.yaml.")
    parser.add_argument("--piper-voice", action="append", default=[], metavar="NOME",
                        help="Voz Piper (ex.: pt_BR-faber-medium). Pode repetir.")
    parser.add_argument("--piper-ptbr", action="store_true", help="Baixa as 4 vozes Piper pt-BR.")
    parser.add_argument("--whispercpp", action="append", default=[], metavar="NOME",
                        help="Modelo ggml extra do whisper.cpp (tiny, base, small, medium, large-v3-turbo).")
    parser.add_argument("--quant", action="append", default=None, metavar="Q",
                        help="Quantização(ões) para --whispercpp: f16, q8_0, q5_0, q5_1. Padrão: stt.quant.")
    parser.add_argument("--verificar", action="store_true",
                        help="Não baixa nada: só confere se os modelos necessários estão em models/ (instalação offline).")
    args = parser.parse_args()
    if args.verificar:
        return verify_offline()

    settings = load_settings()
    started = time.monotonic()

    names = {settings.stt.wake_model, settings.stt.command_model, *args.model}
    # Modelos citados nos perfis (ex.: profiles.ditado.stt.command_model).
    for profile in settings.profiles.values() if args.profiles else ():
        stt = (profile or {}).get("stt") or {}
        names.update(str(stt[k]) for k in ("wake_model", "command_model") if stt.get(k))
    names = sorted(names)
    quants = args.quant or [settings.stt.quant or "f16"]
    ggml = {(n, q) for n in (args.whispercpp + names) for q in quants}
    # Os modelos dos perfis de desempenho (o "auto" escolhe na hora).
    if settings.stt.performance != "manual" and not args.whispercpp:
        from jarvix.performance import PROFILES

        for target in PROFILES.get("equilibrado", {}).values():
            for choice in (target.comando, target.ditado):
                ggml.add((choice.model, choice.quant or "f16"))
    ggml = sorted(ggml)
    names = []
    from jarvix.tts.piper import PT_BR_VOICES

    voices = set(args.piper_voice) | (set(PT_BR_VOICES) if args.piper_ptbr else set())
    if settings.tts.engine == "piper":
        voices.add(settings.tts.piper_voice)
    voices = sorted(voices)
    total = 1 + len(names) + len(ggml) + len(voices) + (1 if settings.speaker.enabled else 0)
    step = 0

    def announce(what: str) -> None:
        nonlocal step
        step += 1
        print(f"[{step}/{total}] {what}")

    announce("Baixando o VAD (Silero)...")
    from jarvix.vad import load_vad_model

    load_vad_model()  # vem dentro do pacote silero-vad; só confere que carrega

    for name, quant in ggml:
        announce(f"Baixando o modelo whisper.cpp '{name}' ({quant or 'f16'})...")
        download_ggml(name, "" if quant == "f16" else quant)

    for voice in voices:
        announce(f"Baixando a voz Piper '{voice}'...")
        download_piper_voice(voice)

    if settings.speaker.enabled:
        announce("Baixando o modelo de voz (ECAPA)...")
        from jarvix.speaker import SpeakerVerifier

        SpeakerVerifier(settings.speaker)._ensure_encoder()  # noqa: SLF001

    print(f"\nModelos prontos em {time.monotonic() - started:.0f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
