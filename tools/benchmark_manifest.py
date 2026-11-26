"""Modo --manifest do tools/benchmark.py: avalia o conjunto gravado.

Cada gravação bruta passa pelo MESMO caminho do assistente:

    ganho (AutoGain) -> VAD (SpeechSegmenter) -> Whisper -> "Jarvix"? -> comando

e é avaliada conforme a forma:

  inline / duas_etapas  ativou? comando e lacuna certos? latência do fim da
                        fala até a decisão (espera do VAD + transcrições)
  sem_ativacao          disparo falso (qualquer ativação conta)
  ambiente              ativações e comandos por hora de ruído (1ª metade da
                        gravação = dev, 2ª = teste)
  frase                 WER/CER por categoria; termos técnicos encontrados

Nada é executado e nada acessa a rede. Limitações da simulação: o "abrir só o
nome de um site" do assistente (_bare_site) é ignorado, porque consulta a
internet; e o microfone mudo durante o "Pois não?" não é simulado (nas duas
etapas, a pausa gravada substitui o bipe).
"""

from __future__ import annotations

import csv
import dataclasses
import json
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from benchmark import Piece, peak_memory_mb
from jarvix.asr_eval import cer, describe_errors, wer
from jarvix.config import ROOT, apply_activation, apply_profile, load_commands
from jarvix.dataset import (
    AMBIENT,
    INLINE,
    NO_WAKE,
    SENTENCE,
    TWO_STEP,
    WAKE_ONLY,
    ManifestRow,
    read_manifest,
    term_hits,
)

SAMPLE_RATE = 16000
# Nota mínima (0-100) para considerar a lacuna certa ("tutorial de python"
# contra "tutorial de Python." etc.).
SLOT_MIN_SCORE = 85


def load_raw(path: Path) -> np.ndarray:
    from scipy.io import wavfile

    rate, data = wavfile.read(path)
    if data.ndim > 1:
        data = data[:, 0]
    if np.issubdtype(data.dtype, np.integer):
        data = data.astype(np.float32) / np.iinfo(data.dtype).max
    if rate != SAMPLE_RATE:
        raise SystemExit(f"{path}: {rate} Hz (esperado {SAMPLE_RATE}).")
    return data.astype(np.float32)


