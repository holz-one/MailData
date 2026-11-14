#!/usr/bin/env uv run
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "beautifulsoup4>=4.12.0",
#     "duckdb>=2.0.0",
#     "flask>=3.1.0",
#     "pandas>=2.2.3",
#     "python-dotenv>=1.0.0",
#     "requests>=2.32.0",
#     "scikit-learn>=1.6.0",
# ]
# ///

import os
import signal
import sys
import atexit
from maildata import create_app
from maildata.config import FLASK_HOST, FLASK_PORT, FLASK_DEBUG


def suppress_nanobind_shutdown_noise():
    """Silences nanobind C++ debug leak warnings that occur during interpreter shutdown/reloads."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        os.close(devnull)
    except Exception:
        pass


atexit.register(suppress_nanobind_shutdown_noise)


def handle_exit(signum=None, frame=None):
    """Gracefully shuts down the web server process."""
    print("\nShutting down MailData web interface...")
    suppress_nanobind_shutdown_noise()
    os._exit(0)


app = create_app()

def main():
    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    print("=" * 60)
    print("  MailData • DuckDB Vector Search & Archival Intelligence")
    print(f"  Web Interface running at: http://{FLASK_HOST}:{FLASK_PORT}")
    print("=" * 60)

    try:
        app.run(host=FLASK_HOST, port=FLASK_PORT, debug=FLASK_DEBUG)
    except KeyboardInterrupt:
        handle_exit()


if __name__ == "__main__":
    main()
