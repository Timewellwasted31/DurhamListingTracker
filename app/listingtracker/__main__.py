"""Entry point: python -m listingtracker"""

import os
import sys
import logging
from datetime import date
from pathlib import Path

from listingtracker.paths import (
    check_w_drive, ensure_directories, LOGS_DIR, MPL_CACHE_DIR,
)


# Keep the chart library's font cache with the app's other files instead of the user profile
os.environ["MPLCONFIGDIR"] = str(MPL_CACHE_DIR)

INSTANCE_NAME = "DurhamListingTracker-single-instance"


def setup_logging() -> None:
    log_file = LOGS_DIR / f"tracker-{date.today().isoformat()}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def _rates_changed() -> None:
    """New mortgage rates were found online: apply the active profile again, as the phone's
    profile changes are, so every figure uses the main rate's new number."""
    from listingtracker.operations import operations
    try:
        operations.request_profile_reload()
    except RuntimeError:  # the window isn't listening yet: it applies the profile as it opens
        pass


def main() -> None:
    if not check_w_drive():
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            app = QApplication(sys.argv)
            QMessageBox.critical(
                None,
                "Drive Not Found",
                "W: drive not found.\n\n"
                "This application stores all data on W:\\ListingTracker.\n"
                "Please ensure the drive is mounted and try again.",
            )
        except ImportError:
            print(
                "ERROR: W: drive not found. "
                "This application stores all data on W:\\ListingTracker.",
                file=sys.stderr,
            )
        sys.exit(1)

    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("Durham Listing Tracker")

    # Two copies would share one database; hand over to the copy that is already open
    if show_running_instance():
        sys.exit(0)

    ensure_directories()
    setup_logging()

    logger = logging.getLogger("listingtracker")
    logger.info("Starting Durham Listing Tracker")

    from listingtracker.db import init_db
    from listingtracker.savedpages import refresh_in_background

    init_db()
    refresh_in_background()
    from listingtracker.siteaccounts import renew_in_background
    renew_in_background()  # site sign-ins kept from running out

    from listingtracker.ui.main_window import MainWindow

    window = MainWindow()
    instances = listen_for_other_instances(window)  # keep a reference for the app's lifetime
    window.show()
    from listingtracker.mortgagerates import refresh_in_background as rates_in_background
    rates_in_background(_rates_changed)  # the main mortgage rate can follow the best found online
    from listingtracker.markettrends import refresh_in_background as trends_in_background
    trends_in_background()  # home price and rent trends, for the Offers tab's best and worst cases
    phone = start_phone_server()
    exit_code = app.exec()
    if phone:
        phone.stop()  # also takes the port forward off the router
    instances.close()
    sys.exit(exit_code)


def start_phone_server():
    """Serve the phone app while the desktop app is open, unless the settings turn it off.
    Returns the running server, or None."""
    from listingtracker.config import load_config

    if not load_config().get("phone_server", True):
        return None
    try:
        from listingtracker.api import PhoneServer
        phone = PhoneServer(access_log=False)
    except Exception:
        logging.getLogger("listingtracker").exception("Phone server could not start")
        return None
    phone.start()
    return phone


def show_running_instance(name: str = INSTANCE_NAME) -> bool:
    """If the app is already open, ask that copy to come to the front. True when it was."""
    from PySide6.QtNetwork import QLocalSocket

    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return False
    if sys.platform == "win32":
        # Windows only lets a window take focus when the foreground process allows it
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
    socket.write(b"show")
    socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def listen_for_other_instances(window, name: str = INSTANCE_NAME):
    """Bring `window` forward whenever another copy of the app is started."""
    from PySide6.QtCore import Qt
    from PySide6.QtNetwork import QLocalServer

    def bring_forward():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        window.setWindowState(
            (window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
        )
        window.show()
        window.raise_()
        window.activateWindow()

    QLocalServer.removeServer(name)  # clears a stale name left by a crash (no-op on Windows)
    server = QLocalServer(window)
    server.newConnection.connect(bring_forward)
    server.listen(name)
    return server


if __name__ == "__main__":
    if "--api" in sys.argv:
        sys.argv.remove("--api")
        from listingtracker.api import main as api_main
        api_main()
    else:
        main()
