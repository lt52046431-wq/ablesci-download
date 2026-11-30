import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile


PORT = 18764
TITLE = "科研通文献下载 Skill API"
local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
STATE_DIR = Path(
    os.environ.get("ABLESCI_SKILL_STATE_DIR") or local_data / "AbleSciHelper" / "ablesci-download"
).expanduser().resolve()


def local_api_key():
    key_path = STATE_DIR / "local-api.key"
    if not key_path.exists():
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=STATE_DIR, delete=False) as temporary:
            temporary.write(secrets.token_urlsafe(32).encode("ascii"))
        pending = Path(temporary.name)
        try:
            os.link(pending, key_path)
        except FileExistsError:
            pass
        finally:
            pending.unlink()
    return key_path.read_text(encoding="ascii").strip()
