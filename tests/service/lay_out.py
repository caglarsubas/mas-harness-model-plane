"""lay_out.py NEW-FOLDER [callPort healthPort]: a folder for the program with the stand-in engine, for the working path without a model."""

import json
import secrets
import sys
from pathlib import Path

import support


def main(folder, call=8468, health=8469, key_file=None, tls=()):
    folder = Path(folder)
    folder.mkdir(mode=0o700)          # an old folder is never written into
    i = support.Installation.__new__(support.Installation)
    i.dir = folder.resolve()
    i.lay_out()
    i.mode("path")
    key = folder / "caller-key"
    if key_file:
        key.unlink()
        i.settings["callerKeyFile"] = str(Path(key_file).resolve())
    else:
        key.chmod(0o600)
        key.write_text(secrets.token_urlsafe(48) + "\n")
        key.chmod(0o400)
    if tls:
        i.settings.update(zip(("tlsCertificateFile", "tlsKeyFile"), (str(Path(f).resolve()) for f in tls), strict=True))
    (folder / "settings.json").write_text(json.dumps({**i.settings, "callPort": int(call), "healthPort": int(health)}, indent=1) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
