"""Portal screenshot tests against a fake portal on a private D-Bus.

Run with:  python tests/test_portal.py   (or pytest)
Skipped where there is no dbus-daemon (Windows, minimal containers).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from skitchg.portal import PATH, SERVICE, PortalScreenshot  # noqa: E402


# No <servicedir>: the stock session config would let the daemon start the
# real xdg-desktop-portal installed on this machine.
BUS_CONFIG = """<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def _serve_one(conn, code, results):
    """Answer a single Screenshot call the way xdg-desktop-portal does."""
    from jeepney import DBusAddress, HeaderFields, new_method_return, new_signal

    while True:
        call = conn.receive(timeout=10)
        if call.header.fields.get(HeaderFields.member) == "Screenshot":
            break
    options = call.body[1]
    assert options["interactive"] == ("b", True)
    sender = call.header.fields[HeaderFields.sender][1:].replace(".", "_")
    path = f"{PATH}/request/{sender}/{options['handle_token'][1]}"
    conn.send(new_method_return(call, "o", (path,)))
    request = DBusAddress(path, interface="org.freedesktop.portal.Request")
    conn.send(new_signal(request, "Response", "ua{sv}", (code, results)))


def _request(code, results):
    """Run one request against the fake portal, return (image, ok)."""
    from jeepney import message_bus
    from jeepney.io.blocking import open_dbus_connection

    with open_dbus_connection(bus="SESSION") as conn:
        conn.send_and_get_reply(message_bus.RequestName(SERVICE), timeout=5)
        server = threading.Thread(target=_serve_one, args=(conn, code, results))
        server.start()
        got = []
        loop = QEventLoop()
        request = PortalScreenshot()
        request.finished.connect(lambda image, ok: (got.append((image, ok)), loop.quit()))
        assert request.start()
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        server.join()
    assert len(got) == 1, "no response from the portal request"
    return got[0]


def test_portal():
    if not sys.platform.startswith("linux") or shutil.which("dbus-daemon") is None:
        print("portal test skipped (needs Linux and dbus-daemon)")
        return
    with tempfile.NamedTemporaryFile("w", suffix=".conf") as config:
        config.write(BUS_CONFIG)
        config.flush()
        daemon = subprocess.Popen(
            ["dbus-daemon", f"--config-file={config.name}", "--nofork", "--print-address"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        address = daemon.stdout.readline().strip()  # config is read by now
    previous = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    try:
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = address

        # No portal on the bus: the caller must be able to fall back.
        assert not PortalScreenshot().start()

        with tempfile.TemporaryDirectory() as tmp:
            # A space in the name checks that the URI is decoded.
            path = os.path.join(tmp, "screen shot.png")
            source = QImage(40, 30, QImage.Format_RGB32)
            source.fill(QColor("red"))
            assert source.save(path)
            uri = bytes(QUrl.fromLocalFile(path).toEncoded()).decode()
            image, ok = _request(0, {"uri": ("s", uri)})
        assert ok and (image.width(), image.height()) == (40, 30)

        assert _request(1, {}) == (None, True)    # cancelled by the user
        assert _request(2, {}) == (None, False)   # portal error
        assert _request(0, {}) == (None, False)   # success without an image
    finally:
        daemon.terminate()
        daemon.wait()
        if previous is None:
            os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        else:
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = previous


if __name__ == "__main__":
    test_portal()
    print("PORTAL TESTS PASSED")
