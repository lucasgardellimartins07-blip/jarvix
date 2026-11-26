"""Verifica o hardware e diz o que o Jarvix vai usar para reconhecer a voz.

Mostra CPU (núcleos, instruções), RAM, as placas de vídeo que o Windows
conhece e as que o whisper.cpp consegue usar (Vulkan/CUDA), a VRAM livre e a
decisão para os modelos configurados (CPU ou GPU, e por quê). Se existe uma
placa AMD/NVIDIA/Intel mas o Vulkan não a enxerga, avisa para atualizar o
driver: o Jarvix funciona do mesmo jeito, só que na CPU.

    .venv\\Scripts\\python tools\\hardware_check.py
    .venv\\Scripts\\python tools\\hardware_check.py --calibrar      (mede CPU x GPU de novo)
    .venv\\Scripts\\python tools\\hardware_check.py --json saida.json
    .venv\\Scripts\\python tools\\hardware_check.py --desempenho --json diagnostico.json
    jarvix_diagnostico.bat      (o mesmo, com duplo clique; salva diagnostico_jarvix.json)

--desempenho mede de verdade: carrega o modelo escolhido, transcreve um comando
curto gerado com a voz do Windows (SAPI) várias vezes, na GPU e na CPU, e
testa o fallback para a CPU. O relatório não leva nome de usuário nem do
computador (caminhos da pasta do usuário viram %USERPROFILE%).

Usado pelo install.ps1. Nada aqui acessa a rede.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvix import hardware  # noqa: E402
from jarvix.config import load_settings  # noqa: E402

GPU_VENDORS = ("amd", "radeon", "nvidia", "geforce", "quadro", "rtx", "intel", "arc", "iris", "uhd")


def windows_gpus() -> list[dict]:
    """Placas de vídeo pelo WMI (nome, versão e data do driver)."""
    script = ("Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion, "
              "@{n='DriverDate';e={if ($_.DriverDate) { $_.DriverDate.ToString('yyyy-MM-dd') } else { '' }}}, "
              "AdapterRAM | ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=30, check=False).stdout.strip()
        data = json.loads(out) if out else []
        return data if isinstance(data, list) else [data]
    except Exception:  # noqa: BLE001
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--calibrar", action="store_true", help="Refaz a medição CPU x GPU (ignora o cache).")
    parser.add_argument("--json", help="Salva o relatório em JSON.")
    parser.add_argument("--desempenho", action="store_true",
                        help="Mede a latência real de um comando curto (GPU e CPU) e testa o fallback.")
    parser.add_argument("--repeticoes", type=int, default=5)
    parser.add_argument("--pausar", action="store_true", help="Espera Enter no fim (atalho do menu Iniciar).")
    args = parser.parse_args()
    if args.pausar and not args.json:
        # Atalho "Diagnóstico": salva o relatório nos dados do usuário.
        from jarvix.config import DATA_DIR

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        args.json = str(DATA_DIR / "diagnostico_jarvix.json")
    try:
        return _run(args)
    finally:
        if args.pausar:
            try:
                input("\n[Enter] para fechar")
            except EOFError:
                pass


def _run(args) -> int:  # noqa: ANN001, PLR0912, PLR0915
    settings = load_settings()
    hw = hardware.detect()
    report: dict = {"hardware": hw.to_dict(), "windows_gpus": windows_gpus(), "decisoes": [], "avisos": []}

    cpu = hw.cpu
    print(f"CPU: {cpu.name} | {cpu.physical_cores} núcleos / {cpu.logical_threads} threads | "
          f"instruções: {', '.join(f for f in cpu.features if f in ('AVX', 'AVX2', 'AVX512', 'F16C', 'FMA')) or '?'}")
    print(f"RAM: {hw.ram_total_mb / 1024:.1f} GB ({hw.ram_free_mb / 1024:.1f} GB livres)")
    if hw.error:
        print(f"whisper.cpp: INDISPONÍVEL ({hw.error})")
        report["avisos"].append(hw.error)
    else:
        print(f"whisper.cpp {hw.whisper_cpp} | backends carregados: {', '.join(hw.backends_loaded)}")
    print("Placas de vídeo (Windows):")
    for g in report["windows_gpus"]:
        print(f"  - {g.get('Name')} | driver {g.get('DriverVersion')} ({str(g.get('DriverDate', ''))[:10]})")
    print("GPUs utilizáveis pelo reconhecimento:")
    for g in hw.gpus:
        kind = "integrada" if g.integrated else "dedicada"
        print(f"  [{g.ordinal}] {g.description} | {g.backend} | {kind} | VRAM {g.vram_free_mb} / {g.vram_total_mb} MB")
    if not hw.gpus:
        print("  (nenhuma)")

    # Placa conhecida pelo Windows mas invisível ao Vulkan = driver sem Vulkan.
    seen = " ".join(g.description.lower() for g in hw.gpus)
    for g in report["windows_gpus"]:
        name = str(g.get("Name") or "")
        lower = name.lower()
        if any(v in lower for v in GPU_VENDORS) and "basic" not in lower and not any(
                part in seen for part in lower.replace("(r)", "").replace("(tm)", "").split() if len(part) > 3):
            msg = (f"A placa '{name}' não aparece no Vulkan. Atualize o driver gráfico do fabricante para usar a "
                   "GPU; até lá o Jarvix usa a CPU normalmente.")
            report["avisos"].append(msg)
            print(f"AVISO: {msg}")

    # CPU sem AVX: medido nesta máquina (variante genérica do ggml), comandos
    # com o small q8_0 levaram ~12 s; só AVX ~3,0 s; AVX2 ~2,2 s.
    if not hw.error and "AVX" not in cpu.features:
        msg = ("CPU sem AVX: sem GPU compatível, cada comando pode levar mais de 10 s. "
               "O Jarvix funciona, mas fica lento demais para uso diário.")
        report["avisos"].append(msg)
        print(f"AVISO: {msg}")
    elif not hw.error and "AVX2" not in cpu.features and not hw.gpus:
        msg = "CPU sem AVX2 e sem GPU compatível: comandos levam ~3 s (medido em simulação)."
        report["avisos"].append(msg)
        print(f"AVISO: {msg}")

    from jarvix import performance
    from jarvix.stt_whispercpp import model_path

    if args.calibrar and hw.gpus:
        gpu = sorted(hw.gpus, key=lambda g: (g.integrated, -g.vram_free_mb))[0]
        for target in performance.PROFILES["equilibrado"].values():
            path = model_path(target.comando.model, target.comando.quant)
            if path.exists():
                hardware.calibrate(path, gpu, hardware.default_threads(cpu), force=True)
    tuned, resolved = performance.apply(settings, hw=hw)
    line = (f"Perfil de desempenho '{settings.stt.performance}' -> {resolved.name} "
            f"({resolved.target.upper() or 'manual'}): {resolved.reason}")
    report["decisoes"].append(line)
    print(line)
    for use, name, quant, beam in (("comandos", tuned.stt.command_model, tuned.stt.quant, tuned.stt.beam_size),
                                   ("ditado", *(lambda d: (d.get("command_model", tuned.stt.command_model),
                                                          d.get("quant", tuned.stt.quant), d.get("beam_size", 5)))(
                                       (tuned.profiles.get("ditado") or {}).get("stt") or {}))):
        path = model_path(name, quant)
        ok = "" if path.exists() else "  <- AUSENTE em models\\whispercpp (rode o tools\\warmup.py)"
        line = f"  {use}: {path.name}, beam {beam}{ok}"
        report["decisoes"].append(line)
        print(line)

    if args.desempenho:
        report["desempenho"] = measure(tuned, resolved, hw, args.repeticoes)

    if args.json:
        Path(args.json).write_text(json.dumps(_anonymize(report), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRelatório salvo em {args.json} (sem nome de usuário nem do computador).")
    return 0


def _anonymize(obj):  # noqa: ANN001, ANN202
    """Tira do relatório o caminho da pasta do usuário e o nome do computador."""
    import os

    home = os.path.expanduser("~")
    host = os.environ.get("COMPUTERNAME", "")
    if isinstance(obj, dict):
        return {k: _anonymize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_anonymize(v) for v in obj]
    if isinstance(obj, str):
        out = obj.replace(home, "%USERPROFILE%").replace(home.replace("\\", "/"), "%USERPROFILE%")
        return out.replace(host, "%COMPUTERNAME%") if host else out
    return obj


def measure(settings, resolved, hw, repeats: int) -> dict:  # noqa: ANN001, PLR0915
    """Latência real: carga do modelo e transcrição de um comando curto."""
    import dataclasses
    import time

    import numpy as np

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from selftest import synthesize_wav

    from jarvix.stt import create_transcriber
    from jarvix.wakeword import WakeWordDetector

    phrase = f"{settings.activation.word}, que horas são?"
    audio = synthesize_wav(phrase)
    result: dict = {"frase": phrase, "repeticoes": repeats}
    if audio is None:
        result["erro"] = "a voz do Windows (SAPI) não gerou áudio; sem medição"
        print(f"AVISO: {result['erro']}")
        return result
    pad = np.zeros(8000, np.float32)
    audio = np.concatenate([pad, audio.astype(np.float32), pad])
    result["audio_s"] = round(len(audio) / 16000, 2)
    detector = WakeWordDetector.from_settings(settings)
    print(f"\nMedindo o comando \"{phrase}\" ({result['audio_s']} s de áudio, {repeats} vezes):")

    targets = [("escolhido", settings.stt)]
    if resolved and resolved.target == "gpu":
        cpu_tier = __import__("jarvix.performance", fromlist=["PROFILES"]).PROFILES[resolved.name]["cpu"].comando
        targets.append(("cpu", dataclasses.replace(settings.stt, device="cpu", command_model=cpu_tier.model,
                                                   wake_model=cpu_tier.model, quant=cpu_tier.quant)))
    for label, stt in targets:
        entry: dict = {}
        try:
            started = time.perf_counter()
            tr = create_transcriber(stt.command_model, stt)
            entry["carga_s"] = round(time.perf_counter() - started, 2)
            entry["motor"] = tr.describe()
            entry["fallback"] = getattr(tr, "fallback_reason", "")
            if label == "escolhido" and resolved and resolved.target == "cpu":
                entry["fallback"] = resolved.reason  # o motivo real (sem GPU, driver, VRAM...)
            elif label == "cpu":
                entry["fallback"] = ""  # comparação pedida, não é fallback
            tr.transcribe(audio)  # aquece (shaders do Vulkan, buffers)
            times, texts = [], []
            for _ in range(max(1, repeats)):
                t0 = time.perf_counter()
                texts.append(tr.transcribe(audio))
                times.append(time.perf_counter() - t0)
            times.sort()
            entry["transcricao_mediana_s"] = round(times[len(times) // 2], 3)
            entry["transcricao_max_s"] = round(times[-1], 3)
            entry["texto"] = texts[-1]
            entry["ativou"] = detector.detect(texts[-1]) is not None
            entry["latencia_estimada_s"] = round(entry["transcricao_mediana_s"] + settings.audio.silence_ms / 1000, 2)
            print(f"  {label:9s} {entry['motor']}: carga {entry['carga_s']}s | transcrição {entry['transcricao_mediana_s']}s "
                  f"(máx {entry['transcricao_max_s']}s) | fim da fala -> decisão ~{entry['latencia_estimada_s']}s | "
                  f"ouviu \"{entry['texto']}\"{'' if entry['ativou'] else '  (NÃO reconheceu a palavra)'}")
            if entry["fallback"]:
                print(f"            fallback: {entry['fallback']}")
        except Exception as exc:  # noqa: BLE001 - o diagnóstico registra e segue
            entry["erro"] = f"{type(exc).__name__}: {exc}"
            print(f"  {label:9s} FALHOU: {entry['erro']}")
        result[label] = entry
    lat = (result.get("escolhido") or {}).get("latencia_estimada_s")
    if lat is not None:
        verdict = ("bom para comandos (< 2 s)" if lat < 2 else "utilizável, mas lento (2 a 4 s)" if lat < 4
                   else "lento demais para uso diário (> 4 s)")
        result["veredito"] = verdict
        print(f"Veredito para esta máquina: {verdict}. (Voz sintética: confirme com a sua voz.)")
    return result


if __name__ == "__main__":
    sys.exit(main())
