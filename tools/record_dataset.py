"""Gravação guiada do conjunto de testes do Jarvix.

Mostra uma frase por vez, grava o microfone padrão do Windows (o mesmo do
assistente) e para sozinho quando você termina de falar. Cada gravação vai
para bench/dataset/ com uma linha no manifest.csv. Essa pasta fica fora do
git: são gravações da sua voz.

    # 1. Ver o roteiro inteiro (não grava nada; pode exportar para ler antes)
    .venv\\Scripts\\python tools\\record_dataset.py --listar
    .venv\\Scripts\\python tools\\record_dataset.py --listar --exportar bench\\dataset\\roteiro.md

    # 2. Sessão principal, quarto silencioso (pode parar com q e retomar depois)
    .venv\\Scripts\\python tools\\record_dataset.py --ambiente silencioso

    # 3. Uma categoria só
    .venv\\Scripts\\python tools\\record_dataset.py --ambiente silencioso --categorias ditado

    # 4. 20 comandos com ruído de fundo (mesma escolha sempre, para comparar)
    .venv\\Scripts\\python tools\\record_dataset.py --ambiente ventilador --categorias comandos --amostra 20

    # 5. Ruído ambiente sem fala (5 min cada; dá para sair de perto)
    .venv\\Scripts\\python tools\\record_dataset.py --categorias ruido

    # 6. Conjunto complementar de uma palavra de ativação (padrão: activation.word)
    .venv\\Scripts\\python tools\\record_dataset.py --roteiro ativacao --listar
    .venv\\Scripts\\python tools\\record_dataset.py --roteiro ativacao --palavra Atlas
    .venv\\Scripts\\python tools\\record_dataset.py --roteiro ativacao --ambiente ventilador --amostra 20

O roteiro "padrao" (bench/dataset/) foi gravado com "Jarvix" e continua com
essa palavra, para os benchmarks antigos seguirem comparáveis. O roteiro
"ativacao" vai para bench/dataset_ativacao_<palavra>/, com split próprio.

O áudio é salvo BRUTO (sem o ganho do Jarvix) em WAV float32: o benchmark
reaplica o mesmo ganho e o mesmo VAD do assistente sobre ele. Já gravado
(mesmo id + ambiente) é pulado; use --refazer para regravar.
"""

from __future__ import annotations

import argparse
import dataclasses
import queue
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvix.audio import AutoGain, list_input_devices, resolve_input_device  # noqa: E402
from jarvix.config import load_commands, load_settings  # noqa: E402
from jarvix.dataset import (  # noqa: E402
    ACTIVATION_CATEGORIES,
    AMBIENT,
    CATEGORIES,
    DATASET_DIR,
    LEGACY_WAKE_WORD,
    activation_dataset_dir,
    build_activation_script,
    MANIFEST_NAME,
    TWO_STEP,
    ManifestRow,
    ScriptItem,
    build_script,
    read_manifest,
    sample,
    upsert_manifest,
)

SAMPLE_RATE = 16000
BLOCK = 512
# Sem nenhuma fala neste tempo depois do Enter, a tentativa é abortada.
NO_SPEECH_TIMEOUT_S = 8.0

