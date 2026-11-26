import re
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import ConfigError

DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)


def local_path(path: Path) -> None:
    if str(path).startswith(("//", "\\")) or (path.drive and not path.root):
        raise ConfigError("use a local filesystem path")
    for part in path.parts[1 if path.anchor else 0 :]:
        if (
            DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
            or part.endswith((" ", "."))
            and part not in (".", "..")
            or any(char in '<>:"|?*\\' or ord(char) < 32 for char in part)
        ):
            raise ConfigError("invalid or reserved filesystem path")


def read_file(path: Path, limit: int) -> bytes:
    local_path(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ConfigError("input must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ConfigError("input exceeds its size limit")
    return raw


def write_file(path: Path, text: str, *, replace: bool) -> None:
    local_path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ConfigError("destination must be a regular file")
    temp = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temp = Path(stream.name)
            stream.write(text)
        if replace:
            temp.replace(path)
        else:
            # Publish a completed file only if the destination is still unoccupied.
            path.hardlink_to(temp)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
