"""Audio sources yielding mono PCM16 chunks: WAV files (real-time paced or
fast) and the live microphone (optional `voice` extra)."""

from __future__ import annotations

import array
import asyncio
import os
import wave
from pathlib import Path
from typing import AsyncIterator

CHUNK_MS = 30

VIRTUAL_INPUT_KEYWORDS: tuple[str, ...] = (
    "stereo mix",
    "pc speaker",
    "what u hear",
    "wave out",
    "loopback",
    "monitor of",
    "vb-audio",
    "cable output",
    "virtual",
    "sound mapper",
    "primary sound capture",
)


def is_virtual_audio_device(name: str) -> bool:
    """True when an input device name looks like a loopback/virtual/mapper sink."""
    low = (name or "").strip().lower()
    if not low or low == "input ()":
        return True
    return any(tok in low for tok in VIRTUAL_INPUT_KEYWORDS)


def select_input_device(sd_mod=None) -> tuple[int | None, str | None]:
    """Choose the best physical input microphone index, skipping virtual/loopback devices."""
    if sd_mod is None:
        import sounddevice as sd_mod
    devices = list(sd_mod.query_devices())
    candidates: list[tuple[int, int, str]] = []
    for idx, dev in enumerate(devices):
        if int(dev.get("max_input_channels") or 0) <= 0:
            continue
        name = str(dev.get("name") or "")
        if is_virtual_audio_device(name):
            continue
        try:
            ha_name = str(sd_mod.query_hostapis(dev["hostapi"]).get("name") or "").lower()
        except Exception:
            ha_name = ""
        score = 0
        low = name.lower()
        if any(tok in low for tok in ("microphone", "mic", "headset", "array")):
            score += 4
        if "wasapi" in ha_name or "mme" in ha_name or "directsound" in ha_name:
            score += 3
        elif "wdm-ks" in ha_name:
            score -= 1
        candidates.append((score, idx, name))

    if not candidates:
        return None, None

    default_dev = getattr(getattr(sd_mod, "default", None), "device", None)
    default_idx = None
    if isinstance(default_dev, (list, tuple)) and len(default_dev) >= 1:
        default_idx = default_dev[0]
    elif isinstance(default_dev, int):
        default_idx = default_dev

    if isinstance(default_idx, int) and 0 <= default_idx < len(devices):
        dname = str(devices[default_idx].get("name") or "")
        if int(devices[default_idx].get("max_input_channels") or 0) > 0 and not is_virtual_audio_device(dname):
            return default_idx, dname

    candidates.sort(key=lambda item: (-item[0], item[1]))
    _, best_idx, best_name = candidates[0]
    return best_idx, best_name


def read_wav(path: str | Path) -> tuple[bytes, int]:
    """Return (mono PCM16LE bytes, sample_rate). Reject incomplete frames before transcription."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        rate = w.getframerate()
        ch = w.getnchannels()
        frames = w.getnframes()
        data = w.readframes(frames)
        if len(data) != frames * ch * 2:
            raise ValueError("truncated PCM WAV: audio ends before the declared frame count")
        # getnframes() rounds down. A further read stays inside the WAV data chunk.
        if w.readframes(1):
            raise ValueError("truncated PCM WAV: incomplete final frame")
    if ch == 1:
        return data, rate
    samples = array.array("h")
    samples.frombytes(data)
    mono = array.array("h", (sum(samples[i : i + ch]) // ch for i in range(0, len(samples), ch)))
    return mono.tobytes(), rate


def write_wav(path: str | Path, pcm: bytes, rate: int) -> None:
    if rate <= 0:
        raise ValueError("WAV sample rate must be positive")
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain whole samples")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Linear resampling of mono PCM16, good enough for speech."""
    if src == dst:
        return pcm
    s = array.array("h")
    s.frombytes(pcm)
    n = int(len(s) * dst / src)
    if src > dst > 0 and src % dst == 0:
        # Every output lands on an input sample. Keep the same floor length.
        step = src // dst
        return s[: n * step : step].tobytes()
    out = array.array("h", [0]) * n
    if 2 * src == 3 * dst:
        # 24 kHz to 16 kHz: each triple yields its first sample and the midpoint
        # of the other two. A trailing pair contributes only its first sample.
        out[::2] = s[:-1:3]
        for i, a, b in zip(range(1, n, 2), s[1::3], s[2::3]):
            out[i] = int((a + b) / 2)  # truncate toward zero, including negative halves
        return out.tobytes()
    for i in range(n):
        pos = i * src / dst
        j = int(pos)
        frac = pos - j
        a = s[j] if j < len(s) else 0
        b = s[j + 1] if j + 1 < len(s) else a
        out[i] = int(a + (b - a) * frac)
    return out.tobytes()


async def wav_chunks(
    path: str | Path, realtime: bool = True, chunk_ms: int = CHUNK_MS
) -> AsyncIterator[tuple[bytes, int]]:
    # PowerShell can pass ~ through to --voice-file. Keep explicit ./~/ paths literal.
    source = Path(path).expanduser() if str(path).startswith(("~/", "~" + os.sep)) else path
    try:
        pcm, rate = read_wav(source)
    except OSError as exc:
        # Keep the user's spelling in errors so a profile name cannot break redirected output.
        if exc.filename == str(source):
            exc.filename = str(path)
        raise
    step = rate * chunk_ms // 1000 * 2
    for i in range(0, len(pcm), step):
        if realtime:
            await asyncio.sleep(chunk_ms / 1000)
        yield pcm[i : i + step], rate


async def mic_chunks(rate: int = 16000, chunk_ms: int = CHUNK_MS) -> AsyncIterator[tuple[bytes, int]]:
    """Live microphone via sounddevice (pip install 'freefall[voice]')."""
    try:
        import sounddevice as sd
    except ImportError as exc:  # pragma: no cover - optional
        raise RuntimeError("live mic needs the voice extra: pip install 'freefall[voice]'") from exc
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[bytes] = asyncio.Queue()

    def cb(indata, frames, t, status):  # pragma: no cover - needs hardware
        loop.call_soon_threadsafe(q.put_nowait, bytes(indata))

    blocksize = rate * chunk_ms // 1000
    dev_idx, _ = select_input_device(sd)
    with sd.RawInputStream(
        samplerate=rate,
        channels=1,
        dtype="int16",
        blocksize=blocksize,
        device=dev_idx,
        callback=cb,
    ):
        while True:
            yield await q.get(), rate