def simulate_capture(raw: np.ndarray, settings, audio_settings, vad_model) -> list[Piece]:  # noqa: ANN001
    """Ganho + VAD bloco a bloco, como o Microphone e o laço do assistente."""
    from jarvix.audio import AutoGain
    from jarvix.vad import SpeechSegmenter

    block = audio_settings.block_size
    block_s = block / SAMPLE_RATE
    tail = np.zeros(int((audio_settings.silence_ms + 600) / 1000 * SAMPLE_RATE), np.float32)
    stream = np.concatenate([raw, tail])
    stream = stream[: len(stream) // block * block]
    agc = AutoGain(settings.audio.gain, max_gain=audio_settings.max_gain)
    segmenter = SpeechSegmenter(audio_settings, model=vad_model)
    segmenter.reset()
    pieces: list[Piece] = []

    def emit(audio: np.ndarray | None) -> None:
        if audio is None:
            return
        cut = segmenter.last_cut
        wait = (cut.trailing_silence_blocks + cut.carried_blocks) * block_s if cut else 0.0
        pieces.append(Piece(f"t{len(pieces) + 1}", audio, bool(cut and cut.forced),
                            bool(cut and cut.in_speech), wait))

    for start in range(0, len(stream), block):
        emit(segmenter.push(agc.process(stream[start:start + block])))
    emit(segmenter.flush())
    return pieces


@dataclasses.dataclass
class Decision:
    wake_text: str
    command_text: str
    form: str  # inline | duas_etapas
    command: str  # "" = não entendeu
    slots: dict[str, str]
    latency_s: float  # fim da fala -> decisão
    stt_s: float  # só as transcrições do trecho decisivo


class Pipeline:
    """A máquina de estados do assistente (OCIOSO -> ESPERANDO -> decide)."""

    def __init__(self, settings, wake_stt, command_stt, retranscribe: bool) -> None:  # noqa: ANN001
        from jarvix.intents import IntentMatcher
        from jarvix.wakeword import WakeWordDetector

        self.wake_stt = wake_stt
        self.command_stt = command_stt
        self.retranscribe = retranscribe
        self.detector = WakeWordDetector.from_settings(settings)
        self.matcher = IntentMatcher(load_commands(), settings.behavior.intent_threshold)
        self.inline_allowed = settings.wake.allow_inline_command

    def run(self, pieces: list[Piece]) -> tuple[list[str], int, list[Decision]]:
        """Devolve (textos ouvidos ociosos, ativações, decisões)."""
        heard: list[str] = []
        activations = 0
        decisions: list[Decision] = []
        waiting_wake = ""
        for piece in pieces:
            if not waiting_wake:
                t0 = time.perf_counter()
                text = self.wake_stt.transcribe(piece.audio)
                wake_s = time.perf_counter() - t0
                heard.append(text)
                match = self.detector.detect(text) if text else None
                if match is None:
                    continue
                activations += 1
                if match.remainder and self.inline_allowed:
                    refine_s = 0.0
                    command_text = match.remainder
                    if self.retranscribe:
                        t1 = time.perf_counter()
                        refined = self.command_stt.transcribe(piece.audio)
                        refine_s = time.perf_counter() - t1
                        better = self.detector.detect(refined)
                        command_text = better.remainder if better and better.remainder else match.remainder
                    decisions.append(self._decide(text, command_text, INLINE, piece, wake_s + refine_s))
                    continue
                waiting_wake = text or "(jarvix)"
            else:
                t0 = time.perf_counter()
                text = self.command_stt.transcribe(piece.audio)
                stt_s = time.perf_counter() - t0
                decisions.append(self._decide(waiting_wake, text, TWO_STEP, piece, stt_s))
                waiting_wake = ""
        return heard, activations, decisions

    def _decide(self, wake_text: str, command_text: str, form: str, piece: Piece, stt_s: float) -> Decision:
        t0 = time.perf_counter()
        intent = self.matcher.match(command_text) if command_text else None
        match_s = time.perf_counter() - t0
        return Decision(wake_text, command_text, form, intent.command.id if intent else "",
                        dict(intent.slots) if intent else {}, piece.wait_after_speech_s + stt_s + match_s, stt_s)


def slots_ok(expected: dict[str, str], got: dict[str, str]) -> bool:
    from rapidfuzz import fuzz

    from jarvix.text import normalize

    return all(fuzz.ratio(normalize(v), normalize(got.get(k, ""))) >= SLOT_MIN_SCORE for k, v in expected.items())


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b * 100:.0f}%)" if b else "0/0"


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def run_manifest(args, settings, stt, audio, model_name) -> int:  # noqa: ANN001, PLR0912, PLR0915
    from jarvix import stt as stt_module

    manifest = Path(args.manifest)
    rows = read_manifest(manifest)
    if not rows:
        raise SystemExit(f"Manifesto vazio ou inexistente: {manifest}")
    if args.split != "todos":
        rows = [r for r in rows if r.split in (args.split, "metades")]
    if args.categorias:
        wanted = {c.strip() for c in args.categorias.split(",")}
        rows = [r for r in rows if r.categoria in wanted]
    if args.ambientes:
        wanted = {a.strip() for a in args.ambientes.split(",")}
        rows = [r for r in rows if r.ambiente in wanted]
    if not rows:
        raise SystemExit("Nenhum item depois dos filtros.")

    # Palavra de ativação das gravações. As 178 de bench/dataset foram feitas
    # com "Jarvix": aplica bench/roteiros/ativacao_jarvix.yaml (o detector
    # antigo) sem mudar referência nenhuma. --activation-config força outro.
    words = {r.palavra_ativacao for r in rows}
    if len(words) > 1:
        raise SystemExit(f"Manifesto mistura palavras de ativação ({', '.join(sorted(words))}); filtre por pasta.")
    word = words.pop()
    activation_file = Path(args.activation_config) if args.activation_config else None
    if activation_file is None and word.lower() != settings.activation.word.lower():
        activation_file = ROOT / "bench" / "roteiros" / f"ativacao_{word.lower()}.yaml"
        if not activation_file.exists():
            raise SystemExit(f"As gravações usam '{word}', mas activation.word é '{settings.activation.word}'. "
                             f"Crie {activation_file} ou passe --activation-config.")
    if activation_file is not None:
        settings = apply_activation(settings, activation_file)
        if not (args.no_hotwords or args.hotwords is not None):
            stt = dataclasses.replace(stt, hotwords=settings.stt.hotwords)
        print(f"  ativação das gravações: '{settings.activation.word}' (de {activation_file.name})")

    wake_name = args.wake_model or (args.model or stt.wake_model)
    started = time.perf_counter()
    wake_stt = stt_module.create_transcriber(wake_name, stt)
    command_stt = wake_stt if model_name == wake_name else stt_module.create_transcriber(model_name, stt)
    load_s = time.perf_counter() - started
    # O assistente só retranscreve se o modelo de comando for outro (ver
    # Assistant._on_idle_utterance); --legado-retranscrever reproduz o antigo.
    from jarvix.assistant import needs_retranscription

    retranscribe = args.legado_retranscrever or needs_retranscription(wake_stt, command_stt)
    base_settings = settings
    settings = dataclasses.replace(settings, audio=audio, stt=stt)
    pipeline = Pipeline(settings, wake_stt, command_stt, retranscribe)

    # Ditado longo = uso do tools/transcribe.py --ditado: perfil "ditado"
    # (corte na pausa, beam 5, retentativa de trecho vazio), mesmo motor e
    # quantização. --ditado-config comando avalia com a config de comandos.
    dictation_stt, dictation_audio, dictation_model = command_stt, audio, model_name
    if any(r.categoria == "ditado" for r in rows) and args.ditado_config != "comando":
        prof = apply_profile(dataclasses.replace(base_settings, stt=stt), "ditado")
        dictation_model = args.ditado_model or model_name
        dictation_stt = stt_module.create_transcriber(dictation_model, dataclasses.replace(
            prof.stt, quant=args.ditado_quant if args.ditado_quant is not None else stt.quant))
        dictation_audio = prof.audio
        print(f"  ditado: perfil 'ditado' ({dictation_stt.describe()}, beam {prof.stt.beam_size}, "
              f"corte na pausa {prof.audio.cut_search_ms} ms, retentativa {prof.stt.empty_retry_lead_ms} ms)")

    from jarvix.vad import load_vad_model

    vad_model = load_vad_model()

    label = args.label or "manifesto"
    print(f"[{label}] {len(rows)} itens ({args.split}) | ativação {wake_name} | comando {model_name} | "
          f"beam {stt.beam_size} | ganho {settings.audio.gain} | VAD {audio.vad_threshold} | "
          f"silêncio {audio.silence_ms} ms | retranscreve inline: {'sim' if retranscribe else 'não'}")

    items: list[dict] = []
    sentence_acc: dict[str, dict] = {}
    ambient_s = 0.0
    for n, row in enumerate(rows, 1):
        raw = load_raw(manifest.parent / row.arquivo)
        if row.forma == AMBIENT and args.split != "todos":
            half = len(raw) // 2
            raw = raw[:half] if args.split == "dev" else raw[half:]
        pieces = simulate_capture(raw, settings, dictation_audio if row.categoria == "ditado" else audio, vad_model)
        result: dict = {"id": row.id, "categoria": row.categoria, "forma": row.forma, "ambiente": row.ambiente,
                        "split": row.split, "duracao_s": round(len(raw) / SAMPLE_RATE, 2), "trechos": len(pieces)}

        if row.forma in (INLINE, TWO_STEP):
            heard, activations, decisions = pipeline.run(pieces)
            first = decisions[0] if decisions else None
            ok_cmd = bool(first and first.command == row.comando)
            ok = ok_cmd and slots_ok(row.slots, first.slots if first else {})
            expected_pieces = 1 if row.forma == INLINE else 2
            if not activations:
                status = "nao_ativou"
            elif first is None:
                status = "sem_comando"  # acordou mas a fala do comando não veio
            elif not first.command:
                status = "nao_entendeu"
            elif not ok_cmd:
                status = "comando_errado"
            elif not ok:
                status = "lacuna_errada"
            else:
                status = "ok"
            result.update({
                "esperado": row.comando, "slots_esperados": row.slots, "status": status,
                "previsto": first.command if first else "", "slots": first.slots if first else {},
                "forma_detectada": first.form if first else "", "ouvido": heard,
                "texto_comando": first.command_text if first else "",
                "latencia_s": round(first.latency_s, 3) if first else None,
                "stt_s": round(first.stt_s, 3) if first else None,
                "fragmentado": len(pieces) > expected_pieces,
            })
        elif row.forma == WAKE_ONLY:
            heard, activations, decisions = pipeline.run(pieces)
            fired = [d.command for d in decisions if d.command]
            result.update({"status": "ativou" if activations and not fired else
                           ("executou_comando" if fired else "nao_ativou"),
                           "ativacoes": activations, "comandos_disparados": fired, "ouvido": heard})
        elif row.forma in (NO_WAKE, AMBIENT):
            heard, activations, decisions = pipeline.run(pieces)
            result.update({"ativacoes": activations, "comandos_disparados": [d.command for d in decisions if d.command],
                           "ouvido": heard})
            if row.forma == AMBIENT:
                ambient_s += len(raw) / SAMPLE_RATE
        elif row.forma == SENTENCE:
            t0 = time.perf_counter()
            engine = dictation_stt if row.categoria == "ditado" else command_stt
            text = " ".join(t for t in (engine.transcribe(p.audio) for p in pieces) if t).strip()
            infer_s = time.perf_counter() - t0
            w, c = wer(row.texto_ref, text), cer(row.texto_ref, text)
            hits = term_hits(row.termos, text)
            acc = sentence_acc.setdefault(row.categoria, {"erros": 0, "palavras": 0, "erros_c": 0, "chars": 0,
                                                          "termos_ok": 0, "termos": 0, "audio_s": 0.0,
                                                          "infer_s": 0.0})
            acc["erros"] += w.errors
            acc["palavras"] += w.ref_count
            acc["erros_c"] += c.errors
            acc["chars"] += c.ref_count
            acc["termos_ok"] += sum(hits)
            acc["termos"] += len(hits)
            acc["audio_s"] += len(raw) / SAMPLE_RATE
            acc["infer_s"] += infer_s
            result.update({"texto": text, "wer": round(w.rate, 4), "erros": describe_errors(w),
                           "termos_faltando": [t for t, h in zip(row.termos, hits) if not h],
                           "cortes_na_fala": sum(p.cut_in_speech for p in pieces)})
        items.append(result)
        print(f"\r  {n}/{len(rows)} avaliados", end="", flush=True)
    print()

    summary = summarize(items, sentence_acc, ambient_s)
    summary.update({
        "label": label, "quando": datetime.now().isoformat(timespec="seconds"), "manifesto": str(manifest),
        "split": args.split, "carga_modelos_s": round(load_s, 2), "memoria_pico_mb": round(peak_memory_mb() or 0),
        "config": {"modelo_ativacao": wake_name, "modelo_comando": model_name, "beam_size": stt.beam_size,
                   "quant": stt.quant or "f16", "cpu_threads": stt.cpu_threads, "hotwords": stt.hotwords,
                   "dispositivo": wake_stt.device, "retranscreve_inline": retranscribe,
                   "profile": args.profile, "ganho": str(settings.audio.gain), "audio": dataclasses.asdict(audio),
                   "ativacao": dataclasses.asdict(settings.activation),
                   "intent_threshold": settings.behavior.intent_threshold},
    })
    print_summary(summary, items)
    save(args, summary, items)
    return 0