CATEGORY_HELP = {
    "comandos": "Comandos do commands.yaml. Fale como falaria com o Jarvix no dia a dia.",
    "quase_ativacao": "Frases SEM 'Jarvix'. Medem disparo falso: o certo é nada acontecer.",
    "ditado": "Textos longos (mais de 30 s). Leia em ritmo normal de ditado.",
    "numeros": "Horários, valores e datas. Fale por extenso, do jeito natural.",
    "homofonos": "Palavras de mesmo som. Leia naturalmente; o contexto decide a grafia.",
    "tecnicos": "Termos técnicos e em inglês. Pronuncie como você pronuncia no trabalho.",
    "ruido": "Só o ambiente, sem falar com o assistente. Pode sair de perto durante a gravação.",
    "ativacao_isolada": "Só a palavra de ativação, de jeitos diferentes. O assistente deve acordar.",
    "semelhantes": "Palavras parecidas com a de ativação. NÃO deve ativar.",
    "conversa": "Conversa normal, sem chamar o assistente. NÃO deve ativar.",
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--roteiro", choices=("padrao", "ativacao"), default="padrao",
                   help="padrao = bench/dataset (gravado com 'Jarvix'); ativacao = conjunto da palavra de ativação.")
    p.add_argument("--palavra", help="Com --roteiro ativacao: a palavra (padrão: activation.word).")
    p.add_argument("--ambiente", default="silencioso",
                   help="Rótulo do ambiente desta sessão (silencioso, ventilador, tv...).")
    p.add_argument("--categorias", default=None,
                   help=f"Lista separada por vírgula. Opções: {', '.join(CATEGORIES)}.")
    p.add_argument("--split", choices=("dev", "teste", "todos"), default="todos")
    p.add_argument("--amostra", type=int, help="Grava só N itens (escolha fixa).")
    p.add_argument("--ambiente-s", type=float, default=300.0, help="Duração de cada gravação de ruído.")
    p.add_argument("--refazer", action="store_true", help="Regrava itens que já estão no manifesto.")
    p.add_argument("--listar", action="store_true", help="Só mostra o roteiro.")
    p.add_argument("--exportar", help="Com --listar: salva o roteiro em Markdown.")
    p.add_argument("--dir", default=None,
                   help="Pasta do conjunto (padrão bench/dataset ou bench/dataset_ativacao_<palavra>).")
    p.add_argument("--microfone", help="Rótulo do microfone no manifesto (padrão: nome do dispositivo).")
    p.add_argument("--fonte-sapi", action="store_true",
                   help="Autoteste: usa a voz SAPI no lugar do microfone, sem perguntas. "
                        "Use com --dir numa pasta temporária; não serve como dado real.")
    return p.parse_args()


# ---------------------------------------------------------------- roteiro


def resolve_roteiro(args: argparse.Namespace) -> None:
    """Preenche palavra, pasta e categorias conforme o roteiro."""
    if args.roteiro == "ativacao":
        args.palavra = args.palavra or load_settings().activation.word
        args.dir = args.dir or str(activation_dataset_dir(args.palavra))
        args.categorias = args.categorias or ",".join(ACTIVATION_CATEGORIES)
        args._valid = ACTIVATION_CATEGORIES
    else:
        if args.palavra and args.palavra != LEGACY_WAKE_WORD:
            raise SystemExit("O roteiro 'padrao' (bench/dataset) foi gravado com 'Jarvix' e não muda de palavra. "
                             "Para outra palavra use --roteiro ativacao --palavra ...")
        args.palavra = LEGACY_WAKE_WORD
        args.dir = args.dir or str(DATASET_DIR)
        args.categorias = args.categorias or ",".join(c for c in CATEGORIES if c != "ruido")
        args._valid = CATEGORIES


def select_items(args: argparse.Namespace) -> list[ScriptItem]:
    commands = load_commands()
    if args.roteiro == "ativacao":
        items = build_activation_script(commands, args.palavra)
    else:
        items = build_script(commands, wake_word=LEGACY_WAKE_WORD)
    wanted = [c.strip() for c in args.categorias.split(",") if c.strip()]
    unknown = set(wanted) - set(args._valid)
    if unknown:
        raise SystemExit(f"Categoria desconhecida: {', '.join(sorted(unknown))}. Opções: {', '.join(args._valid)}")
    items = [it for it in items if it.categoria in wanted]
    if args.split != "todos":
        items = [it for it in items if it.split in (args.split, "metades")]
    if args.amostra:
        items = sample(items, args.amostra, salt=args.ambiente)
    return items


