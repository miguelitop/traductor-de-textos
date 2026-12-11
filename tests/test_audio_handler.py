"""Tests para audio_handler.py (sin correr Whisper)."""

from traductor.audio_handler import Segmento, agrupar_en_parrafos, _repo_mlx


def test_repo_mlx_nombre_corto():
    assert _repo_mlx("large-v3-turbo") == "mlx-community/whisper-large-v3-turbo"


def test_repo_mlx_respeta_repo_completo():
    assert _repo_mlx("alguien/mi-whisper") == "alguien/mi-whisper"


def test_parrafos_corta_en_silencio_largo():
    segs = [Segmento(0, 2, " Hola."), Segmento(2.2, 4, " ¿Cómo estás?"),
            Segmento(8, 10, " Otro tema.")]
    assert agrupar_en_parrafos(segs, pausa=2.0) == ["Hola. ¿Cómo estás?", "Otro tema."]


def test_parrafos_tope_de_palabras_solo_en_fin_de_oracion():
    segs = [Segmento(0, 1, "uno dos tres"), Segmento(1, 2, "cuatro cinco."),
            Segmento(2, 3, "seis siete.")]
    # Pasa el tope en "tres" pero no corta hasta el punto.
    assert agrupar_en_parrafos(segs, max_palabras=3) == [
        "uno dos tres cuatro cinco.", "seis siete."]


def test_parrafos_ignora_segmentos_vacios():
    segs = [Segmento(0, 1, "  "), Segmento(1, 2, " Algo.")]
    assert agrupar_en_parrafos(segs) == ["Algo."]


def test_parrafos_sin_segmentos():
    assert agrupar_en_parrafos([]) == []
