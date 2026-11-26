"""Monta a árvore de instalação do Jarvix (usado pelo installer/build_installer.ps1).

    .venv\\Scripts\\python installer\\prepare_build.py --vs-redist <pasta VC\\Redist\\MSVC\\x.y\\x64>

Resultado em installer/_build/Jarvix/, exatamente como fica em {app}:

    Jarvix.exe            (compilado depois pelo build_installer.ps1)
    runtime/              Python 3.11.9 embeddable oficial + dependências já instaladas
                          + runtime do Visual C++ (app-local)
    app/                  código (jarvix, tools, config de distribuição, docs, testes)
    models/               modelos essenciais (whisper.cpp, voz Piper, ECAPA)
    licencas/             avisos de terceiros, textos de licença e fontes GPL

Nada aqui acessa dados pessoais: gravações (bench/dataset*), voices/, logs/,
settings.local.yaml, browser_profile e util.txt nunca entram, e uma varredura
final falha o build se encontrar nomes/caminhos pessoais conhecidos.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CACHE = REPO / "installer" / "_cache"
OUT = REPO / "installer" / "_build" / "Jarvix"
VENV_PY = REPO / ".venv" / "Scripts" / "python.exe"

EMBED_URL = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
EMBED_SHA256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"
PIPER_SDIST = "https://files.pythonhosted.org/packages/source/p/piper-tts/piper_tts-1.8.0.tar.gz"
# GPL-3: o "código-fonte correspondente" do binário do piper-tts é a tag v1.8.0
# do piper1-gpl (com os arquivos de compilação) mais o espeak-ng no commit que
# ela compila (libpiper/CMakeLists.txt: GIT_TAG 724808c). O sdist do PyPI não
# traz nenhum dos dois.
PIPER_TAG = "https://github.com/OHF-Voice/piper1-gpl/archive/refs/tags/v1.8.0.tar.gz"
ESPEAK_COMMIT = "https://github.com/espeak-ng/espeak-ng/archive/724808c.tar.gz"

ESSENTIAL_MODELS = [
    "whispercpp/ggml-large-v3-turbo-q4_0.bin",
    "whispercpp/ggml-small-q8_0.bin",
    "whispercpp/ggml-small-q5_0.bin",
    "piper/pt_BR-cadu-medium.onnx",
    "piper/pt_BR-cadu-medium.onnx.json",
    "piper/pt_BR-cadu-medium.MODEL_CARD.txt",
]
OPTIONAL_MODEL_DIRS = ["ecapa"]  # trava por voz (desligada por padrão), Apache-2.0

APP_DIRS = ["jarvix", "tools", "tests", "docs", "config"]
APP_FILES = ["README.md", "requirements.txt"]
BENCH_FILES = ["bench/referencia_ditado_01.txt", "bench/hipotese_jarvix_baseline_2026-11-24.txt"]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "_src", "_build", "settings.local.yaml",
                                "calibracao.json", "*.part")
VC_RUNTIME = ["msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll",
              "concrt140.dll", "vcomp140.dll"]

# Nada disto pode aparecer no que vai para o instalador.
# Termos pessoais extras (um por linha), fora do git: nomes de projetos,
# e-mails, nomes próprios que não podem ir no instalador.
PERSONAL_EXTRA_FILE = REPO / "installer" / "termos_pessoais.local.txt"


def personal_pattern() -> re.Pattern[str]:
    """O que denuncia dados desta máquina: montado na hora, nunca escrito no código.

    Nome do usuário do Windows, a pasta dele, o caminho do repositório, e-mails
    e os termos de installer/termos_pessoais.local.txt (ignorado pelo git).
    """
    terms = {REPO.as_posix(), str(REPO), Path.home().as_posix(), str(Path.home())}
    user = os.environ.get("USERNAME", "")
    if len(user) >= 3:
        terms.add(user)
    if PERSONAL_EXTRA_FILE.exists():
        terms |= {t.strip() for t in PERSONAL_EXTRA_FILE.read_text(encoding="utf-8").splitlines()
                  if t.strip() and not t.startswith("#")}
    parts = [re.escape(t) for t in sorted(terms, key=len, reverse=True) if t]
    parts.append(r"[\w.+-]+@(?:gmail|hotmail|outlook|yahoo)\.com")
    return re.compile("|".join(parts), re.I)


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 24):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, target: Path) -> Path:
    if not target.exists():
        log(f"baixando {url}")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with urllib.request.urlopen(url, timeout=120) as resp, open(part, "wb") as fh:  # noqa: S310
            shutil.copyfileobj(resp, fh)
        part.replace(target)
    return target


# -------------------------------------------------------------------- runtime


def build_runtime(vs_redist: Path) -> Path:
    runtime = OUT / "runtime"
    embed = download(EMBED_URL, CACHE / "python-3.11.9-embed-amd64.zip")
    if sha256(embed) != EMBED_SHA256:
        raise SystemExit("SHA-256 do Python embeddable não confere; apague installer/_cache e tente de novo.")
    with zipfile.ZipFile(embed) as z:
        z.extractall(runtime)
    # Caminhos do Python privado: a biblioteca padrão (zip), as dependências e o código.
    (runtime / "python311._pth").write_text(
        "python311.zip\n.\nLib\\site-packages\n..\\app\nimport site\n", encoding="ascii")
    # Runtime do Visual C++ ao lado do python.exe: torch, numpy, pywin32... o
    # carregam daqui num Windows sem o VC++ Redistributable.
    for dll in VC_RUNTIME:
        src = next((p for sub in ("Microsoft.VC143.CRT", "Microsoft.VC143.OpenMP") for p in [vs_redist / sub / dll]
                    if p.exists()), None)
        if src is None:
            raise SystemExit(f"{dll} não encontrado em {vs_redist}")
        shutil.copy2(src, runtime / dll)

    lock = CACHE / "requirements.lock"
    frozen = subprocess.run([str(VENV_PY), "-m", "pip", "list", "--format=freeze", "--exclude-editable",
                             "--exclude", "pip", "--exclude", "setuptools", "--exclude", "wheel"],
                            capture_output=True, text=True, check=True).stdout.splitlines()
    lock.write_text("\n".join(x for x in frozen if "==" in x) + "\n", encoding="utf-8")
    wheels = CACHE / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    torch = [x for x in frozen if re.match(r"^(torch|torchaudio)==", x)]
    others = CACHE / "requirements.others.lock"
    others.write_text("\n".join(x for x in frozen if "==" in x and x not in torch) + "\n", encoding="utf-8")
    log("wheels nas versões exatas da .venv validada")
    subprocess.run([str(VENV_PY), "-m", "pip", "wheel", "--no-deps", "-w", str(wheels), "--quiet", *torch,
                    "--index-url", "https://download.pytorch.org/whl/cpu"], check=True)
    subprocess.run([str(VENV_PY), "-m", "pip", "wheel", "--no-deps", "-w", str(wheels), "--quiet", "-r", str(others)],
                   check=True)
    site = runtime / "Lib" / "site-packages"
    log("instalando as dependências no Python privado")
    subprocess.run([str(VENV_PY), "-m", "pip", "install", "--no-deps", "--no-index", "--find-links", str(wheels),
                    "--target", str(site), "--no-compile", "--quiet", "-r", str(lock)], check=True)
    shutil.rmtree(site / "bin", ignore_errors=True)  # scripts de console do pip: o Jarvix não usa
    return runtime


# ------------------------------------------------------------------------ app


def distribution_commands(text: str) -> str:
    """commands.yaml de distribuição: o 'modo trabalho' é desta máquina.

    Desliga o comando e troca as pastas de projeto dele (e o comentário que as
    cita) por exemplos, sem precisar saber quais são.
    """
    start = text.index("  - id: modo_trabalho\n")
    end = text.index("\n  - id:", start + 1)
    block = text[start:end]
    if "\n    enabled: false\n" not in block:  # o versionado já vem desligado
        block = block.replace("  - id: modo_trabalho\n", "  - id: modo_trabalho\n    enabled: false\n", 1)
    counter = iter(range(1, 100))
    block = re.sub(r'(\n\s+- )"[^"\n]+"', lambda m: f'{m.group(1)}"C:/caminho/do/projeto-{next(counter)}"', block)
    text = text[:start] + block + text[end:]
    text = re.sub(r"Eles esperam [^\n]+\n  # ao lado da pasta do Jarvix",
                  "Eles esperam as pastas dos seus\n  # projetos", text, count=1)
    return text


def build_app(version: str) -> Path:
    app = OUT / "app"
    for d in APP_DIRS:
        shutil.copytree(REPO / d, app / d, ignore=IGNORE)
    for f in APP_FILES:
        shutil.copy2(REPO / f, app / f)
    (app / "bench" / "roteiros").mkdir(parents=True)
    for f in (REPO / "bench" / "roteiros").glob("*.yaml"):
        shutil.copy2(f, app / "bench" / "roteiros" / f.name)
    for f in BENCH_FILES:
        shutil.copy2(REPO / f, app / f)
    commands = app / "config" / "commands.yaml"
    commands.write_text(distribution_commands(commands.read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copy2(CACHE / "requirements.lock", app / "requirements.lock")
    native = REPO / "native" / "modelos_gerados.json"
    (app / "native").mkdir()
    shutil.copy2(native, app / "native" / native.name)
    info = {"versao": version, "gerado_em": datetime.now().isoformat(timespec="seconds"),
            "python": "3.11.9 (embeddable oficial)"}
    (app / "version.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    # A marca que faz o Jarvix usar %LOCALAPPDATA%\Jarvix para os dados do usuário.
    (app / "instalacao.json").write_text(json.dumps({"instalado": True, "versao": version}), encoding="utf-8")
    return app


def build_models() -> dict:
    models = OUT / "models"
    entries = {}
    for rel in ESSENTIAL_MODELS:
        src = REPO / "models" / rel
        if not src.exists():
            raise SystemExit(f"modelo essencial ausente: models/{rel} (rode tools/warmup.py)")
        dst = models / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        entries[rel] = {"sha256": sha256(dst), "bytes": dst.stat().st_size}
    for d in OPTIONAL_MODEL_DIRS:
        if (REPO / "models" / d).exists():
            shutil.copytree(REPO / "models" / d, models / d, ignore=IGNORE)
    (OUT / "app" / "modelos.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return entries


def build_licenses(runtime: Path) -> None:
    lic = OUT / "licencas"
    lic.mkdir()
    shutil.copy2(runtime / "LICENSE.txt", lic / "Python-LICENSE.txt")
    shutil.copy2(REPO / "jarvix" / "bin" / "whispercpp" / "LICENSE-whisper.cpp.txt", lic / "whisper.cpp-LICENSE.txt")
    shutil.copy2(REPO / "docs" / "LICENCAS.md", lic / "AUDITORIA_LICENCAS.md")
    shutil.copy2(REPO / "docs" / "licencas_dependencias.csv", lic / "dependencias.csv")
    # GPL-3.0: o código-fonte correspondente do piper-tts (que embute o
    # espeak-ng) acompanha a distribuição.
    src = lic / "fontes"
    src.mkdir()
    for url, name in ((PIPER_SDIST, "piper_tts-1.8.0.tar.gz"), (PIPER_TAG, "piper1-gpl-v1.8.0.tar.gz"),
                      (ESPEAK_COMMIT, "espeak-ng-724808c.tar.gz")):
        shutil.copy2(download(url, CACHE / name), src / name)
    import tarfile

    with tarfile.open(CACHE / "espeak-ng-724808c.tar.gz") as tar:
        member = next(m for m in tar.getmembers() if m.name.count("/") == 1 and m.name.endswith("/COPYING"))
        (lic / "espeak-ng-GPL-3.0-COPYING.txt").write_bytes(tar.extractfile(member).read())
    site = runtime / "Lib" / "site-packages"
    piper_lic = next(site.glob("piper_tts-*.dist-info/licenses/COPYING"), None)
    if piper_lic:
        shutil.copy2(piper_lic, lic / "piper-tts-GPL-3.0-COPYING.txt")
    (lic / "LEIA-ME.txt").write_text(
        "Componentes de terceiros do Jarvix\n"
        "==================================\n\n"
        "O Jarvix (versão Alpha) ainda não tem licença própria definida. Ele usa e\n"
        "redistribui componentes de terceiros, cada um sob a sua licença:\n\n"
        "* Python 3.11.9 (PSF License): Python-LICENSE.txt\n"
        "* whisper.cpp / ggml (MIT): whisper.cpp-LICENSE.txt\n"
        "* Pesos do Whisper, OpenAI (MIT), inclusive as quantizações em models\\whispercpp\n"
        "* Voz Piper pt_BR-cadu-medium: models\\piper\\pt_BR-cadu-medium.MODEL_CARD.txt\n"
        "* piper-tts 1.8.0 e o espeak-ng embutido nele (GPL-3.0-or-later):\n"
        "  piper-tts-GPL-3.0-COPYING.txt e espeak-ng-GPL-3.0-COPYING.txt.\n"
        "  Código-fonte correspondente em fontes\\: piper1-gpl-v1.8.0.tar.gz (tag v1.8.0,\n"
        "  com os arquivos de compilação), espeak-ng-724808c.tar.gz (o commit que essa\n"
        "  versão compila) e piper_tts-1.8.0.tar.gz (pacote-fonte do PyPI).\n"
        "* Runtime do Visual C++ (redistribuível da Microsoft): runtime\\*.dll\n"
        "* Pacotes Python: cada um traz a licença na própria pasta *.dist-info em\n"
        "  runtime\\Lib\\site-packages; lista completa em dependencias.csv\n\n"
        "Detalhes e obrigações: AUDITORIA_LICENCAS.md.\n", encoding="utf-8")


# ---------------------------------------------------------------- verificações


def scan_personal() -> None:
    pattern = personal_pattern()
    bad = []
    for path in OUT.rglob("*"):
        if path.suffix.lower() not in {".py", ".yaml", ".yml", ".md", ".txt", ".json", ".ps1", ".bat", ".csv", ".cfg"}:
            continue
        if "site-packages" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in pattern.finditer(text):
            bad.append(f"{path.relative_to(OUT)}: {m.group(0)!r}")
    def personal_path(p: Path) -> bool:
        rel = p.relative_to(OUT).parts
        if "site-packages" in rel:  # ex.: piper/espeak-ng-data/voices são vozes sintéticas, não perfis
            return False
        return (p.name in {"settings.local.yaml", "util.txt", "manifest.csv", "diagnostico_jarvix.json"}
                or any(part in {"browser_profile", "voices", "logs"} for part in rel)
                or any(part.startswith("dataset") for part in rel[:-1]))  # pastas de gravação, não dataset.py

    forbidden = [p for p in OUT.rglob("*") if personal_path(p)]
    if bad or forbidden:
        raise SystemExit("Dados pessoais no build:\n" + "\n".join(bad[:30] + [str(f) for f in forbidden[:30]]))
    log("varredura de dados pessoais: limpa")


def compile_and_smoke(runtime: Path) -> None:
    py = runtime / "python.exe"
    log("pré-compilando .pyc (inicialização mais rápida, inclusive em pasta só de leitura)")
    subprocess.run([str(py), "-m", "compileall", "-q", "-j", "0", str(OUT / "app"), str(runtime / "Lib")],
                   check=False, stdout=subprocess.DEVNULL)
    env = {**os.environ, "JARVIX_DATA": str(CACHE / "_smoke_data")}
    env.pop("PYTHONPATH", None)
    code = ("import jarvix, torch, piper, onnxruntime, numpy, sounddevice, pystray, yaml;"
            "from jarvix.stt_whispercpp import library; print('ok', jarvix.__version__, library().version)")
    out = subprocess.run([str(py), "-I", "-c", code], capture_output=True, text=True, env=env, cwd=str(OUT / "app"))
    if out.returncode != 0:
        raise SystemExit(f"Python privado não importa as dependências:\n{out.stderr[-3000:]}")
    log(f"Python privado: {out.stdout.strip()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--vs-redist", required=True, help="...\\VC\\Redist\\MSVC\\<ver>\\x64")
    parser.add_argument("--version", default=None)
    args = parser.parse_args()
    sys.path.insert(0, str(REPO))
    from jarvix import __version__

    version = args.version or __version__
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    runtime = build_runtime(Path(args.vs_redist))
    build_app(version)
    models = build_models()
    build_licenses(runtime)
    scan_personal()
    compile_and_smoke(runtime)
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    log(f"pronto: {OUT} ({size / 2**30:.2f} GB, {len(models)} modelos essenciais)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