def render_script(items: list[ScriptItem]) -> str:
    lines = ["# Roteiro de gravação do Jarvix", ""]
    current = None
    for it in items:
        if it.categoria != current:
            current = it.categoria
            lines += ["", f"## {current}", "", CATEGORY_HELP.get(current, ""), ""]
        if it.forma == AMBIENT:
            lines.append(f"- `{it.id}` ({it.split}) — {it.instrucao}")
        else:
            lines.append(f"- `{it.id}` ({it.split}) — {it.texto}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------- gravação


@dataclasses.dataclass
class Take:
    raw: np.ndarray
    speech_found: bool
    stopped_by: str  # fim_da_fala | teto | sem_fala | tempo


class BlockSource:
    """Blocos brutos de 32 ms: microfone de verdade ou áudio pronto (autoteste)."""

    def __init__(self, channel: int, device: int | None) -> None:
        self.channel = channel
        self.device = device
        self._queue: queue.Queue[np.ndarray] = queue.Queue()
        self._stream = None

    def __enter__(self) -> BlockSource:
        import sounddevice as sd

        def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001, ARG001
            self._queue.put(indata[:, self.channel].copy())

        self._stream = sd.InputStream(device=self.device, channels=self.channel + 1, samplerate=SAMPLE_RATE,
                                      blocksize=BLOCK, dtype="float32", callback=callback)
        self._stream.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()

    def get(self) -> np.ndarray:
        return self._queue.get(timeout=2.0)


class ArraySource:
    def __init__(self, audio: np.ndarray) -> None:
        pad = (-len(audio)) % BLOCK
        self.audio = np.concatenate([audio, np.zeros(pad, np.float32)]).astype(np.float32)
        self.pos = 0

    def __enter__(self) -> ArraySource:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self) -> np.ndarray:
        if self.pos >= len(self.audio):
            return np.zeros(BLOCK, np.float32)  # silêncio depois do fim
        block = self.audio[self.pos:self.pos + BLOCK]
        self.pos += BLOCK
        return block


def record(source, item: ScriptItem, settings, vad_model, ambient_s: float, live: bool) -> Take:  # noqa: ANN001
    """Grava um item. Fala: para depois de `silencio_fim_s` de silêncio."""
    from jarvix.vad import SpeechSegmenter

    is_ambient = item.forma == AMBIENT
    limit_s = ambient_s if is_ambient else item.max_s
    audio_cfg = dataclasses.replace(
        settings.audio,
        silence_ms=int(max(item.silencio_fim_s, 0.3) * 1000),
        max_speech_ms=int(limit_s * 1000) + 1000,  # o VAD nunca corta antes do teto
        cut_search_ms=0,
    )
    segmenter = SpeechSegmenter(audio_cfg, model=vad_model)
    segmenter.reset()
    agc = AutoGain(settings.audio.gain, max_gain=settings.audio.max_gain)

    blocks: list[np.ndarray] = []
    speech_found = False
    started = time.monotonic()
    last_print = -10.0
    max_blocks = int(limit_s * SAMPLE_RATE / BLOCK)
    stopped_by = "teto"
    with source:
        while len(blocks) < max_blocks:
            raw = source.get()
            blocks.append(raw)
            if is_ambient:
                elapsed = len(blocks) * BLOCK / SAMPLE_RATE
                if live and elapsed - last_print >= 10:
                    last_print = elapsed
                    print(f"\r  gravando ruído... {elapsed:4.0f}/{limit_s:.0f} s", end="", flush=True)
                continue
            # O mesmo caminho do assistente: ganho e VAD sobre o bloco.
            out = segmenter.push(agc.process(raw))
            if segmenter._triggered:  # noqa: SLF001 - só para saber se já houve fala
                speech_found = True
            if out is not None:
                speech_found = True
                stopped_by = "fim_da_fala"
                break
            if not speech_found and len(blocks) * BLOCK / SAMPLE_RATE > NO_SPEECH_TIMEOUT_S:
                stopped_by = "sem_fala"
                break
        else:
            stopped_by = "tempo" if is_ambient else "teto"
    if is_ambient and live:
        print()
    _ = started
    return Take(np.concatenate(blocks).astype(np.float32), speech_found or is_ambient, stopped_by)


