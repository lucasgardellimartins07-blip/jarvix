"""Testes do roteiro e do manifesto do conjunto de testes (jarvix/dataset.py)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvix.config import Command, load_commands  # noqa: E402
from jarvix.dataset import (  # noqa: E402
    INLINE,
    TWO_STEP,
    ManifestRow,
    _pick_phrases,
    build_script,
    read_manifest,
    sample,
    stable_split,
    term_hits,
    upsert_manifest,
)


def _cmd(cid: str, phrases: list[str]) -> Command:
    return Command(id=cid, phrases=phrases, actions=[{"type": "say", "text": "x"}])


class ScriptTest(unittest.TestCase):
    def test_split_is_stable_and_roughly_30_percent(self) -> None:
        keys = [f"cmd|frase {i}" for i in range(2000)]
        first = [stable_split(k) for k in keys]
        self.assertEqual(first, [stable_split(k) for k in keys])
        share = first.count("teste") / len(first)
        self.assertGreater(share, 0.25)
        self.assertLess(share, 0.35)

    def test_pick_spreads_phrases(self) -> None:
        phrases = [f"p{i}" for i in range(7)]
        self.assertEqual([p for _, p in _pick_phrases(phrases, 3)], ["p0", "p3", "p6"])
        self.assertEqual(len(_pick_phrases(phrases[:2], 3)), 2)

    def test_inline_and_two_step_share_split_and_slots(self) -> None:
        texts = {"lacunas": {"termo": ["tutorial de python"]}}
        items = build_script([_cmd("pesquisar", ["pesquisar {termo}"])], texts)
        self.assertEqual([i.forma for i in items], [INLINE, TWO_STEP])
        self.assertEqual(items[0].split, items[1].split)
        self.assertEqual(items[0].slots, {"termo": "tutorial de python"})
        self.assertEqual(items[0].texto, "Jarvix, pesquisar tutorial de python")

    def test_adding_a_command_does_not_reshuffle_others(self) -> None:
        a = build_script([_cmd("a", ["abre a"]), _cmd("b", ["abre b"])], {})
        b = build_script([_cmd("a", ["abre a"]), _cmd("novo", ["x"]), _cmd("b", ["abre b"])], {})
        split_a = {i.id: i.split for i in a}
        split_b = {i.id: i.split for i in b}
        self.assertTrue(all(split_b[k] == v for k, v in split_a.items()))

    def test_real_script_has_every_category_in_both_splits(self) -> None:
        items = build_script(load_commands())
        self.assertEqual(len({i.id for i in items}), len(items))
        by = Counter((i.categoria, i.split) for i in items)
        for category in ("comandos", "quase_ativacao", "ditado", "numeros", "homofonos", "tecnicos"):
            with self.subTest(category=category):
                self.assertGreater(by[(category, "dev")], 0)
                self.assertGreater(by[(category, "teste")], 0)

    def test_sample_is_deterministic(self) -> None:
        items = build_script(load_commands())
        self.assertEqual([i.id for i in sample(items, 10, "x")], [i.id for i in sample(items, 10, "x")])
        self.assertEqual(len(sample(items, 10, "x")), 10)


class ManifestTest(unittest.TestCase):
    def test_roundtrip_and_upsert(self) -> None:
        row = ManifestRow(id="cmd_x_00_inline", arquivo="audio/silencioso/x.wav", categoria="comandos",
                          forma=INLINE, split="dev", ambiente="silencioso", texto_ref="Jarvix, abre; x",
                          comando="x", slots={"alvo": "são paulo"}, termos=[], duracao_s=2.5,
                          microfone="Mic", sessao="s1", gravado_em="2026-11-24T10:00:00")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.csv"
            upsert_manifest(path, row)
            upsert_manifest(path, ManifestRow(**{**row.__dict__, "duracao_s": 3.0}))
            rows = read_manifest(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].duracao_s, 3.0)
        self.assertEqual(rows[0].slots, {"alvo": "são paulo"})
        self.assertEqual(rows[0].texto_ref, "Jarvix, abre; x")

    def test_term_hits(self) -> None:
        self.assertEqual(term_hits(["vs code", "python", "github"], "Abri o VSCode e rodei Python no Git Hub"),
                         [True, True, True])
        self.assertEqual(term_hits(["xampp"], "o shampoo não subiu"), [False])


if __name__ == "__main__":
    unittest.main()
