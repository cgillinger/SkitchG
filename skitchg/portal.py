"""Screenshot through the XDG desktop portal (GNOME's own screenshot UI).

GNOME does not let applications read the screen on Wayland. The portal shows
the system screenshot dialog and hands back the file the user captured.

jeepney is used instead of QtDBus because PySide6 cannot unpack the a{sv}
dictionary in the portal's reply.
"""

import os
import secrets
import threading

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImage

SERVICE = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"


def use_portal():
    """True on a GNOME Wayland session (Ubuntu reports "ubuntu:GNOME")."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return QGuiApplication.platformName().startswith("wayland") and "GNOME" in desktop


class PortalScreenshot(QObject):
    """One request; emits finished(image, ok) exactly once.

    Same convention as capture_region: (QImage, True) on success,
    (None, True) when the user cancels, (None, False) on failure.
    """

    finished = Signal(object, bool)

    def start(self):
        """Ask for the system dialog. False if the portal is unreachable."""
        try:
            from jeepney import DBusAddress, MatchRule, MessageType, message_bus, new_method_call
            from jeepney.io.blocking import open_dbus_connection

            conn = open_dbus_connection(bus="SESSION")
        except Exception:  # no jeepney or no session bus
            return False
        try:
            # The reply arrives as a signal on a path derived from our bus name
            # and token; subscribe before calling so it cannot be missed.
            token = "skitchg_" + secrets.token_hex(8)
            sender = conn.unique_name[1:].replace(".", "_")
            rule = MatchRule(type="signal", member="Response",
                             interface="org.freedesktop.portal.Request",
                             path=f"{PATH}/request/{sender}/{token}")
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            responses = conn.filter(rule)
            portal = DBusAddress(PATH, bus_name=SERVICE,
                                 interface="org.freedesktop.portal.Screenshot")
            call = new_method_call(portal, "Screenshot", "sa{sv}",
                                   ("", {"handle_token": ("s", token),
                                         "interactive": ("b", True)}))
            reply = conn.send_and_get_reply(call, timeout=25)
            if reply.header.message_type == MessageType.error:
                conn.close()
                return False
        except Exception:
            conn.close()
            return False
        # The user may take any amount of time, so wait off the GUI thread.
        threading.Thread(target=self._wait, args=(conn, responses), daemon=True).start()
        return True

    def _wait(self, conn, responses):
        image, ok = None, False
        try:
            code, results = conn.recv_until_filtered(responses.queue).body
            if code == 1:  # cancelled by the user
                ok = True
            elif code == 0:
                loaded = QImage(QUrl(results["uri"][1]).toLocalFile())
                if not loaded.isNull():
                    image, ok = loaded, True
        except Exception:
            pass  # reported as a failure below
        finally:
            conn.close()
        self.finished.emit(image, ok)  # queued to the GUI thread