def summarize(items: list[dict], sentence_acc: dict[str, dict], ambient_s: float) -> dict:
    cmds = [i for i in items if i["forma"] in (INLINE, TWO_STEP)]
    out: dict = {"itens": len(items)}
    if cmds:
        lat = [i["latencia_s"] for i in cmds if i["latencia_s"] is not None]
        out["comandos"] = {
            "n": len(cmds),
            "ativou": sum(i["status"] != "nao_ativou" for i in cmds),
            "certos": sum(i["status"] == "ok" for i in cmds),
            "por_forma": {f: {"n": sum(i["forma"] == f for i in cmds),
                              "certos": sum(i["forma"] == f and i["status"] == "ok" for i in cmds)}
                          for f in (INLINE, TWO_STEP)},
            "status": {s: sum(i["status"] == s for i in cmds) for s in sorted({i["status"] for i in cmds})},
            # Comando errado executado é pior que "não entendi": conta à parte.
            "comandos_errados_executados": sum(i["status"] in ("comando_errado", "lacuna_errada") for i in cmds),
            "fragmentados": sum(i["fragmentado"] for i in cmds),
            "latencia_p50_s": quantile(lat, 0.5), "latencia_p95_s": quantile(lat, 0.95),
            "latencia_p99_s": quantile(lat, 0.99),
            "latencia_max_s": max(lat) if lat else None,
            "abaixo_de_2s": sum(x < 2.0 for x in lat),
        }
    near = [i for i in items if i["forma"] == NO_WAKE]
    for category in sorted({i["categoria"] for i in near}):
        group = [i for i in near if i["categoria"] == category]
        out[category] = {"n": len(group), "ativacoes_falsas": sum(i["ativacoes"] > 0 for i in group),
                         "comandos_disparados": sum(len(i["comandos_disparados"]) for i in group)}
    if near:
        out["sem_ativacao_total"] = {"n": len(near), "ativacoes_falsas": sum(i["ativacoes"] > 0 for i in near),
                                     "comandos_disparados": sum(len(i["comandos_disparados"]) for i in near)}
    iso = [i for i in items if i["forma"] == WAKE_ONLY]
    if iso:
        out["ativacao_isolada"] = {"n": len(iso), "ativou": sum(i["status"] == "ativou" for i in iso),
                                   "executou_comando": sum(i["status"] == "executou_comando" for i in iso)}
    amb = [i for i in items if i["forma"] == AMBIENT]
    if amb:
        acts = sum(i["ativacoes"] for i in amb)
        fired = sum(len(i["comandos_disparados"]) for i in amb)
        hours = ambient_s / 3600
        out["ruido"] = {"horas": round(hours, 3), "ativacoes": acts, "comandos_disparados": fired,
                        "ativacoes_por_hora": round(acts / hours, 2) if hours else None,
                        "por_ambiente": {i["ambiente"]: {"ativacoes": i["ativacoes"],
                                                         "comandos": i["comandos_disparados"]} for i in amb}}
    for category, acc in sentence_acc.items():
        out[category] = {
            "palavras": acc["palavras"], "erros": acc["erros"],
            "wer": round(acc["erros"] / acc["palavras"], 4) if acc["palavras"] else None,
            "cer": round(acc["erros_c"] / acc["chars"], 4) if acc["chars"] else None,
            "termos_ok": acc["termos_ok"], "termos": acc["termos"],
            "rtf": round(acc["infer_s"] / acc["audio_s"], 3) if acc["audio_s"] else None,
        }
    return out


