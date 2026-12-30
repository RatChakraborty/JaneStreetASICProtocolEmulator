"""Writing the files that a run needs to continue."""
import os
import threading


def replace(path, text):
    """Write text so that path always holds either the old or the new version, also when the process dies or the disk is full."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
