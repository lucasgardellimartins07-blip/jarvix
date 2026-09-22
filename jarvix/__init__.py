"""Jarvix — assistente de voz local para Windows."""

import os

# O Windows não faz symlinks sem o Modo de Desenvolvedor. O huggingface_hub
# funciona igual (só usa mais disco), então o aviso dele é só barulho no log.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

__version__ = "1.0.0"