def print_summary(summary: dict, items: list[dict]) -> None:
    if c := summary.get("comandos"):
        forms = ", ".join(f"{f} {pct(v['certos'], v['n'])}" for f, v in c["por_forma"].items() if v["n"])
        print(f"  comandos: ativou {pct(c['ativou'], c['n'])} | certos {pct(c['certos'], c['n'])} ({forms})")
        print(f"            status {c['status']} | comando ERRADO executado: {c['comandos_errados_executados']} "
              f"| fragmentados pelo VAD: {c['fragmentados']}")
        if c["latencia_p50_s"] is not None:
            print(f"            latência fim da fala -> decisão: p50 {c['latencia_p50_s']:.2f}s, "
                  f"p95 {c['latencia_p95_s']:.2f}s, máx {c['latencia_max_s']:.2f}s | "
                  f"abaixo de 2 s: {c['abaixo_de_2s']}/{c['n']}")
        for i in items:
            if i["forma"] in (INLINE, TWO_STEP) and i.get("status") != "ok":
                print(f"    {i['id']}: {i['status']} | esperado {i['esperado']} {i['slots_esperados'] or ''} | "
                      f"previsto {i['previsto'] or '-'} {i['slots'] or ''} | ouvido {i['ouvido']}")
    if iso := summary.get("ativacao_isolada"):
        print(f"  palavra isolada: ativou {pct(iso['ativou'], iso['n'])} | executou comando sem pedir "
              f"{iso['executou_comando']}")
        for i in items:
            if i["forma"] == WAKE_ONLY and i["status"] != "ativou":
                print(f"    {i['id']}: {i['status']} | ouvido {i['ouvido']}")
    for category in sorted({i["categoria"] for i in items if i["forma"] == NO_WAKE}):
        q = summary[category]
        print(f"  {category}: falsas ativações {pct(q['ativacoes_falsas'], q['n'])} | "
              f"comandos disparados {q['comandos_disparados']}")
        for i in items:
            if i["forma"] == NO_WAKE and i["categoria"] == category and i["ativacoes"]:
                print(f"    {i['id']}: ativou com {i['ouvido']}")
    if r := summary.get("ruido"):
        print(f"  ruído: {r['horas'] * 60:.1f} min | ativações {r['ativacoes']} "
              f"({r['ativacoes_por_hora']}/h) | comandos disparados {r['comandos_disparados']}")
    for category in ("ditado", "numeros", "homofonos", "tecnicos"):
        if s := summary.get(category):
            extra = f" | termos {s['termos_ok']}/{s['termos']}" if s["termos"] else ""
            print(f"  {category}: WER {s['wer'] * 100:.2f}% ({s['erros']}/{s['palavras']}) | "
                  f"CER {s['cer'] * 100:.2f}% | RTF {s['rtf']}{extra}")
    print(f"  carga dos modelos {summary['carga_modelos_s']}s | memória pico {summary['memoria_pico_mb']} MB")


