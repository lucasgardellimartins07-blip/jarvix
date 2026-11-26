"""Leitura de arquivos de áudio para 16 kHz mono float32 (ferramentas e testes).

WAV (PCM 16/24/32 bits ou float) é lido com o scipy, que o Jarvix já usa.
Outros formatos (mp3, m4a, ogg...) precisam do PyAV, opcional:
    .venv\\Scripts\\python -m pip install av
"""

from __future__ import annotations

from math import gcd
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000


def _to_float(data: np.ndarray) -> np.ndarray:
    if data.dtype == np.uint8:
        return (data.astype(np.float32) - 128) / 128
    if np.issubdtype(data.dtype, np.integer):
        # 2^(bits-1), como o PyAV/faster-whisper: mantém os benchmarks antigos reproduzíveis.
        return data.astype(np.float32) / float(np.iinfo(data.dtype).max + 1)
    return data.astype(np.float32)


def resample(audio: np.ndarray, rate: int, target: int = SAMPLE_RATE) -> np.ndarray:
    if rate == target:
        return audio.astype(np.float32)
    from scipy.signal import resample_poly

    g = gcd(rate, target)
    return resample_poly(audio, target // g, rate // g).astype(np.float32)


def read_audio(path: str | Path, sampling_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Áudio do arquivo como float32 mono em `sampling_rate`."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        from scipy.io import wavfile

        rate, data = wavfile.read(path)
        data = _to_float(data)
        if data.ndim > 1:
            data = data.mean(axis=1)
        return resample(data, rate, sampling_rate)
    try:
        import av
    except ImportError as exc:
        raise RuntimeError(f"{path.name}: só WAV é lido sem extras. Para {path.suffix}, instale o PyAV "
                           "(.venv\\Scripts\\python -m pip install av) ou converta para WAV.") from exc
    chunks = []
    with av.open(str(path)) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=sampling_rate)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)
