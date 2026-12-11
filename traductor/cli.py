#!/usr/bin/env python3
"""
Traduce documentos entre idiomas usando Ollama.
Soporta DOCX (preservando formato), PDF, RTF, DOC, ODT (vía LibreOffice),
EPUB (nativo, preservando imágenes y estilos) y HTML.

Uso:
    python traductor-eng-sp.py libro.docx                          # selector interactivo de idiomas
    python traductor-eng-sp.py libro.epub --de-idioma en --a-idioma es  # inglés → español directo
    python traductor-eng-sp.py libro.pdf --de-idioma fr --a-idioma de  # francés → alemán
"""

import argparse
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

try:
    import ollama
except ImportError:
    print("❌ Falta instalar: pip install ollama")
    sys.exit(1)

try:
    from tqdm import tqdm
except ImportError:
    print("❌ Falta instalar: pip install tqdm")
    sys.exit(1)

from .config import (MODELO_DEFAULT, MODELO_VISION_DEFAULT, MODELO_WHISPER_DEFAULT,
                     PAUSA_ENTRE_CHUNKS, FUENTE_DEFAULT, TAMANO_FUENTE_DEFAULT)
from .audio_handler import FORMATOS_AUDIO, transcribir, agrupar_en_parrafos
from .converter import convertir_a_docx, convertir_con_calibre
from .utils import normalizar_path_entrada
from .docx_handler import (extraer_unidades, mergear_parrafos, desagrupar_formatos,
                           recolectar_links_traducibles, asignar_traducciones_links,
                           aplicar_traducciones, aplicar_fuente, guardar_docx,
                           extraer_imagenes, aplicar_captions_imagenes)
from .epub_handler import (abrir_epub, extraer_capitulos, aplicar_traducciones_epub, guardar_epub,
                           exportar_revision, importar_revision, extraer_imagenes_epub)

from .html_handler import (parsear_html, extraer_nodos_texto, aplicar_traducciones_html,
                            extraer_imagenes_html, aplicar_captions_imagenes_html,
                            crear_resolver_filesystem)
from .idiomas import seleccionar_idioma, idioma_por_codigo, _IDIOMAS_POR_CODIGO
from .translator import traducir_chunks, traducir_imagenes, resolver_cache_al_inicio
from .utils import contar_palabras_efectivas

FORMATOS_SOPORTADOS = {".docx", ".pdf", ".rtf", ".doc", ".odt", ".epub", ".html", ".htm"} | FORMATOS_AUDIO


def _imprimir_duracion(inicio: datetime):
    """Imprime fecha/hora de fin y duración del proceso."""
    fin = datetime.now()
    duracion = fin - inicio
    horas, resto = divmod(int(duracion.total_seconds()), 3600)
    minutos, segundos = divmod(resto, 60)
    partes = []
    if horas:
        partes.append(f"{horas}h")
    if minutos:
        partes.append(f"{minutos}m")
    partes.append(f"{segundos}s")
    print(f"⏱️  Fin:    {fin.strftime('%Y-%m-%d %H:%M:%S')}  (duración: {' '.join(partes)})")


def guardar_reporte_sospechosos(ruta_salida: Path, sospechosos: list[dict]) -> Path | None:
    """Guarda un reporte de traducciones sospechosas junto al archivo de salida.
    Devuelve la ruta del reporte o None si no hay sospechosos.
    """
    if not sospechosos:
        return None
    ruta_reporte = ruta_salida.with_name(ruta_salida.stem + "_sospechosos.txt")
    lineas = [f"Reporte de traducciones sospechosas — {ruta_salida.name}", "=" * 60, ""]
    for s in sospechosos:
        ref = s.get("referencia", f"Chunk {s['chunk']}")
        lineas.append(f"👁️  {ref}")
        lineas.append(f"   Anomalías: {', '.join(s['anomalias'])}")
        lineas.append(f"   Original:    {s['original']}...")
        lineas.append(f"   Traducción:  {s['traduccion']}...")
        lineas.append("")
    lineas.append(f"Total: {len(sospechosos)} bloque(s) sospechoso(s)")
    ruta_reporte.write_text("\n".join(lineas), encoding="utf-8")
    return ruta_reporte


