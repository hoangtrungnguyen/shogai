"""`python -m shogai`: start the server, as the `shogai` command does (the macOS app starts it this way).

`python -m shogai import FOLDER` replaces the data folder with a copy of FOLDER after backing it up,
`python -m shogai copy FOLDER` copies it into a new folder and `python -m shogai backup` backs it up now
(shogai.datafolder), and `python -m shogai organize FOLDER NEW_FOLDER` sorts a folder of loose files into a new data
folder (shogai.organize); none of them starts the server.
"""

import os
import sys

if sys.argv[1:2] in (["import"], ["copy"], ["backup"], ["organize"], ["-h"], ["--help"]):
    from .datafolder import cli

    sys.exit(cli(sys.argv[1:]))

if os.environ.get("SHOGAI_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}:
    # The app's server holds its data folder's lock, so an import or a second copy of the app cannot write there at
    # the same time. Taken before the app below reads the folder.
    from .config import load_settings
    from .datafolder import DataFolderError, hold_lock

    try:
        _lock = hold_lock(load_settings().data_dir)
    except DataFolderError as exc:
        sys.exit(str(exc))

from .main import run

run()
