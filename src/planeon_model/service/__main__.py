"""python3 -B -m planeon_model.service, with PLANEON_SETTINGS_DIR naming the settings' folder."""

import os

from .app import main
from .lines import flush
from .settings import VARIABLE

if __name__ == "__main__":
    code = main(os.environ.get(VARIABLE))
    flush(2)
    os._exit(code)          # a hard end: no thread can hold the program back