def save(args, summary: dict, items: list[dict]) -> None:  # noqa: ANN001
    out_root = Path(args.out)
    folder = out_root / f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{summary['label']}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "resultado.json").write_text(json.dumps({**summary, "itens_detalhe": items}, ensure_ascii=False,
                                                      indent=2), encoding="utf-8")
    with open(folder / "itens.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["id", "categoria", "forma", "ambiente", "split", "status/ativacoes", "previsto",
                         "latencia_s", "trechos", "texto"])
        for i in items:
            writer.writerow([i["id"], i["categoria"], i["forma"], i["ambiente"], i["split"],
                             i.get("status", i.get("ativacoes", "")), i.get("previsto", ""),
                             i.get("latencia_s", ""), i["trechos"],
                             i.get("texto") or i.get("texto_comando") or " | ".join(i.get("ouvido", []))])
    resumo = out_root / "resumo_manifesto.csv"
    new = not resumo.exists()
    c = summary.get("comandos", {})
    q = summary.get("sem_ativacao_total", {})
    r = summary.get("ruido", {})
    cfg = summary["config"]
    with open(resumo, "a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        if new:
            writer.writerow(["quando", "label", "split", "modelo_ativacao", "modelo_comando", "beam", "silencio_ms",
                             "vad", "retranscreve", "cmd_n", "cmd_certos", "cmd_errados_exec", "fragmentados",
                             "lat_p50", "lat_p95", "fa_quase", "fa_ruido_h", "wer_ditado", "wer_numeros",
                             "wer_homofonos", "wer_tecnicos", "pasta"])
        writer.writerow([summary["quando"], summary["label"], summary["split"], cfg["modelo_ativacao"],
                         cfg["modelo_comando"], cfg["beam_size"], cfg["audio"]["silence_ms"],
                         cfg["audio"]["vad_threshold"], cfg["retranscreve_inline"], c.get("n", ""),
                         c.get("certos", ""), c.get("comandos_errados_executados", ""), c.get("fragmentados", ""),
                         c.get("latencia_p50_s", ""), c.get("latencia_p95_s", ""), q.get("ativacoes_falsas", ""),
                         r.get("ativacoes_por_hora", ""),
                         *[summary.get(k, {}).get("wer", "") for k in ("ditado", "numeros", "homofonos", "tecnicos")],
                         folder.name])
    print(f"  salvo em {folder}")


__all__ = ["ManifestRow", "Pipeline", "run_manifest", "simulate_capture"]