def verificar_modelo(modelo: str, actualizar: bool = False):
    """Verifica que Ollama esté corriendo y el modelo disponible."""
    print(f"\n🔍 Verificando modelo '{modelo}' en Ollama...")
    try:
        modelos_disponibles = [m.model for m in ollama.list().models]
    except Exception:
        print("❌ No se puede conectar con Ollama. ¿Está corriendo? Probá: ollama serve")
        sys.exit(1)

    modelo_base = modelo.split(":")[0]
    if not any(modelo_base in m for m in modelos_disponibles):
        print(f"⚠️  Modelo '{modelo}' no encontrado localmente.")
        print(f"   Descargándolo ahora (puede tardar varios minutos)...")
        ollama.pull(modelo)
    elif actualizar:
        print(f"🔄 Buscando actualizaciones para '{modelo}'...")
        hubo_descarga = False
        for progreso in ollama.pull(modelo, stream=True):
            status = progreso.get("status", "")
            total = progreso.get("total")
            completed = progreso.get("completed")
            if status.startswith("pulling") and total and completed is not None and completed < total:
                hubo_descarga = True
        if hubo_descarga:
            print(f"   ✅ Modelo '{modelo}' actualizado a la última versión.")
        else:
            print(f"   ✅ '{modelo}' ya está en la última versión.")


USO = """\
Traductor de documentos (Ollama)
================================

Uso:
    python traductor-de-textos.py <archivo> [opciones]

Formatos soportados: DOCX, PDF, RTF, DOC, ODT, EPUB, HTML
Audio/video (transcripción con Whisper): MP3, WAV, M4A, OGG, FLAC, MP4, ...

Ejemplos:
    python traductor-de-textos.py libro.docx
        → selector interactivo de idiomas

    python traductor-de-textos.py libro.epub --de-idioma en --a-idioma es
        → inglés → español (sin selector)

    python traductor-de-textos.py libro.pdf --de-idioma fr --a-idioma de
        → francés → alemán

    python traductor-de-textos.py libro.docx --traducir-imagenes
        → además traduce el texto dentro de las imágenes

    python traductor-de-textos.py entrevista.m4a --solo-transcribir
        → audio a texto en el mismo idioma que se habla

    python traductor-de-textos.py entrevista.m4a --a-idioma es
        → transcribe y traduce al español (idioma hablado autodetectado)

    python traductor-de-textos.py --actualizar-modelo
        → solo verifica/actualiza el modelo de Ollama

Para ver todas las opciones:
    python traductor-de-textos.py --help
"""


