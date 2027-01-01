"""path_start.py RUN-FOLDER KEY-FILE [callPort healthPort [certificate key]]: lays out the stand-in in the run folder, then becomes the model service.

Is RUN-FOLDER/model-service there already, it starts on it as it lies: settings, mode and record stay, and the key and the ports named now do not count.
"""

import os
import sys
from pathlib import Path

import lay_out
import support


def main(run, key_file, call=8468, health=8469, *tls):
    folder = Path(run) / "model-service"
    if not folder.exists():
        lay_out.main(folder, call, health, key_file, tls)
    env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
    os.execve(sys.executable, [sys.executable, "-B", "-m", "planeon_model.service"],
              {**env, "PYTHONPATH": str(support.SRC), "PLANEON_SETTINGS_DIR": str(folder)})


if __name__ == "__main__":
    main(*sys.argv[1:])
