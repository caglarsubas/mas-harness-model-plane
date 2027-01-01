"""Keeps the engine as its child and ends it when its own standard input ends, so no engine outlives the service, not even a killed one."""

import os
import subprocess
import sys
import threading


def main():
    engine = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)

    def wait_for_the_end():
        while os.read(0, 1024):
            pass
        engine.terminate()
        try:
            engine.wait(5)
        except subprocess.TimeoutExpired:
            engine.kill()

    threading.Thread(target=wait_for_the_end, daemon=True).start()
    code = engine.wait()
    os._exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