def procesar_audio(args, ruta_entrada: Path):
    """Audio → texto con Whisper y, si corresponde, texto → otro idioma.

    Siempre guarda la transcripción en el idioma original
    (<entrada>_transcripcion.txt). Si hay idioma de destino distinto del
    hablado, guarda además la traducción (<entrada>_<destino>.txt).
    """
    for arg_name, arg_val in [("--de-idioma", args.de_idioma), ("--a-idioma", args.a_idioma)]:
        if arg_val and arg_val not in _IDIOMAS_POR_CODIGO:
            print(f"❌ Código de idioma '{arg_val}' no reconocido para {arg_name}")
            sys.exit(1)

    # El idioma hablado no se pregunta: Whisper lo detecta si no se pasa.
    idioma_origen = args.de_idioma
    if args.solo_transcribir:
        idioma_destino = None
    else:
        idioma_destino = args.a_idioma or seleccionar_idioma("Idioma de destino:", default="es")
        if idioma_destino == idioma_origen:
            idioma_destino = None  # mismo idioma = solo transcribir

    ruta_transcripcion = ruta_entrada.with_name(ruta_entrada.stem + "_transcripcion.txt")
    if idioma_destino is None and args.salida:
        ruta_transcripcion = Path(args.salida)

    ruta_traduccion = ruta_cache = None
    if idioma_destino:
        ruta_traduccion = Path(args.salida) if args.salida else ruta_entrada.with_name(
            ruta_entrada.stem + f"_{idioma_destino}.txt")
        ruta_cache = ruta_traduccion.with_suffix(ruta_traduccion.suffix + ".cache.json")
        resolver_cache_al_inicio(ruta_cache)

    inicio = datetime.now()
    print(f"\n⏱️  Inicio: {inicio.strftime('%Y-%m-%d %H:%M:%S')}")
    if idioma_destino:
        # Antes de transcribir: que no falle Ollama después de esperar a Whisper.
        verificar_modelo(args.modelo, actualizar=args.actualizar_modelo)

    print(f"🎙️  Transcribiendo: {ruta_entrada.name}  (Whisper {args.modelo_whisper})")
    print("   La primera vez descarga el modelo (~1.5 GB).")
    try:
        transcripcion = transcribir(ruta_entrada, idioma_origen, args.modelo_whisper)
    except RuntimeError as e:
        print(f"❌ {e}")
        sys.exit(1)

    parrafos = agrupar_en_parrafos(transcripcion.segmentos)
    if not parrafos:
        print("❌ Whisper no encontró habla en el audio.")
        sys.exit(1)

    hablado = transcripcion.idioma
    etiqueta = idioma_por_codigo(hablado) if hablado in _IDIOMAS_POR_CODIGO else hablado
    print(f"   Idioma hablado: {etiqueta}  —  "
          f"{sum(contar_palabras_efectivas(p) for p in parrafos):,} palabras, {len(parrafos)} párrafos")

    ruta_transcripcion.write_text("\n\n".join(parrafos) + "\n", encoding="utf-8")
    print(f"\n✅ Transcripción guardada en: {ruta_transcripcion}")

    if idioma_destino and idioma_destino == hablado:
        print("   El audio ya está en el idioma de destino: no hace falta traducir.")
        idioma_destino = None
    if idioma_destino and hablado not in _IDIOMAS_POR_CODIGO:
        print(f"⚠️  Idioma detectado '{hablado}' no está en la lista de traducción. "
              f"Si la detección se equivocó, repetí con --de-idioma CÓDIGO.")
        idioma_destino = None

    if idioma_destino:
        nombre_origen = _IDIOMAS_POR_CODIGO[hablado][0]
        nombre_destino = _IDIOMAS_POR_CODIGO[idioma_destino][0]
        print(f"\n🌐 {idioma_por_codigo(hablado)} → {idioma_por_codigo(idioma_destino)}")
        traducciones, errores, sospechosos = traducir_chunks(
            parrafos, args.modelo, PAUSA_ENTRE_CHUNKS,
            hablado, idioma_destino, nombre_origen, nombre_destino,
            ruta_cache=ruta_cache)
        ruta_traduccion.write_text("\n\n".join(traducciones) + "\n", encoding="utf-8")
        print(f"\n✅ Traducción guardada en: {ruta_traduccion}")
        if errores:
            print(f"   ⚠️  Párrafos con error (revisar manualmente): {errores}")
        ruta_reporte = guardar_reporte_sospechosos(ruta_traduccion, sospechosos)
        if ruta_reporte:
            print(f"   👁️  {len(sospechosos)} párrafo(s) con posible anomalía → {ruta_reporte.name}")
    if ruta_cache and ruta_cache.exists():
        ruta_cache.unlink()

    _imprimir_duracion(inicio)


