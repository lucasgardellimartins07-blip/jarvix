"""Desenho do ícone do Jarvix.

Fica separado porque três lugares precisam dele: a bandeja, o arquivo .ico dos
atalhos e o instalador. Desenhado à mão em vez de usar fonte, para não depender
de nenhuma fonte instalada na máquina.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUVINDO = (74, 144, 226)
PAUSADO = (140, 140, 148)
CARREGANDO = (216, 158, 60)
ERRO = (200, 70, 70)


def make_image(color: tuple[int, int, int] = OUVINDO, size: int = 64) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    escala = size / 64

    def p(*valores: float) -> tuple[float, ...]:
        return tuple(v * escala for v in valores)

    draw.ellipse(p(2, 2, 62, 62), fill=color)
    # "J" desenhado: haste vertical mais a curva da base.
    draw.line(p(40, 16, 40, 42), fill="white", width=max(1, int(5 * escala)))
    draw.arc(p(22, 28, 42, 48), start=0, end=180, fill="white", width=max(1, int(5 * escala)))
    return image


def save_ico(path: Path, color: tuple[int, int, int] = OUVINDO) -> Path:
    """Grava um .ico multi-resolução para os atalhos do Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tamanhos = (16, 24, 32, 48, 64, 128, 256)
    base = make_image(color, 256)
    base.save(path, format="ICO", sizes=[(s, s) for s in tamanhos])
    return path
