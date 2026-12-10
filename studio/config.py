import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_env():
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                name, value = stripped.split("=", 1)
                os.environ.setdefault(name.strip(), value.strip().strip("'\""))


load_env()
DATA = Path(os.environ.get("STUDIO_DATA", ROOT / "data")).expanduser().resolve()
DATA.mkdir(parents=True, exist_ok=True)
MEDIA = DATA / "media"
MEDIA.mkdir(exist_ok=True)
FPS = 25
RATE = 48000
SCENES = ("auto", "demo", "event", "interview", "vlog")
MAX_FRAMES = 60 * FPS
DB_URL = os.getenv("DATABASE_URL", "")
MAX_FILE = int(os.getenv("MAX_UPLOAD_MB", "512")) * 1024 * 1024
BASE_URL = os.getenv("MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
API_KEY = os.getenv("MODEL_API_KEY", "")
CHAT_MODEL = os.getenv("CHAT_MODEL", "")
VISION_MODEL = os.getenv("VISION_MODEL", "")
ASR_MODEL = os.getenv("ASR_MODEL", "")
LOCAL_ASR = os.getenv("LOCAL_ASR_MODEL", "")

