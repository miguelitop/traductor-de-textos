"""
Transcripción de audio a texto con Whisper (local, sin internet salvo la
primera descarga del modelo).

Backend:
  - mlx-whisper en Macs con Apple Silicon (usa la GPU, el más rápido ahí).
  - faster-whisper en el resto (Linux / Windows / WSL / Mac Intel).

La transcripción queda en el idioma hablado. Si además hay que traducir, el
CLI pasa los párrafos resultantes por translategemma igual que con cualquier
otro documento: Whisper solo sabe traducir al inglés, así que no se usa su
modo "translate".
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .utils import contar_palabras_efectivas

FORMATOS_AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus",
                  ".flac", ".webm", ".mp4", ".mov", ".mkv"}

# Pausa de silencio (segundos) a partir de la cual se empieza párrafo nuevo.
PAUSA_PARRAFO = 2.0
# Tope de palabras por párrafo aunque no haya pausa: mantiene los bloques en
# un tamaño cómodo para translategemma y para leer.
MAX_PALABRAS_PARRAFO = 120


@dataclass
class Segmento:
    inicio: float
    fin: float
    texto: str


@dataclass
class Transcripcion:
    segmentos: list[Segmento]
    idioma: str  # código detectado o forzado (ej: "es")


def _usar_mlx() -> bool:
    import platform
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def _repo_mlx(modelo: str) -> str:
    """'large-v3-turbo' → 'mlx-community/whisper-large-v3-turbo'.
    Si ya viene un repo de Hugging Face (con '/'), se respeta tal cual."""
    return modelo if "/" in modelo else f"mlx-community/whisper-{modelo}"


def _transcribir_mlx(ruta: Path, idioma: str | None, modelo: str) -> Transcripcion:
    try:
        import mlx_whisper
    except ImportError:
        raise RuntimeError("Falta instalar: pip install mlx-whisper")
    opciones = {"language": idioma} if idioma else {}
    resultado = mlx_whisper.transcribe(
        str(ruta),
        path_or_hf_repo=_repo_mlx(modelo),
        verbose=False,  # barra de progreso, sin volcar cada segmento
        condition_on_previous_text=False,  # evita bucles de texto repetido
        hallucination_silence_threshold=2.0,
        word_timestamps=True,  # requerido por hallucination_silence_threshold
        **opciones,
    )
    segmentos = [Segmento(float(s["start"]), float(s["end"]), s["text"])
                 for s in resultado.get("segments", [])]
    return Transcripcion(segmentos, resultado.get("language") or idioma or "")


def _transcribir_faster(ruta: Path, idioma: str | None, modelo: str) -> Transcripcion:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("Falta instalar: pip install faster-whisper")
    from tqdm import tqdm

    m = WhisperModel(modelo, device="auto", compute_type="int8")
    gen, info = m.transcribe(str(ruta), language=idioma, vad_filter=True,
                             condition_on_previous_text=False)
    segmentos = []
    with tqdm(total=round(info.duration), unit="s", desc="Transcribiendo") as barra:
        for s in gen:
            segmentos.append(Segmento(s.start, s.end, s.text))
            barra.update(round(s.end) - barra.n)
    return Transcripcion(segmentos, info.language or idioma or "")


def transcribir(ruta: Path, idioma: str | None, modelo: str) -> Transcripcion:
    """Transcribe el audio. `idioma=None` → Whisper lo detecta solo."""
    if _usar_mlx():
        return _transcribir_mlx(ruta, idioma, modelo)
    return _transcribir_faster(ruta, idioma, modelo)


def agrupar_en_parrafos(segmentos: list[Segmento],
                        pausa: float = PAUSA_PARRAFO,
                        max_palabras: int = MAX_PALABRAS_PARRAFO) -> list[str]:
    """Une los segmentos de Whisper (frases sueltas de pocos segundos) en
    párrafos: corta en silencios largos, o al pasar max_palabras en un fin
    de oración."""
    parrafos: list[str] = []
    actual: list[str] = []
    palabras = 0
    fin_anterior: float | None = None

    for seg in segmentos:
        texto = seg.texto.strip()
        if not texto:
            continue
        silencio = fin_anterior is not None and seg.inicio - fin_anterior >= pausa
        cierra_oracion = bool(actual) and actual[-1].rstrip()[-1:] in ".?!…。？！"
        if actual and (silencio or (palabras >= max_palabras and cierra_oracion)):
            parrafos.append(" ".join(actual))
            actual, palabras = [], 0
        actual.append(texto)
        palabras += contar_palabras_efectivas(texto)
        fin_anterior = seg.fin

    if actual:
        parrafos.append(" ".join(actual))
    return parrafos
