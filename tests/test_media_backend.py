"""Desde el código, en Windows, el programa debe cargar el motor FFmpeg de Qt y no pasar en silencio al de Windows."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = """
import directory_commander_tux_tux
directory_commander_tux_tux.use_ffmpeg_media_backend()  # lo que hace el arranque del programa
from PySide6.QtCore import QTimer
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication
app = QApplication([])
player = QMediaPlayer()
QTimer.singleShot(100, app.quit)
app.exec()
"""


@pytest.mark.skipif(sys.platform != "win32", reason="el problema de las DLL es solo de Windows")
def test_the_ffmpeg_media_backend_loads():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_FORCE_STDERR_LOGGING="1", QT_LOGGING_RULES="qt.multimedia.plugin=true")
    env.pop("QT_MEDIA_BACKEND", None)
    output = subprocess.run([sys.executable, "-c", CHECK], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env, timeout=60)
    log = output.stderr
    assert 'Loading media backend "ffmpeg"' in log, log[-2000:]
    assert "alternative backend" not in log, log[-2000:]