def take_report(take: Take) -> tuple[str, list[str]]:
    audio = take.raw
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    head = audio[: int(0.3 * SAMPLE_RATE)]
    noise_rms = float(np.sqrt(np.mean(head ** 2))) if head.size else 0.0
    clipped = int(np.sum(np.abs(audio) >= 0.999))

    def db(x: float) -> str:
        return f"{20 * np.log10(max(x, 1e-9)):.0f} dBFS"

    line = (f"{len(audio) / SAMPLE_RATE:.1f} s | pico {db(peak)} | ruído inicial {db(noise_rms)} | "
            f"amostras saturadas {clipped}")
    warnings = []
    if take.stopped_by == "sem_fala":
        warnings.append("não ouvi fala nenhuma (microfone mudo? canal errado?)")
    if take.stopped_by == "teto":
        warnings.append("atingiu o tempo máximo antes de você parar de falar")
    if clipped:
        warnings.append("o sinal saturou: afaste um pouco o microfone ou baixe o volume de entrada")
    if 0 < peak < 0.03 and take.stopped_by != "tempo":
        warnings.append("sinal muito baixo (pico abaixo de -30 dBFS); o Jarvix compensa, mas anote")
    return line, warnings


def save_wav(path: Path, audio: np.ndarray) -> None:
    from scipy.io import wavfile

    path.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(path, SAMPLE_RATE, audio.astype(np.float32))


def play(audio: np.ndarray) -> None:
    import sounddevice as sd

    peak = float(np.max(np.abs(audio))) or 1.0
    sd.play(audio * min(0.8 / peak, 30.0), SAMPLE_RATE)  # só para ouvir: nivela o volume
    sd.wait()


def sapi_audio(item: ScriptItem, ambient_s: float) -> np.ndarray:
    """Autoteste: fala do item gerada pelo SAPI, com silêncio em volta."""
    from selftest import synthesize_wav

    def silence(s: float) -> np.ndarray:
        rng = np.random.default_rng(len(item.id))
        return (rng.standard_normal(int(s * SAMPLE_RATE)) * 0.001).astype(np.float32)

    if item.forma == AMBIENT:
        return silence(ambient_s)
    parts = [silence(0.6)]
    if item.forma == TWO_STEP:
        wake, _, command = item.texto_ref.partition(". ")
        parts += [synthesize_wav(wake), silence(1.5), synthesize_wav(command)]
    else:
        parts.append(synthesize_wav(item.texto))
    parts.append(silence(4.0))
    if any(p is None for p in parts):
        raise SystemExit("O SAPI não gerou áudio.")
    return np.concatenate(parts).astype(np.float32) * 0.1  # nível de microfone fraco


# -------------------------------------------------------------------- main


