"""Calibra uma palavra de ativação nova, só com gravações suas (sem treinar modelo).

    .venv\\Scripts\\python tools\\calibrate_wake.py --palavra Atlas
    .venv\\Scripts\\python tools\\calibrate_wake.py --palavra Atlas --com-gravacoes   (+ teste de disparo falso
                                                                          nas gravações sem a palavra)
    .venv\\Scripts\\python tools\\calibrate_wake.py --palavra Atlas --salvar          (salva sem perguntar)

O que ele faz:
  1. grava algumas vezes a palavra sozinha e alguns comandos com ela, com o
     mesmo microfone, ganho e VAD do assistente;
  2. transcreve com o whisper.cpp do perfil de desempenho (o mesmo motor,
     modelo e prompt que o assistente vai usar);
  3. mede quantas vezes a palavra foi reconhecida (modo exato) e mostra como o
     Whisper escreveu nas vezes em que errou;
  4. sugere aliases (grafias que se repetiram), recusando os que são palavras
     comuns nos textos do projeto (causariam disparo falso);
  5. testa disparo falso em frases sem a palavra (textos do projeto e, com
     --com-gravacoes, as gravações reais sem a palavra de bench/dataset*);
  6. dá um veredito e, se você quiser, salva activation.* em
     config/settings.local.yaml (o settings.yaml não é tocado).

Tudo local e offline. Nenhum modelo novo é treinado ou baixado.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections import Counter
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvix.config import (  # noqa: E402
    LOCAL_SETTINGS_PATH,
    ROOT,
    ActivationSettings,
    finalize,
    load_commands,
    load_settings,
)
from jarvix.dataset import INLINE, NO_WAKE, WAKE_ONLY, ScriptItem, read_manifest  # noqa: E402
from jarvix.wakeword import WakeWordDetector, normalize_tokens  # noqa: E402

ISOLATED = [("{w}.", "normal"), ("{w}.", "rápido"), ("{w}.", "devagar"), ("{w}.", "mais baixo"),
            ("Ei, {w}.", "normal"), ("{w}?", "chamando, como pergunta")]
COMMANDS = ["{w}, que horas são?", "{w}, abre o YouTube.", "{w}, aumenta o volume.",
            "{w}, previsão do tempo.", "{w}, pausa.", "{w}, qual a temperatura?"]

RELIABLE = 0.95
ACCEPTABLE = 0.85


def corpus_sentences() -> list[str]:
    """Frases sem a palavra de ativação que existem no projeto (para disparo falso)."""
    out: list[str] = []
    for path in (ROOT / "bench" / "roteiros" / "textos.yaml", ROOT / "bench" / "roteiros" / "ativacao.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for key in ("quase_ativacao", "ditado", "numeros", "homofonos", "tecnicos", "conversa"):
            for raw in data.get(key) or []:
                text = raw["texto"] if isinstance(raw, dict) else str(raw)
                out.append(text.replace("{palavra}", "").replace("{palavra_min}", ""))
        for values in (data.get("semelhantes") or {}).values():
            out += [str(v) for v in values]
    ref = ROOT / "bench" / "referencia_ditado_01.txt"
    if ref.exists():
        out += [s for s in ref.read_text(encoding="utf-8").replace("\n", " ").split(".") if s.strip()]
    for command in load_commands():
        out += [p.split("{")[0] for p in command.phrases]
    return out


def common_words(sentences: list[str]) -> set[str]:
    return {t for s in sentences for t in normalize_tokens(s)}


def build_items(word: str, n_iso: int, n_cmd: int) -> list[ScriptItem]:
    items = []
    for i, (tpl, how) in enumerate((ISOLATED * 3)[:n_iso], 1):
        text = tpl.format(w=word)
        items.append(ScriptItem(id=f"iso{i:02d}", categoria="ativacao_isolada", forma=WAKE_ONLY, texto=text,
                                texto_ref=text, split="dev", instrucao=f"Jeito: {how}.", silencio_fim_s=1.5, max_s=8))
    for i, tpl in enumerate((COMMANDS * 3)[:n_cmd], 1):
        text = tpl.format(w=word)
        items.append(ScriptItem(id=f"cmd{i:02d}", categoria="comandos", forma=INLINE, texto=text, texto_ref=text,
                                split="dev", instrucao="Tudo numa frase só.", silencio_fim_s=1.2, max_s=10))
    return items


def record_items(items: list[ScriptItem], settings, sapi: bool) -> list:  # noqa: ANN001
    from record_dataset import ArraySource, BlockSource, record, sapi_audio, take_report

    from jarvix.audio import resolve_input_device

    from jarvix.vad import load_vad_model

    vad = load_vad_model()
    channel = max(0, settings.audio.input_channel)
    device = None if sapi else resolve_input_device(None, 16000, channel + 1)
    takes = []
    for n, item in enumerate(items, 1):
        print(f"\n[{n}/{len(items)}] {item.instrucao}\n      >>  {item.texto}")
        while True:
            if sapi:
                take = record(ArraySource(sapi_audio(item, 0)), item, settings, vad, 0, live=False)
            else:
                if input("  [Enter] gravar  q sair > ").strip().lower() == "q":
                    return takes
                print("  gravando... fale agora")
                take = record(BlockSource(channel, device), item, settings, vad, 0, live=True)
            line, warns = take_report(take)
            print(f"  {line}" + "".join(f"\n  ATENÇÃO: {w}" for w in warns))
            if sapi or take.stopped_by != "sem_fala":
                break
            print("  Não ouvi fala; vamos de novo.")
        takes.append((item, take.raw))
    return takes


def transcribe_all(takes, settings) -> list[tuple[ScriptItem, list[str]]]:  # noqa: ANN001
    from benchmark_manifest import simulate_capture

    from jarvix import performance
    from jarvix.stt import create_transcriber

    from jarvix.vad import load_vad_model

    vad = load_vad_model()
    tuned, resolved = performance.apply(settings)
    stt = create_transcriber(tuned.stt.command_model, tuned.stt)
    print(f"\nTranscrevendo com {stt.describe()} (prompt: {tuned.stt.hotwords!r})")
    out = []
    for item, raw in takes:
        pieces = simulate_capture(raw, tuned, tuned.audio, vad)
        out.append((item, [stt.transcribe(p.audio) for p in pieces]))
    return out, stt, tuned


def suggest_aliases(word: str, misses: list[list[str]], common: set[str]) -> list[tuple[str, int, str]]:
    from rapidfuzz import fuzz

    target = "".join(normalize_tokens(word))
    counts: Counter[str] = Counter()
    for texts in misses:
        toks = normalize_tokens(" ".join(texts))
        for size in (1, 2):
            for i in range(0, min(2, len(toks) - size + 1)):
                cand = " ".join(toks[i:i + size])
                if fuzz.ratio(cand.replace(" ", ""), target) >= 70:
                    counts[cand] += 1
    out = []
    for cand, n in counts.most_common():
        risky = any(part in common for part in cand.split())
        out.append((cand, n, "palavra comum: NÃO use (dispararia em conversa)" if risky else "possível alias"))
    return out


def false_activations(detector: WakeWordDetector, sentences: list[str]) -> list[str]:
    return [s for s in sentences if detector.detect(s)]


def recorded_no_wake(stt, settings, limit: int) -> list[tuple[str, str]]:  # noqa: ANN001
    """Transcreve as gravações reais SEM a palavra (quase-ativação, conversa...)."""
    from benchmark_manifest import load_raw, simulate_capture

    from jarvix.vad import load_vad_model

    vad = load_vad_model()
    out = []
    from jarvix.config import DATA_DIR

    for manifest in sorted((DATA_DIR / "bench").glob("dataset*/manifest.csv")):
        for row in read_manifest(manifest):
            if row.forma != NO_WAKE or len(out) >= limit:
                continue
            raw = load_raw(manifest.parent / row.arquivo)
            text = " ".join(stt.transcribe(p.audio) for p in simulate_capture(raw, settings, settings.audio, vad))
            out.append((f"{manifest.parent.name}/{row.id}", text.strip()))
    return out


def save_local(activation: ActivationSettings) -> None:
    data = {}
    if LOCAL_SETTINGS_PATH.exists():
        data = yaml.safe_load(LOCAL_SETTINGS_PATH.read_text(encoding="utf-8")) or {}
    data["activation"] = dataclasses.asdict(activation)
    header = ("# Sobreposições só desta máquina (tem prioridade sobre o settings.yaml).\n"
              "# 'activation' gravado por tools/calibrate_wake.py.\n")
    LOCAL_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_SETTINGS_PATH.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                                   encoding="utf-8")
    print(f"Salvo em {LOCAL_SETTINGS_PATH}")


def main() -> int:  # noqa: PLR0915
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--palavra", help="Palavra a calibrar (padrão: activation.word).")
    parser.add_argument("--isoladas", type=int, default=6, help="Gravações da palavra sozinha.")
    parser.add_argument("--comandos", type=int, default=6, help="Gravações de comandos com a palavra.")
    parser.add_argument("--com-gravacoes", action="store_true",
                        help="Também transcreve as gravações reais sem a palavra (disparo falso real).")
    parser.add_argument("--salvar", action="store_true", help="Salva sem perguntar.")
    parser.add_argument("--fonte-sapi", action="store_true", help="Autoteste com a voz SAPI (não é dado real).")
    args = parser.parse_args()

    settings = load_settings()
    word = args.palavra or settings.activation.word
    activation = dataclasses.replace(settings.activation, word=word, aliases=[], fuzzy_matching=False)
    settings = dataclasses.replace(settings, activation=activation,
                                   stt=dataclasses.replace(settings.stt, hotwords=None))
    object.__setattr__(settings, "_finalized_hotwords", False)
    finalize(settings)
    print(f"Calibrando a palavra de ativação '{word}' (modo exato, posição máx. {activation.max_position}).")
    if len("".join(normalize_tokens(word))) < 4:
        print("AVISO: palavra muito curta; o Whisper confunde com mais facilidade.")

    takes = record_items(build_items(word, args.isoladas, args.comandos), settings, args.fonte_sapi)
    if not takes:
        return 1
    results, stt, tuned = transcribe_all(takes, settings)
    detector = WakeWordDetector(activation, settings.wake.allow_inline_command)

    hits, misses = 0, []
    print("\nResultado por gravação:")
    for item, texts in results:
        match = None
        for text in texts:
            match = match or detector.detect(text)
        ok = match is not None
        hits += ok
        if not ok:
            misses.append(texts)
        print(f"  {'ok ' if ok else 'XX '} {item.texto:34s} -> {' | '.join(texts) or '(nada)'}")
    rate = hits / len(results)

    sentences = corpus_sentences()
    common = common_words(sentences)
    aliases = suggest_aliases(word, misses, common)
    if aliases:
        print("\nComo o Whisper escreveu nas falhas:")
        for cand, n, verdict in aliases:
            print(f"  '{cand}' ({n}x): {verdict}")
    chosen = [c for c, n, v in aliases if v == "possível alias" and n >= 2]

    final = dataclasses.replace(activation, aliases=chosen)
    final_detector = WakeWordDetector(final, settings.wake.allow_inline_command)
    fa_text = false_activations(final_detector, sentences)
    print(f"\nDisparo falso em {len(sentences)} frases do projeto sem a palavra: {len(fa_text)}")
    for s in fa_text[:10]:
        print(f"  - {s.strip()}")
    fa_rec = []
    if args.com_gravacoes:
        rec = recorded_no_wake(stt, tuned, limit=200)
        fa_rec = [(i, t) for i, t in rec if final_detector.detect(t)]
        print(f"Disparo falso em {len(rec)} gravações reais sem a palavra: {len(fa_rec)}")
        for i, t in fa_rec[:10]:
            print(f"  - {i}: {t}")

    rate_with = None
    if chosen:
        rate_with = sum(any(final_detector.detect(t) for t in texts) for _, texts in results) / len(results)
    print(f"\nAtivação correta: {hits}/{len(results)} ({rate:.0%})"
          + (f"; com os aliases {chosen}: {rate_with:.0%}" if rate_with is not None else ""))
    best = rate_with if rate_with is not None else rate
    if best >= RELIABLE and not fa_text and not fa_rec:
        verdict = "CONFIÁVEL"
    elif best >= ACCEPTABLE and not fa_rec:
        verdict = "ACEITÁVEL (grave mais amostras ou use os aliases sugeridos)"
    else:
        verdict = ("BAIXA CONFIABILIDADE: prefira uma palavra de 2 ou 3 sílabas, com sons bem distintos, "
                   "que não seja palavra comum nem nome de algo do dia a dia")
    print(f"Veredito para '{word}': {verdict}")
    if args.fonte_sapi:
        print("(autoteste com voz sintética: não use este veredito para decidir)")
        return 0
    if args.salvar or input("Salvar esta palavra em config/settings.local.yaml? [s/N] ").strip().lower() == "s":
        save_local(final)
    return 0


if __name__ == "__main__":
    sys.exit(main())
