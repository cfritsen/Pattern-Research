import os
import threading
import webview
from gui_server import app

HOST, PORT = "127.0.0.1", 5151


def start_server():
    from patternlab import scheduler
    scheduler.start_background()               # the daily price update; runs for as long as this program does
    # use_reloader=False is already required here -- the reloader spawns a
    # second process, which would break both the in-memory job-runner state
    # (jobs.py) and this single-process launch model entirely.
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)


def main():
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()

    webview.create_window("Pattern Research", f"http://{HOST}:{PORT}", width=1800, height=900)
    # Debug (right-click Inspect) is OFF unless PATTERNLAB_DEBUG=1 is set, for development only.
    webview.start(debug=os.environ.get("PATTERNLAB_DEBUG") == "1")


if __name__ == "__main__":
    main()