def main() -> int:  # noqa: PLR0912, PLR0915
    args = parse_args()
    resolve_roteiro(args)
    items = select_items(args)
    if args.listar:
        text = render_script(items)
        print(text)
        if args.exportar:
            Path(args.exportar).parent.mkdir(parents=True, exist_ok=True)
            Path(args.exportar).write_text(text, encoding="utf-8")
            print(f"Roteiro salvo em {args.exportar}")
        return 0

    settings = load_settings()
    root = Path(args.dir)
    manifest_path = root / MANIFEST_NAME
    done = {r.key for r in read_manifest(manifest_path)}

    def ambient_of(item: ScriptItem) -> str:
        return item.slots.get("ambiente_sugerido") or args.ambiente if item.forma == AMBIENT else args.ambiente

    pending = [it for it in items if args.refazer or (it.id, ambient_of(it)) not in done]
    print(f"Conjunto: {root}  |  ambiente: {args.ambiente}  |  {len(pending)} de {len(items)} itens a gravar")
    if not pending:
        print("Nada a gravar (use --refazer para regravar).")
        return 0

    live = not args.fonte_sapi
    channel = max(0, settings.audio.input_channel)
    device = None
    mic_label = args.microfone or ("SAPI (autoteste)" if not live else "")
    if live:
        device = resolve_input_device(None, SAMPLE_RATE, channel + 1)
        entry = next((d for d in list_input_devices() if d[0] == device), None)
        mic_label = mic_label or (entry[1] if entry else str(device))
        print(f"Microfone: {mic_label} (canal {channel}) — o padrão do Windows, como no assistente.")
        print("Dicas: mesma distância e postura de sempre; não precisa falar 'bonito'.")

    from jarvix.vad import load_vad_model

    vad_model = load_vad_model()

    session = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    current_category = None
    saved = 0
    for number, item in enumerate(pending, 1):
        if item.categoria != current_category:
            current_category = item.categoria
            print(f"\n=== {current_category} ===\n{CATEGORY_HELP.get(current_category, '')}")
        ambient_label = ambient_of(item)
        print(f"\n[{number}/{len(pending)}] {item.id}  ({item.split}, ambiente {ambient_label})")
        if item.instrucao:
            print(f"  {item.instrucao}")
        if item.forma == AMBIENT:
            print(f"  Duração: {args.ambiente_s:.0f} s.")
        else:
            print(f"\n      >>  {item.texto}\n")

        while True:
            if live:
                choice = input("  [Enter] gravar   p pular   q sair > ").strip().lower()
                if choice == "q":
                    print(f"\n{saved} gravação(ões) salvas nesta sessão. Para continuar, rode o mesmo comando.")
                    return 0
                if choice == "p":
                    break
                print("  gravando... fale agora" if item.forma != AMBIENT else "  gravando o ambiente...")
                take = record(BlockSource(channel, device), item, settings, vad_model, args.ambiente_s, live)
            else:
                take = record(ArraySource(sapi_audio(item, args.ambiente_s)), item, settings, vad_model,
                              args.ambiente_s, live)

            line, warns = take_report(take)
            print(f"  {line}")
            for w in warns:
                print(f"  ATENÇÃO: {w}")
            if live:
                choice = input("  [Enter] salvar   r regravar   o ouvir   d descartar > ").strip().lower()
                while choice == "o":
                    play(take.raw)
                    choice = input("  [Enter] salvar   r regravar   o ouvir   d descartar > ").strip().lower()
                if choice == "r":
                    continue
                if choice == "d":
                    break
            elif take.stopped_by == "sem_fala":
                print("  (autoteste: descartado)")
                break

            rel = Path("audio") / ambient_label / f"{item.id}.wav"
            save_wav(root / rel, take.raw)
            upsert_manifest(manifest_path, ManifestRow(
                id=item.id, arquivo=rel.as_posix(), categoria=item.categoria, forma=item.forma,
                split=item.split, ambiente=ambient_label, texto_ref=item.texto_ref, comando=item.comando,
                slots={k: v for k, v in item.slots.items() if k != "ambiente_sugerido"},
                termos=item.termos, duracao_s=round(len(take.raw) / SAMPLE_RATE, 2), microfone=mic_label,
                sessao=session, gravado_em=datetime.now().isoformat(timespec="seconds"),
                palavra_ativacao=item.palavra_ativacao,
            ))
            saved += 1
            print(f"  salvo: {rel.as_posix()}")
            break

    print(f"\nFim do roteiro. {saved} gravação(ões) salvas em {root}.")
    print("Próximo passo:  .venv\\Scripts\\python tools\\benchmark.py --manifest "
          f"{manifest_path} --split dev")
    return 0


if __name__ == "__main__":
    sys.exit(main())