def main():
    parser = argparse.ArgumentParser(
        description="Traduce documentos entre idiomas usando Ollama"
    )
    parser.add_argument("entrada", nargs="?", default=None,
                        help="Archivo de entrada (DOCX, PDF, RTF, DOC, ODT, EPUB)")
    parser.add_argument(
        "--de-idioma", default=None, metavar="CÓDIGO",
        help="Idioma de origen (código de 2 letras, ej: en). Si se omite, selector interactivo"
    )
    parser.add_argument(
        "--a-idioma", default=None, metavar="CÓDIGO",
        help="Idioma de destino (código de 2 letras, ej: es). Si se omite, selector interactivo"
    )
    parser.add_argument(
        "--modelo", default=MODELO_DEFAULT,
        help=f"Modelo Ollama a usar (default: {MODELO_DEFAULT})"
    )
    parser.add_argument(
        "--modelo-vision", default=MODELO_VISION_DEFAULT,
        help=f"Modelo de vision para el OCR de --traducir-imagenes "
             f"(default: {MODELO_VISION_DEFAULT}). El modelo de traduccion no "
             f"sirve para transcribir: son dos modelos distintos a proposito."
    )
    parser.add_argument(
        "--limite", type=int, default=None, metavar="N",
        help="Traducir solo los primeros N bloques de texto"
    )
    parser.add_argument(
        "--salida", default=None,
        help="Archivo de salida (default: <entrada>_<destino>.<ext>)"
    )
    parser.add_argument(
        "--fuente", default=None,
        help=f"Fuente para el documento de salida (default: conservar original, ej: '{FUENTE_DEFAULT}')"
    )
    parser.add_argument(
        "--tamano-fuente", type=int, default=None,
        help=f"Tamaño de fuente en puntos (default: conservar original, ej: {TAMANO_FUENTE_DEFAULT})"
    )
    parser.add_argument(
        "--revisar", action="store_true",
        help="EPUB: exportar capítulos traducidos como HTMLs navegables para revisión manual"
    )
    parser.add_argument(
        "--desde-revision", default=None, metavar="CARPETA",
        help="EPUB: generar EPUB final usando HTMLs corregidos de una carpeta de revisión"
    )
    parser.add_argument(
        "--actualizar-modelo", action="store_true",
        help="Verificar si hay una versión más nueva del modelo en el registro de Ollama"
    )
    parser.add_argument(
        "--traducir-imagenes", action="store_true",
        help="También traducir el texto que aparece dentro de las imágenes. "
             "Agrega un caption debajo de cada imagen con texto."
    )
    parser.add_argument(
        "--solo-transcribir", action="store_true",
        help="Audio: solo pasar a texto, en el mismo idioma que se habla (sin traducir)"
    )
    parser.add_argument(
        "--modelo-whisper", default=MODELO_WHISPER_DEFAULT,
        help=f"Audio: modelo Whisper para transcribir (default: {MODELO_WHISPER_DEFAULT}). "
             f"Se descarga solo la primera vez."
    )
    # Sin ningún argumento: mostrar uso y salir
    if len(sys.argv) == 1:
        print(USO)
        sys.exit(0)

    args = parser.parse_args()

    # Modo solo actualización de modelo (sin archivo de entrada)
    if args.actualizar_modelo and not args.entrada:
        verificar_modelo(args.modelo, actualizar=True)
        verificar_modelo(args.modelo_vision, actualizar=True)
        return

    if not args.entrada:
        print("❌ Falta el archivo de entrada (o usá --actualizar-modelo solo).\n")
        print(USO)
        sys.exit(1)

    # Normalizar paths según el entorno (Windows ↔ WSL) antes de usarlos
    args.entrada = normalizar_path_entrada(args.entrada)
    args.salida = normalizar_path_entrada(args.salida)
    args.desde_revision = normalizar_path_entrada(args.desde_revision)

    ruta_entrada = Path(args.entrada)
    if not ruta_entrada.exists():
        print(f"❌ Archivo no encontrado: {ruta_entrada}")
        sys.exit(1)

    ext = ruta_entrada.suffix.lower()
    if ext not in FORMATOS_SOPORTADOS:
        print(f"❌ Formato no soportado: {ext}")
        print(f"   Formatos válidos: {', '.join(sorted(FORMATOS_SOPORTADOS))}")
        sys.exit(1)

    if (args.revisar or args.desde_revision) and ext != ".epub":
        print("❌ --revisar y --desde-revision solo funcionan con archivos EPUB.")
        sys.exit(1)

    if ext in FORMATOS_AUDIO:
        procesar_audio(args, ruta_entrada)
        return

    # ── Rama --desde-revision (no necesita traducir) ──
    if args.desde_revision:
        dir_revision = Path(args.desde_revision)
        if not dir_revision.is_dir():
            print(f"❌ Carpeta no encontrada: {dir_revision}")
            sys.exit(1)

        ruta_salida = Path(args.salida) if args.salida else ruta_entrada.with_name(
            ruta_entrada.stem + "_traducido.epub"
        )

        print(f"📖 Leyendo EPUB original: {ruta_entrada.name}")

        print(f"📝 Aplicando revisión desde: {dir_revision}")
        contenidos = importar_revision(ruta_entrada, dir_revision)

        guardar_epub(ruta_entrada, ruta_salida, contenidos)
        print(f"\n✅ EPUB generado desde revisión.")
        print(f"   Guardado en: {ruta_salida}")
        return

    # ── Selección de idiomas ──
    # Validar códigos si se pasaron por CLI
    for arg_name, arg_val in [("--de-idioma", args.de_idioma), ("--a-idioma", args.a_idioma)]:
        if arg_val and arg_val not in _IDIOMAS_POR_CODIGO:
            print(f"❌ Código de idioma '{arg_val}' no reconocido para {arg_name}")
            sys.exit(1)

    idioma_origen = args.de_idioma or seleccionar_idioma("Idioma de origen:", default="en")
    idioma_destino = args.a_idioma or seleccionar_idioma("Idioma de destino:", default="es")

    if idioma_origen == idioma_destino:
        print("❌ El idioma de origen y destino no pueden ser el mismo.")
        sys.exit(1)

    nombre_origen = _IDIOMAS_POR_CODIGO[idioma_origen][0]  # nombre en inglés
    nombre_destino = _IDIOMAS_POR_CODIGO[idioma_destino][0]
    print(f"\n🌐 {idioma_por_codigo(idioma_origen)} → {idioma_por_codigo(idioma_destino)}")

    # Extensión de salida según formato
    if ext in (".epub",):
        ext_salida = f"_{idioma_destino}.epub"
    elif ext in (".html", ".htm"):
        ext_salida = f"_{idioma_destino}.docx"
    else:
        ext_salida = f"_{idioma_destino}.docx"

    ruta_salida = Path(args.salida) if args.salida else ruta_entrada.with_name(
        ruta_entrada.stem + ext_salida
    )

    # Preguntar por caché antes de cualquier trabajo pesado (conversión, lectura, etc.)
    ruta_cache = ruta_salida.with_suffix(ruta_salida.suffix + '.cache.json')
    resolver_cache_al_inicio(ruta_cache)

    inicio = datetime.now()
    print(f"\n⏱️  Inicio: {inicio.strftime('%Y-%m-%d %H:%M:%S')}")

    verificar_modelo(args.modelo, actualizar=args.actualizar_modelo)
    if args.traducir_imagenes or args.actualizar_modelo:
        verificar_modelo(args.modelo_vision, actualizar=args.actualizar_modelo)

    print(f"📖 Leyendo: {ruta_entrada.name}")

    # ── Rama EPUB ──
    if ext == ".epub":
        book = abrir_epub(ruta_entrada)
        capitulos = extraer_capitulos(book)

        if not capitulos:
            print("❌ No se encontraron capítulos traducibles en el EPUB.")
            sys.exit(1)

        total_nodos = sum(len(c.nodos) for c in capitulos)
        total_palabras = sum(
            contar_palabras_efectivas(str(nodo).strip()) for c in capitulos for nodo in c.nodos
        )
        print(f"   {len(capitulos)} capítulos, {total_nodos} bloques de texto, {total_palabras:,} palabras")

        # Traducción de imágenes (opt-in): se hace antes de aplicar texto para
        # que cada capítulo se serialice una sola vez con todo aplicado.
        imagenes_epub = []
        if args.traducir_imagenes:
            imagenes_epub = extraer_imagenes_epub(book, capitulos)
            if imagenes_epub:
                print(f"\n🖼️  Imágenes con posible texto: {len(imagenes_epub)}")
                con_texto, sin_texto, errs_img = traducir_imagenes(
                    imagenes_epub, args.modelo, args.modelo_vision,
                    idioma_origen, idioma_destino,
                    nombre_origen, nombre_destino,
                )
                print(f"   (con texto: {con_texto}, sin texto: {sin_texto}, errores: {errs_img})")

        errores_total = []
        sospechosos_total = []
        nodos_traducidos = 0
        contenidos_epub = {}

        for i, capitulo in enumerate(capitulos, 1):
            textos = [str(nodo).strip() for nodo in capitulo.nodos]
            print(f"\n   Capítulo {i}/{len(capitulos)}: {len(textos)} bloques de texto")

            traducciones_nodos, errores, sospechosos_cap = traducir_chunks(textos, args.modelo, PAUSA_ENTRE_CHUNKS,
                                                            idioma_origen, idioma_destino,
                                                            nombre_origen, nombre_destino,
                                                            ruta_cache=ruta_cache)
            errores_total.extend(errores)
            for s in sospechosos_cap:
                s["referencia"] = f"Capítulo {i}, bloque {s['chunk']}"
            sospechosos_total.extend(sospechosos_cap)

            item_name, xhtml_bytes = aplicar_traducciones_epub(capitulo, traducciones_nodos)
            contenidos_epub[item_name] = xhtml_bytes
            nodos_traducidos += len(capitulo.nodos)

        if args.revisar:
            dir_revision = ruta_entrada.with_name(ruta_entrada.stem + "_revision")
            exportar_revision(book, capitulos, dir_revision)
            print(f"\n✅ Revisión exportada.")
            print(f"   Carpeta: {dir_revision}")
            print(f"   Abrí {dir_revision / 'index.html'} en el navegador para revisar.")
            print(f"   Cuando estés conforme, corré:")
            print(f"     python traductor-eng-sp.py {ruta_entrada.name} --desde-revision {dir_revision.name}")
        else:
            guardar_epub(ruta_entrada, ruta_salida, contenidos_epub)
            print(f"\n✅ Traducción completada.")
            print(f"   Guardado en: {ruta_salida}")

        print(f"   Capítulos: {len(capitulos)}, bloques traducidos: {nodos_traducidos}")
        if errores_total:
            print(f"   ⚠️  Chunks con error: {errores_total}")
        ruta_reporte = guardar_reporte_sospechosos(ruta_salida, sospechosos_total)
        if ruta_reporte:
            print(f"   👁️  {len(sospechosos_total)} bloque(s) con posible anomalía → {ruta_reporte.name}")
        # Limpiar caché de traducción
        if ruta_cache and ruta_cache.exists():
            ruta_cache.unlink()

        _imprimir_duracion(inicio)
        return

    # ── Rama HTML ──
    if ext in (".html", ".htm"):
        contenido = ruta_entrada.read_bytes()
        soup = parsear_html(contenido)
        nodos = extraer_nodos_texto(soup)

        if not nodos:
            print("❌ No se encontró texto traducible en el HTML.")
            sys.exit(1)

        textos = [str(n).strip() for n in nodos]
        total_palabras = sum(contar_palabras_efectivas(t) for t in textos)
        print(f"   {total_palabras:,} palabras, {len(textos)} bloques de texto")

        traducciones_nodos, errores, sospechosos = traducir_chunks(textos, args.modelo, PAUSA_ENTRE_CHUNKS,
                                                            idioma_origen, idioma_destino,
                                                            nombre_origen, nombre_destino,
                                                            ruta_cache=ruta_cache)

        aplicar_traducciones_html(nodos, traducciones_nodos)

        # Traducción de imágenes (opt-in): resolver es file-system relativo al HTML
        if args.traducir_imagenes:
            html_dir = ruta_entrada.parent
            imagenes_html = extraer_imagenes_html(soup, crear_resolver_filesystem(html_dir))
            if imagenes_html:
                print(f"\n🖼️  Imágenes con posible texto: {len(imagenes_html)}")
                con_texto, sin_texto, errs_img = traducir_imagenes(
                    imagenes_html, args.modelo, args.modelo_vision,
                    idioma_origen, idioma_destino,
                    nombre_origen, nombre_destino,
                )
                aplicados = aplicar_captions_imagenes_html(imagenes_html)
                print(f"   Captions agregados: {aplicados}  "
                      f"(con texto: {con_texto}, sin texto: {sin_texto}, errores: {errs_img})")

        # Limitar tamaño de imágenes para que no desborden la página en DOCX
        style_tag = soup.new_tag("style")
        style_tag.string = "img { max-width: 75%; height: auto; }"
        if soup.head:
            soup.head.append(style_tag)
        elif soup.html:
            head_tag = soup.new_tag("head")
            head_tag.append(style_tag)
            soup.html.insert(0, head_tag)

        # Guardar HTML traducido junto al original (para que los paths relativos
        # a imágenes/CSS de la carpeta asociada sigan funcionando) y convertir a DOCX.
        ruta_html_tmp = ruta_entrada.parent / (ruta_entrada.stem + f"_tmp_{idioma_destino}.html")
        try:
            ruta_html_tmp.write_text(str(soup), encoding="utf-8")

            dir_tmp = Path(tempfile.mkdtemp(prefix="traductor_"))
            ruta_docx = convertir_a_docx(ruta_html_tmp, dir_tmp)

            ruta_salida = Path(args.salida) if args.salida else ruta_entrada.with_name(
                ruta_entrada.stem + f"_{idioma_destino}.docx"
            )
            shutil.copy2(ruta_docx, ruta_salida)

            print(f"\n✅ Traducción completada.")
            print(f"   Guardado en: {ruta_salida}")
            if errores:
                print(f"   ⚠️  Chunks con error: {errores}")
            ruta_reporte = guardar_reporte_sospechosos(ruta_salida, sospechosos)
            if ruta_reporte:
                print(f"   👁️  {len(sospechosos)} chunk(s) con posible anomalía → {ruta_reporte.name}")
            # Limpiar caché de traducción
            if ruta_cache.exists():
                ruta_cache.unlink()
            _imprimir_duracion(inicio)
        finally:
            if ruta_html_tmp.exists():
                ruta_html_tmp.unlink()
            if dir_tmp.exists():
                shutil.rmtree(dir_tmp, ignore_errors=True)
        return

    # ── Rama DOCX / PDF / otros (vía conversión) ──
    dir_tmp = None
    if ext == ".docx":
        ruta_docx = ruta_entrada
    elif ext == ".pdf":
        dir_tmp = Path(tempfile.mkdtemp(prefix="traductor_"))
        ruta_docx = convertir_con_calibre(ruta_entrada, dir_tmp)
    else:
        dir_tmp = Path(tempfile.mkdtemp(prefix="traductor_"))
        ruta_docx = convertir_a_docx(ruta_entrada, dir_tmp)

    try:
        doc, unidades = extraer_unidades(ruta_docx)

        # Mergear párrafos partidos por soft-breaks (típico de PDF→DOCX vía Calibre)
        antes = len(unidades)
        unidades = mergear_parrafos(unidades)
        if len(unidades) < antes:
            print(f"   ↳ {antes - len(unidades)} fragmentos mergeados en sus párrafos contiguos")

        # Partir párrafos con formato mixto (negrita + normal) en unidades separadas
        # para que cada formato se traduzca en su propia llamada
        antes_fmt = len(unidades)
        unidades = desagrupar_formatos(unidades)
        if len(unidades) > antes_fmt:
            print(f"   ↳ {len(unidades) - antes_fmt} unidades extra por formato mixto")

        # Un DOCX de solo imagenes no tiene texto, pero con --traducir-imagenes
        # sigue habiendo trabajo que hacer: no es un error.
        if not unidades and not args.traducir_imagenes:
            print("❌ No se encontraron unidades de texto traducibles.")
            sys.exit(1)

        textos = [u.texto for u in unidades]

        if args.limite and args.limite < len(textos):
            textos = textos[:args.limite]
            unidades = unidades[:args.limite]
            print(f"   ⚠️  Limitado a los primeros {args.limite} bloques (--limite)")

        # El texto visible de los hipervínculos viaja como bloque aparte: dentro
        # del párrafo es solo un token ⟦N⟧, así el modelo nunca tiene que mover
        # un marcador con texto adentro.
        links = recolectar_links_traducibles(unidades)
        textos_links = [l.texto for l in links]

        bloques = textos + textos_links
        total_palabras = sum(contar_palabras_efectivas(t) for t in bloques)

        errores, sospechosos = [], []
        if not bloques:
            print("   Sin texto traducible: se procesan solo las imágenes.")
        else:
            print(f"   {total_palabras:,} palabras, {len(bloques)} bloques de texto")
            if textos_links:
                print(f"   ↳ {len(textos_links)} de ellos son textos de hipervínculo")
            tiempo_estimado = len(bloques) * 10
            mins = tiempo_estimado // 60
            print(f"   Tiempo estimado: ~{mins} minutos\n")

            traducciones, errores, sospechosos = traducir_chunks(bloques, args.modelo, PAUSA_ENTRE_CHUNKS,
                                                        idioma_origen, idioma_destino,
                                                        nombre_origen, nombre_destino,
                                                        ruta_cache=ruta_cache)

            for i, unidad in enumerate(unidades):
                if i < len(traducciones):
                    unidad.traduccion = traducciones[i]
                else:
                    unidad.traduccion = unidad.texto

            descartadas = asignar_traducciones_links(links, traducciones[len(textos):])
            if descartadas:
                print(f"   ⚠️  {descartadas} texto(s) de hipervínculo quedaron en el "
                      f"idioma original (la traducción no parecía un texto de link).")

            fallbacks_links = aplicar_traducciones(unidades)
            if fallbacks_links:
                print(f"   ⚠️  {fallbacks_links} párrafo(s) quedaron sin traducir para no "
                      f"romper sus hipervínculos/notas (el modelo alteró los tokens).")

        # Traducción de texto en imágenes (opt-in)
        if args.traducir_imagenes:
            imagenes = extraer_imagenes(doc)
            if imagenes:
                print(f"\n🖼️  Imágenes con posible texto: {len(imagenes)}")
                con_texto, sin_texto, errs_img = traducir_imagenes(
                    imagenes, args.modelo, args.modelo_vision,
                    idioma_origen, idioma_destino,
                    nombre_origen, nombre_destino,
                )
                aplicados = aplicar_captions_imagenes(imagenes)
                print(f"   Captions agregados: {aplicados}  "
                      f"(con texto: {con_texto}, sin texto: {sin_texto}, errores: {errs_img})")

        if args.fuente or args.tamano_fuente:
            fuente = args.fuente or FUENTE_DEFAULT
            tamano = args.tamano_fuente or TAMANO_FUENTE_DEFAULT
            aplicar_fuente(doc, fuente, tamano)
        guardar_docx(doc, ruta_salida)

        print(f"\n✅ Traducción completada.")
        print(f"   Guardado en: {ruta_salida}")
        print(f"   Unidades traducidas: {len(unidades)}")
        print(f"   Bloques procesados: {len(bloques) - len(errores)}/{len(bloques)}")
        if errores:
            print(f"   ⚠️  Bloques con error (revisar manualmente): {errores}")
        ruta_reporte = guardar_reporte_sospechosos(ruta_salida, sospechosos)
        if ruta_reporte:
            print(f"   👁️  {len(sospechosos)} bloque(s) con posible anomalía → {ruta_reporte.name}")
        # Limpiar caché de traducción
        if ruta_cache.exists():
            ruta_cache.unlink()
        _imprimir_duracion(inicio)

    finally:
        if dir_tmp and dir_tmp.exists():
            shutil.rmtree(dir_tmp, ignore_errors=True)
