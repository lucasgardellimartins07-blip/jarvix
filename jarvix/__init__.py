"""Jarvix — assistente de voz local para Windows."""

import os

# O Windows não faz symlinks sem o Modo de Desenvolvedor. O huggingface_hub
# funciona igual (só usa mais disco), então o aviso dele é só barulho no log.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# O Jarvix roda 100% offline. O whisper.cpp e o Piper só leem arquivos locais;
# com isto o SpeechBrain (ECAPA, via huggingface_hub) também só lê models/.
# Só a preparação do ambiente (tools/warmup.py, chamado pelo install.ps1)
# liga JARVIX_ALLOW_DOWNLOAD=1 antes de importar o pacote, para baixar os pesos.
if os.environ.get("JARVIX_ALLOW_DOWNLOAD") != "1":
    os.environ["HF_HUB_OFFLINE"] = "1"

__version__ = "0.1.0-alpha"
