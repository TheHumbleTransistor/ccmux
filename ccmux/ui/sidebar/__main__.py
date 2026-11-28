"""Allow running sidebar as a module: python -m ccmux.ui.sidebar"""

import atexit
import os
import signal
import sys

from ccmux.ui.sidebar.sidebar_app import DEMO_POLL_INTERVAL, SidebarApp
from ccmux.ui.sidebar.process_id import remove_pid_file, write_pid_file


def main() -> None:
    """Entry point: python -m ccmux.ui.sidebar"""
    # Ignore SIGUSR1 until the Textual event loop registers its async
    # handler in on_mount().  Without this, a SIGUSR1 arriving during
    # startup (e.g. from inner-session hooks triggered by pane splits)
    # kills the process with the default "User defined signal 1" action.
    signal.signal(signal.SIGUSR1, signal.SIG_IGN)

    if "--demo" in sys.argv:
        try:
            from tests.demo_sidebar import make_demo_provider
        except ImportError:
            print("Error: demo requires the tests package (not installed)", file=sys.stderr)
            sys.exit(1)

        provider = make_demo_provider()
        app = SidebarApp(
            snapshot_fn=provider,
            poll_interval=DEMO_POLL_INTERVAL,
            on_select=provider.select,
            cli_runner=provider.run_cli,
            workspace_dirs_fn=provider.workspace_dirs,
            tmux_pane=os.environ.get("TMUX_PANE"),
        )
        app.run()
        return

    # PID tracking
    write_pid_file()
    atexit.register(remove_pid_file)

    app = SidebarApp(persist_prefs=True, tmux_pane=os.environ.get("TMUX_PANE"))
    app.run()


if __name__ == "__main__":
    main()
