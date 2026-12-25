# PyInstaller spec: bundles the sidecar as a self-contained onedir app.
# Build:  .venv\Scripts\pyinstaller jarvis-sidecar.spec --noconfirm
from PyInstaller.utils.hooks import collect_all, collect_data_files

datas, binaries, hiddenimports = [], [], []

for pkg in ["faster_whisper", "piper", "fastembed", "onnxruntime", "tokenizers",
            "openwakeword", "trafilatura", "pycaw", "comtypes",
            # justext is trafilatura's rescue extractor and reads its
            # stoplists/ directory at first use; without them every page that
            # reached the rescue path raised FileNotFoundError inside
            # fetch_page (2026-09-06 10:57, the chess-pawn search).
            "justext",
            "kokoro_onnx", "playwright", "mcp",
            "espeakng_loader", "phonemizer", "num2words", "cssselect", "lxml",
            "onnx_asr", "winocr",
            # the documents he hands in: python-docx and openpyxl both read
            # template XML out of their own package directories, so the DATA
            # matters as much as the code (2026-09-08).
            "docx", "openpyxl", "pypdf",
            # courlan (trafilatura's URL cleaner) reads tld/res/*.dat.txt; without
            # the package's data it tries to DOWNLOAD the public suffix list into
            # the bundle on every fetch, cannot, and logs an ERROR each time.
            "tld"]:
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# winrt is a namespace package split across many wheels: collect each one we use
for pkg in ["winrt.runtime", "winrt.windows.foundation", "winrt.windows.foundation.collections",
            "winrt.windows.globalization", "winrt.windows.graphics.imaging", "winrt.windows.media.ocr",
            "winrt.windows.storage.streams", "winrt._winrt_windows_media_ocr"]:
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hiddenimports += h
    except Exception as e:
        print("collect skipped", pkg, e)

# The face model for presence detection. 227 KB, and vision_presence looks for
# it under sys._MEIPASS/models at runtime — without this line the frozen build
# silently loses face detection while every offline test still passes, because
# the tests stub the detector.
# The default slicer profile. Without it a frozen build slices with PrusaSlicer's
# own defaults instead of the 0.4 mm FDM profile shipped here, and the estimates
# would quietly be for a different printer than the one described.
datas += [("profiles/generic_fdm_0.4.ini", "profiles")]
# The Pocket TTS worker is RUN AS A FILE by the C:\AI interpreter, not
# imported, so it has to exist on disk next to the bundle. Without this line
# the installed build spawned a python that could not open the file, 1,077
# times in one evening, and JARVIS quietly spoke with the Kokoro fallback
# while the log said "pocket tts worker said ''".
datas += [("audio/pocket_worker.py", "audio")]
# Every Massachusetts town (geo.py reads it beside itself: Path(__file__).parent
# is _MEIPASS in the bundle). Without it the frozen build has no towns, so the
# scanner desk can place nothing and the news judge has no distances.
datas += [("data/ma_towns.csv", "data")]
datas += [("models/face_detection_yunet_2023mar.onnx", "models"),
          ("models/object_detection_yolox_2022nov.onnx", "models"),
          ("models/face_recognition_sface_2021dec.onnx", "models"),
          ("models/hand_landmarker.task", "models"),
          # Google's pose model, for "measure me" (body_fit.py). Downloaded with
          # his OK on 2026-12-25; sha256 4eaa5eb7a98365221087693fcc286334cf0858e2eb6e15b506aa4a7ecdcec4ad
          ("models/pose_landmarker_full.task", "models")]

# mediapipe was installed with --no-deps (its declared opencv-contrib dependency
# would fight the opencv-python everything else uses; plain cv2 satisfies every
# import it makes). collect_all grabs its 55 MB C library and the tasks python
# tree. Its hidden imports mention matplotlib, which is stubbed at runtime in
# vision_hands - PyInstaller only warns about hidden imports it cannot find.
try:
    d, b, h = collect_all("mediapipe")
    datas += d; binaries += b
    hiddenimports += [x for x in h if not x.startswith("matplotlib")]
except Exception as e:
    print("collect skipped mediapipe", e)

hiddenimports += [
    "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto",
    "uvicorn.protocols", "uvicorn.protocols.http", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets", "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan", "uvicorn.lifespan.on",
    "sounddevice", "_sounddevice_data",
    "win32gui", "win32con", "win32clipboard", "win32api", "win32ui", "win32process",
    "mss",
]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "pyinstaller"],  # PIL required by fastembed
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="jarvis-sidecar",
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="jarvis-sidecar",
)
