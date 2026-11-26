"""Assistente de configuração do Jarvix (menu numa janela de console).

Aberto pelo atalho "Configurar Jarvix" do menu Iniciar, pelo item
"Configurar..." do ícone da bandeja ou por "Jarvix.exe --configurar". O usuário
só escolhe números; nada de digitar comandos. Usa as ferramentas que já existem
(mic_test, calibrate_wake, hardware_check), sem uma interface gráfica nova.

    python -m jarvix.setup_wizard
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .config import (
    DATA_DIR,
    LOCAL_SETTINGS_PATH,
    LOGS_DIR,
    ROOT,
    app_version,
    load_settings,
    user_commands_path,
)

TOOLS = ROOT / "tools"
PROFILES = {
    "1": ("auto", "Automático (recomendado): escolhe GPU ou CPU pelo hardware"),
    "2": ("economico", "Econômico: PCs antigos ou com pouca memória"),
    "3": ("equilibrado", "Equilibrado"),
    "4": ("alta_precisao", "Alta precisão: modelos maiores no ditado"),
}


def _python(console: bool = True) -> str:
    exe = Path(sys.executable)
    if console and exe.name.lower() == "pythonw.exe":
        candidate = exe.with_name("python.exe")
        if candidate.exists():
            return str(candidate)
    if not console and exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def _launcher() -> Path | None:
    exe = ROOT.parent / "Jarvix.exe"
    return exe if exe.exists() else None


def launch_in_console(args: list[str] | None = None) -> bool:
    """Abre o assistente de configuração numa janela de console nova."""
    try:
        launcher = _launcher()
        cmd = [str(launcher), "--configurar"] if launcher else [_python(True), "-m", "jarvix.setup_wizard"]
        subprocess.Popen(cmd + (args or []), cwd=str(ROOT), creationflags=subprocess.CREATE_NEW_CONSOLE)  # noqa: S603
        return True
    except OSError:
        return False


def start_assistant() -> bool:
    from .single_instance import is_running

    if is_running():
        print("O Jarvix já está aberto (veja o ícone perto do relógio).")
        return True
    launcher = _launcher()
    cmd = [str(launcher)] if launcher else [_python(False), "-m", "jarvix"]
    subprocess.Popen(cmd, cwd=str(ROOT), creationflags=subprocess.DETACHED_PROCESS)  # noqa: S603
    print("Jarvix iniciado. Em alguns segundos aparece o aviso \"Pronto\".")
    return True


def _tool(name: str, *args: str) -> int:
    return subprocess.call([_python(True), str(TOOLS / name), *args], cwd=str(ROOT))  # noqa: S603


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "0"


def _pause() -> None:
    _ask("\n[Enter] para voltar ao menu")


# --------------------------------------------------------------------- ações


def microphone() -> None:
    print("\nO Jarvix usa o microfone PADRÃO do Windows.")
    _tool("list_devices.py")
    if _ask("\nAbrir as configurações de som do Windows para trocar o padrão? [s/N] ").lower() == "s":
        os.startfile("ms-settings:sound")  # noqa: S606
    if _ask("Testar o microfone agora (6 s)? [S/n] ").lower() != "n":
        _tool("mic_test.py", "--seconds", "6")


def test_recognition() -> None:
    word = load_settings().activation.word
    print(f"\nFale, por exemplo: \"{word}, que horas são?\"")
    _tool("mic_test.py", "--seconds", "6")


def wake_word() -> None:
    from .userconfig import update_local
    from .wakeword import normalize_tokens

    current = load_settings().activation.word
    print(f"\nPalavra de ativação atual: {current}")
    new = _ask("Nova palavra (Enter = manter): ")
    if not new:
        return
    letters = "".join(normalize_tokens(new))
    if len(letters) < 4:
        print("Palavra curta demais (menos de 4 letras): o reconhecimento erra mais. Não salvei.")
        return
    update_local({"activation": {"word": new, "aliases": []}})
    print(f"Salvo: a palavra agora é \"{new}\" (vale ao reiniciar o Jarvix).")
    if _ask("Calibrar com a sua voz agora (grava ~12 frases, 2 min)? [s/N] ").lower() == "s":
        _tool("calibrate_wake.py", "--palavra", new)


def test_voice() -> None:
    from . import tts

    settings = load_settings()
    engine = tts.create(settings.tts)
    print(f"\nMotor de voz: {getattr(getattr(engine, 'primary', engine), 'name', '?')} "
          f"(voz {settings.tts.piper_voice if settings.tts.engine == 'piper' else settings.tts.sapi_voice})")
    engine.say(f"Olá! Eu sou o Jarvix. Para me chamar, diga {settings.activation.word}.")


def hardware() -> None:
    measure = _ask("\nMedir também a velocidade (leva ~30 s)? [S/n] ").lower() != "n"
    _tool("hardware_check.py", *(["--desempenho"] if measure else []))


def performance() -> None:
    from .userconfig import update_local

    print(f"\nPerfil atual: {load_settings().stt.performance}")
    for key, (_, label) in PROFILES.items():
        print(f"  {key}. {label}")
    choice = _ask("Escolha (Enter = manter): ")
    if choice in PROFILES:
        name = PROFILES[choice][0]
        missing = _missing_models("equilibrado" if name == "auto" else name)
        if missing:
            print("Atenção: este perfil usa modelos que não vieram nesta instalação:\n  " + "\n  ".join(missing) +
                  "\nSem eles o Jarvix usa os modelos incluídos (perfil equilibrado/econômico).")
        update_local({"stt": {"performance": name}})
        print(f"Salvo: {name} (vale ao reiniciar o Jarvix).")


def _missing_models(profile: str) -> list[str]:
    from .performance import PROFILES as TIERS
    from .stt_whispercpp import model_path

    names = {model_path(c.model, c.quant).name for t in TIERS.get(profile, {}).values() for c in (t.comando, t.ditado)}
    return sorted(n for n in names if not model_path(*_split(n)).exists())


def _split(filename: str) -> tuple[str, str]:
    """'ggml-small-q8_0.bin' -> ('small', 'q8_0')."""
    stem = filename[len("ggml-"):-len(".bin")]
    for quant in ("q8_0", "q5_0", "q5_1", "q4_0"):
        if stem.endswith("-" + quant):
            return stem[: -len(quant) - 1], quant
    return stem, ""


def open_settings() -> None:
    from .userconfig import ensure_local_file

    ensure_local_file()
    print(f"\nAbrindo:\n  {LOCAL_SETTINGS_PATH}  (suas preferências)\n  {user_commands_path()}  (seus comandos)")
    subprocess.Popen(["notepad.exe", str(LOCAL_SETTINGS_PATH)])  # noqa: S603, S607
    subprocess.Popen(["notepad.exe", str(user_commands_path())])  # noqa: S603, S607


def open_data() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    os.startfile(str(DATA_DIR))  # noqa: S606


def stop_assistant() -> None:
    from .single_instance import is_running, request_stop

    if not is_running():
        print("\nO Jarvix não está aberto.")
    elif request_stop():
        print("\nPedido enviado: o Jarvix vai encerrar em instantes.")
    else:
        print("\nNão consegui falar com o Jarvix aberto. Use o ícone perto do relógio > Sair.")


MENU = [
    ("1", "Microfone (escolher e testar)", microphone),
    ("2", "Testar o reconhecimento de voz", test_recognition),
    ("3", "Trocar a palavra de ativação", wake_word),
    ("4", "Testar a voz do assistente", test_voice),
    ("5", "Ver o hardware e o modelo escolhido", hardware),
    ("6", "Escolher o perfil de desempenho", performance),
    ("7", "Abrir as configurações (bloco de notas)", open_settings),
    ("8", "Abrir a pasta de dados e logs", open_data),
    ("9", "Iniciar o assistente", start_assistant),
    ("10", "Encerrar o assistente", stop_assistant),
]


def main() -> int:
    os.system("")  # liga as cores/acentos do console do Windows  # noqa: S605
    while True:
        settings = load_settings()
        print("\n" + "=" * 60)
        print(f" Jarvix {app_version()} — configuração")
        print(f" Palavra de ativação: {settings.activation.word} | perfil: {settings.stt.performance}")
        print("=" * 60)
        for key, label, _ in MENU:
            print(f" {key:>2}. {label}")
        print("  0. Sair")
        choice = _ask("\nEscolha: ")
        if choice in ("0", ""):
            return 0
        action = next((fn for key, _, fn in MENU if key == choice), None)
        if action is None:
            continue
        try:
            action()
        except KeyboardInterrupt:
            print("\n(interrompido)")
        except Exception as exc:  # noqa: BLE001 - o menu nunca cai
            print(f"\nNão deu certo: {exc}")
        _pause()


if __name__ == "__main__":
    sys.exit(main())
