"""Preferências do usuário: config/settings.local.yaml nos dados do usuário.

O settings.yaml que vem com o programa nunca é alterado (uma atualização o
substitui). Tudo que o usuário escolhe (palavra de ativação, perfil de
desempenho...) vai para o settings.local.yaml, que tem prioridade sobre ele e
fica em %LOCALAPPDATA%\\Jarvix\\config numa instalação, preservado em atualizações
e na desinstalação.
"""

from __future__ import annotations

from typing import Any

import yaml

from .config import LOCAL_SETTINGS_PATH

_HEADER = ("# Suas preferências do Jarvix (têm prioridade sobre o settings.yaml do programa).\n"
           "# Editado pelo assistente de configuração; pode editar à mão também.\n")


def read_local() -> dict[str, Any]:
    if not LOCAL_SETTINGS_PATH.exists():
        return {}
    return yaml.safe_load(LOCAL_SETTINGS_PATH.read_text(encoding="utf-8")) or {}


def update_local(patch: dict[str, Any]) -> None:
    """Mescla patch ({"activation": {"word": "Atlas"}}) no settings.local.yaml."""
    data = read_local()
    for section, values in patch.items():
        if isinstance(values, dict):
            data.setdefault(section, {})
            if not isinstance(data[section], dict):
                data[section] = {}
            data[section].update(values)
        else:
            data[section] = values
    LOCAL_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_SETTINGS_PATH.write_text(_HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                                   encoding="utf-8")


def ensure_local_file() -> None:
    """Cria o settings.local.yaml (só com o cabeçalho) para o usuário editar."""
    if not LOCAL_SETTINGS_PATH.exists():
        LOCAL_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOCAL_SETTINGS_PATH.write_text(_HEADER + "\n# Exemplo:\n# activation:\n#   word: Atlas\n", encoding="utf-8")
