"""Screen capture backend plus the shared "capture, pick a region, save" flow."""

import os
import shutil
import subprocess
import tempfile
from datetime import datetime

from PySide6.QtCore import QPointF, QRect, QSettings, QStandardPaths, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMessageBox

from .portal import PortalScreenshot, use_portal
from .snip import SnipSession

# Platforms where Qt can read the screen contents itself.
DIRECT_PLATFORMS = ("windows", "xcb", "cocoa")
TOOL_TIMEOUT = 15  # seconds

POINTER_SETTING = "capture/include_pointer"

# The one active session (if any): keeps it alive and blocks double captures.
_active_session = None


def include_pointer():
    """Whether screenshots should show the mouse pointer (default: hidden)."""
    return QSettings().value(POINTER_SETTING, False, type=bool)


def set_include_pointer(enabled):
    QSettings().setValue(POINTER_SETTING, bool(enabled))


def draw_pointer(image, pos, scale=1.0):
    """Paint a standard arrow pointer with its tip at pos (image pixels).

    Qt's own screen grab never contains the pointer, so it is drawn on top.
    """
    s = 1.25 * scale
    path = QPainterPath(QPointF(pos))
    for x, y in [(0, 16), (4, 12.5), (7, 19), (9.5, 18), (6.5, 11.5), (11.5, 11.5)]:
        path.lineTo(pos.x() + x * s, pos.y() + y * s)
    path.closeSubpath()
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor("white"), 1.2 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.setBrush(QColor("black"))
    painter.drawPath(path)
    painter.end()


def split_by_screens(image, rects):
    """Cut a whole-workspace image into one image per logical screen rect.

    The tools capture physical pixels while screen geometries are logical,
    so the scale is derived from the image/bounding-box width ratio.
    """
    if image.isNull() or not rects:
        return []
    bounding = rects[0]
    for r in rects[1:]:
        bounding = bounding.united(r)
    scale = image.width() / bounding.width()
    parts = []
    for r in rects:
        crop = QRect(round((r.x() - bounding.x()) * scale),
                     round((r.y() - bounding.y()) * scale),
                     round(r.width() * scale), round(r.height() * scale))
        parts.append(image.copy(crop.intersected(image.rect())))
    return parts


def _tool_commands(path, pointer=False):
    # Spectacle is authorized by KWin to capture on Wayland and shows no UI
    # in background mode; the others cover wlroots and GNOME. All of them
    # leave the pointer out unless asked to include it.
    return [
        ("spectacle", ["spectacle", "-b", "-n", "-f"] + (["-p"] if pointer else []) + ["-o", path]),
        ("grim", ["grim"] + (["-c"] if pointer else []) + [path]),
        ("gnome-screenshot", ["gnome-screenshot"] + (["-p"] if pointer else []) + ["-f", path]),
    ]


def _grab_with_tool(pointer=False):
    """Whole-workspace image from the first available external tool."""
    tmp = tempfile.mkdtemp(prefix="skitchg-capture-")
    try:
        path = os.path.join(tmp, "capture.png")
        for exe, cmd in _tool_commands(path, pointer):
            if shutil.which(exe) is None:
                continue
            try:
                subprocess.run(cmd, timeout=TOOL_TIMEOUT, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (subprocess.SubprocessError, OSError):
                continue
            image = QImage(path)
            if not image.isNull():
                return image
        return QImage()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def grab_screens():
    """One frozen image per screen in physical pixels, [] on failure."""
    screens = QGuiApplication.screens()
    pointer = include_pointer()
    if QGuiApplication.platformName() in DIRECT_PLATFORMS:
        grabbed = [(s, s.grabWindow(0).toImage()) for s in screens]
        grabbed = [(s, i) for s, i in grabbed if not i.isNull()]
        if pointer:
            pos = QCursor.pos()
            for s, i in grabbed:
                geo = s.geometry()
                if geo.contains(pos):
                    scale = i.width() / geo.width()
                    draw_pointer(i, (pos - geo.topLeft()) * scale, scale)
        return grabbed
    image = _grab_with_tool(pointer)
    parts = split_by_screens(image, [s.geometry() for s in screens])
    return [(s, i) for s, i in zip(screens, parts) if not i.isNull()]


def screenshots_dir():
    pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
    if not pictures:
        pictures = os.path.expanduser("~/Pictures")
    # Swedish KDE/Spectacle uses "Skärmbilder"; reuse it so saved captures land
    # next to the user's existing screenshots.
    swedish = os.path.join(pictures, "Skärmbilder")
    path = swedish if os.path.isdir(swedish) else os.path.join(pictures, "Screenshots")
    os.makedirs(path, exist_ok=True)
    return path


def new_screenshot_path():
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(screenshots_dir(), f"Screenshot_{stamp}.png")


def _capture_with_portal(on_done):
    """Let the system dialog do both the grab and the region selection."""
    global _active_session
    request = PortalScreenshot()

    def on_finished(image, ok):
        global _active_session
        _active_session = None
        request.deleteLater()
        if not ok:
            QMessageBox.critical(None, "SkitchG",
                                 "The system screenshot dialog returned no image.")
        on_done(image, ok)

    request.finished.connect(on_finished)
    if not request.start():
        return False
    _active_session = request
    return True


def capture_region(on_done):
    """Grab the screens and let the user pick a region.

    Calls on_done(image, ok): a selection gives (QImage, True), a cancelled
    selection (None, True) and a failure (None, False). Nothing is kept on
    disk; the user decides that with Save.
    """
    global _active_session
    if _active_session is not None:
        return

    if use_portal() and _capture_with_portal(on_done):
        return

    screens = grab_screens()
    if not screens:
        QMessageBox.critical(
            None, "SkitchG",
            "Could not capture the screen. No screenshot tool was found "
            "(on Linux with Wayland SkitchG needs spectacle, grim or "
            "gnome-screenshot).")
        on_done(None, False)
        return

    session = SnipSession(screens)
    _active_session = session

    def on_finished(image):
        global _active_session
        _active_session = None
        session.deleteLater()
        on_done(image, True)

    session.finished.connect(on_finished)
    session.start()
