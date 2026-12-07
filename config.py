"""Settings. Every value can be overridden with an environment variable (see .env.example)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR") or os.getenv("OFFICE_DATA_DIR") or str(BASE_DIR / "data"))   # all files the app writes go here
OUTPUT_DIR = DATA_DIR / "outputs"
JOBS_FILE = DATA_DIR / "jobs.json"
AGENT_MODELS_FILE = DATA_DIR / "agent_models.json"  # text model chosen for each agent
LESSONS_FILE = DATA_DIR / "lessons.json"            # what the team has learned from past work
PROPOSALS_FILE = DATA_DIR / "proposals.json"        # Developer's advice, waiting for approval

# ---- Text model -------------------------------------------------------------------------------------
# LLM_BACKEND=ollama  (default) talks to an Ollama server (OLLAMA_URL, model = LLM_MODEL / OLLAMA_MODEL).
# LLM_BACKEND=openai  talks to ANY OpenAI-compatible API (OpenAI, OpenRouter, Groq, Together, vLLM, LM Studio ...):
#                     LLM_BASE_URL (e.g. https://api.openai.com/v1), LLM_API_KEY, LLM_MODEL.
# No GPU is needed on this machine with the openai backend.
LLM_BACKEND = os.getenv("LLM_BACKEND", "ollama").strip().lower()
if LLM_BACKEND not in ("ollama", "openai"):
    LLM_BACKEND = "ollama"
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()                      # a secret: set it in the host's env, never in files
LLM_MODEL = (os.getenv("LLM_MODEL") or os.getenv("OLLAMA_MODEL")
             or ("gpt-4o-mini" if LLM_BACKEND == "openai" else "qwen3:8b")).strip()
OLLAMA_MODEL = LLM_MODEL            # name kept: the rest of the code calls the configured model this
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "120"))

# OpenAI-compatible fallbacks after the primary model hits 429/502/503/504, a timeout, or a connection error.
# Verified against GET https://openrouter.ai/api/v1/models on 2026-12-07 (ids ending in :free).
# Llama / Qwen / DeepSeek / Mistral free variants were not in the catalog that day.
# Defaults apply only when talking to OpenRouter and LLM_FALLBACK_MODELS is unset.
# Set LLM_FALLBACK_MODELS= (empty) to disable, or a comma-separated list of model ids.
DEFAULT_OPENROUTER_FALLBACK_MODELS = (
    "google/gemma-4-31b-it:free,"
    "nvidia/nemotron-3-ultra-550b-a55b:free,"
    "google/gemma-4-26b-a4b-it:free"
)


def _parse_model_list(value: str) -> list[str]:
    seen: list[str] = []
    for part in value.split(","):
        name = part.strip()
        if name and name not in seen:
            seen.append(name)
    return seen


if "LLM_FALLBACK_MODELS" in os.environ:
    LLM_FALLBACK_MODELS = _parse_model_list(os.environ.get("LLM_FALLBACK_MODELS") or "")
elif "openrouter.ai" in LLM_BASE_URL.lower():
    LLM_FALLBACK_MODELS = _parse_model_list(DEFAULT_OPENROUTER_FALLBACK_MODELS)
else:
    LLM_FALLBACK_MODELS = []

# Image model (ComfyUI, optional). IMAGE_GEN=off (default): the image feature is disabled and nothing calls ComfyUI.
IMAGE_GEN = os.getenv("IMAGE_GEN", "off").strip().lower() == "on"
COMFY_URL = os.getenv("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
COMFY_CKPT = os.getenv("COMFY_CKPT", "v1-5-pruned-emaonly-fp16.safetensors")
COMFY_STEPS = int(os.getenv("COMFY_STEPS", "20"))
COMFY_CFG = float(os.getenv("COMFY_CFG", "7.0"))
IMAGE_SIZE = int(os.getenv("IMAGE_SIZE", "512"))
COMFY_TIMEOUT = float(os.getenv("COMFY_TIMEOUT", "900"))

# Accounts (see auth.py / manage_users.py)
USERS_FILE = DATA_DIR / "users.json"              # users and salted password hashes
SECRET_FILE = DATA_DIR / "session_secret.key"     # signs the session cookie; generated on first start
SESSION_HOURS = float(os.getenv("SESSION_HOURS", "12"))
CHAT_MAX_TOKENS = int(os.getenv("CHAT_MAX_TOKENS", "1500"))  # cap on a chat answer's length (num_predict)

# Smart thinking + speed (see llm.py)
THINK_MODE = os.getenv("THINK_MODE", "auto").strip().lower()      # auto | on | off
if THINK_MODE not in ("auto", "on", "off"):
    THINK_MODE = "auto"
THINK_MAX_TOKENS = int(os.getenv("THINK_MAX_TOKENS", "3000"))      # total token budget when thinking is on
LLM_KEEP_ALIVE = os.getenv("LLM_KEEP_ALIVE", "30m")                # how long Ollama keeps the model in GPU memory
LLM_NUM_CTX = int(os.getenv("LLM_NUM_CTX", "8192"))                # context window (same for every call, so no reloads)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Safe web search (search queries only; see web_search.py). OFF by default: nothing goes out to the internet.
WEB_SEARCH = os.getenv("WEB_SEARCH", "off").strip().lower()     # on | off; off = nothing goes out to the internet
if WEB_SEARCH not in ("on", "off"):
    WEB_SEARCH = "off"  # a mistyped value must not turn the internet on
WEB_FETCH = os.getenv("WEB_FETCH", "off").strip().lower()       # on | off; one public page per answer
if WEB_FETCH not in ("on", "off"):
    WEB_FETCH = "off"
WEB_SEARCH_DAILY_LIMIT = int(os.getenv("WEB_SEARCH_DAILY_LIMIT", "50"))
SAFETY_KB = os.getenv("SAFETY_KB", "on").strip().lower()          # on | off; workplace-safety (จป.) knowledge in knowledge/*.md
if SAFETY_KB not in ("on", "off"):
    SAFETY_KB = "on"
ENVI_KB = os.getenv("ENVI_KB", "on").strip().lower()              # on | off; factory environment (สิ่งแวดล้อม/Envi) knowledge in knowledge/envi_*.md
if ENVI_KB not in ("on", "off"):
    ENVI_KB = "on"

# Team pipeline (see team.py): how much of each answer the team reads, and whether to run one fix round
TEAM_SECTION_CHARS = int(os.getenv("TEAM_SECTION_CHARS", "2500"))  # most characters kept from one agent's answer
TEAM_DRAFT_CHARS = int(os.getenv("TEAM_DRAFT_CHARS", "6000"))      # most characters in the draft the Reviewer and Manager read
TEAM_REVISE_ROUNDS = 0 if int(os.getenv("TEAM_REVISE_ROUNDS", "1")) <= 0 else 1  # 1 = one fix round after a REVISE verdict


# ---- Public-safety settings (see ratelimit.py and auth.py) -----------------------------------------------
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip().lower()   # admin account, created on start when that name is missing
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")                   # at least 8 characters; there is NO default password
EXTRA_USERS = [n.strip().lower() for n in os.getenv("EXTRA_USERS", "").split(",") if n.strip()]
# non-admin accounts recreated on start when missing (e.g. EXTRA_USERS=safety). Password: USER_PASSWORD_<NAME>


def extra_user_password_var(name: str) -> str:
    """Env var that holds the password for an EXTRA_USERS name, e.g. safety -> USER_PASSWORD_SAFETY.

    '.' and '-' in the username are replaced with '_' after uppercasing.
    """
    return "USER_PASSWORD_" + name.strip().upper().replace(".", "_").replace("-", "_")

COOKIE_SECURE = os.getenv("COOKIE_SECURE", "auto").strip().lower()  # auto (https only) | on | off
if COOKIE_SECURE not in ("auto", "on", "off"):
    COOKIE_SECURE = "auto"
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "300"))       # all requests from one IP
CHAT_RATE_PER_MIN = int(os.getenv("CHAT_RATE_PER_MIN", "20"))          # chat messages / job starts from one IP
LOGIN_RATE_PER_MIN = int(os.getenv("LOGIN_RATE_PER_MIN", "10"))        # login attempts from one IP
DAILY_MESSAGE_LIMIT = int(os.getenv("DAILY_MESSAGE_LIMIT", "200"))     # chat messages per user per day (cost control); 0 = no limit
MAX_UPLOAD_MB = max(1, int(os.getenv("MAX_UPLOAD_MB", "10")))          # one uploaded file
MAX_BODY_KB = max(16, int(os.getenv("MAX_BODY_KB", "256")))            # any other request body
SIGNUP = os.getenv("SIGNUP", "off").strip().lower() == "on"            # open sign-up page; OFF = accounts made by the admin only
