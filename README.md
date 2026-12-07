# Dos AI (public edition)

แชตผู้ช่วย AI ภาษาไทย/อังกฤษ ที่ล็อกอินก่อนใช้ รองรับแนบไฟล์ (Word / Excel / PDF / ข้อความ) และคิวโมเดล
A login-protected Thai/English AI chat assistant with file attachments and a fair model queue.

---

## เริ่มใช้งานเร็ว (ไทย)

1. ตั้งค่า (ดู `.env.example`): อย่างน้อย `ADMIN_USERNAME`, `ADMIN_PASSWORD` (8 ตัวขึ้นไป — **ไม่มีรหัสผ่านเริ่มต้น**)
   และโมเดล: `LLM_BACKEND=openai` + `LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODEL` (ไม่ต้องมี GPU)
   หรือ `LLM_BACKEND=ollama` + `OLLAMA_URL`
2. รัน: `pip install -r requirements.txt && ./run.sh` แล้วเปิด `http://localhost:8000`
3. หรือรันด้วย Docker: `docker build -t dos-ai . && docker run -p 8000:8000 -v dosdata:/data --env-file .env dos-ai`
4. เพิ่มผู้ใช้: `python manage_users.py add ชื่อ` (หรือตั้ง `SIGNUP=on` ให้สมัครเองที่ `/signup` — ปิดเป็นค่าเริ่มต้น) หรือตั้ง `EXTRA_USERS=safety` และ `USER_PASSWORD_SAFETY` เพื่อให้ระบบสร้างบัญชีทั่วไปใหม่เองทุกครั้งที่ยังไม่มี (เหมาะกับโฮสต์ที่ล้างข้อมูลตอนรีสตาร์ต)

## Quick start (English)

1. Set the environment (see `.env.example`): `ADMIN_USERNAME` + `ADMIN_PASSWORD` (min 8 chars, **no default password**)
   and a model: `LLM_BACKEND=openai` with `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (any OpenAI-compatible API, no GPU),
   or `LLM_BACKEND=ollama` with `OLLAMA_URL`.
2. Run: `pip install -r requirements.txt && ./run.sh`, open `http://localhost:8000`.
3. Docker: `docker build -t dos-ai . && docker run -p 8000:8000 -v dosdata:/data --env-file .env dos-ai`.
4. More users: `python manage_users.py add NAME`, or `SIGNUP=on` for a public `/signup` page (off by default), or `EXTRA_USERS=safety` plus `USER_PASSWORD_SAFETY` to recreate a non-admin account on every start when it is missing (useful when the host wipes `DATA_DIR` on restart).

## Deploy (Render / Railway / Fly.io / Hugging Face Spaces / VPS)

- Any host that builds a `Dockerfile` works. Set the variables from `.env.example` in the host's **Environment** page;
  put `ADMIN_PASSWORD` and `LLM_API_KEY` there as secrets, never in files.
- The host provides HTTPS. Keep `TRUST_PROXY=1` (default) behind a proxy so rate limits see the real client IP;
  set `TRUST_PROXY=0` if the app is exposed directly with no proxy.
- Port: the app listens on `$PORT` (default 8000). Hugging Face Docker Spaces: set `PORT=7860` (and `app_port: 7860` in the Space README).
- Storage: users, chats and uploads live in `DATA_DIR` (`/data` in Docker). Free tiers wipe it on restart; mount a volume to keep it.
- Run **one** worker (the default): the model queue, rate limits and chat files are per process.
- `render.yaml` and `Procfile` are included as starting points.

## What is configurable

| Area | Variables |
|---|---|
| Text model | `LLM_BACKEND` (`ollama` / `openai`), `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_FALLBACK_MODELS`, `OLLAMA_URL`, `LLM_TIMEOUT` |
| Admin / accounts | `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `EXTRA_USERS`, `USER_PASSWORD_<NAME>`, `SIGNUP` (off), `MAX_USERS` |
| Limits | `RATE_LIMIT_PER_MIN`, `CHAT_RATE_PER_MIN`, `LOGIN_RATE_PER_MIN`, `DAILY_MESSAGE_LIMIT`, `MAX_UPLOAD_MB`, `MAX_BODY_KB` |
| Optional features | `IMAGE_GEN` (off; needs ComfyUI), `WEB_SEARCH` / `WEB_FETCH` (off), `SAFETY_KB` (on), `ENVI_KB` (on), OCR for scanned PDFs/photos (off: no OCR module is shipped) |
| Cookies / proxy | `COOKIE_SECURE` (`auto`), `TRUST_PROXY` |
| Storage | `DATA_DIR`, `PORT` |

## Model retry and fallback (OpenAI-compatible backend)

If the configured model returns HTTP 429, 502, 503 or 504, or the request times out or fails to connect, Dos AI retries that model 1–2 times with a short backoff (honors `Retry-After`, waits at most 8 seconds). It then tries each model in `LLM_FALLBACK_MODELS` (comma-separated ids), in order. Streaming only switches models before any answer tokens have been sent. If every model fails, the chat shows a short Thai message; provider JSON stays in the server log.

When `LLM_BASE_URL` points at OpenRouter and `LLM_FALLBACK_MODELS` is unset, the default list is `google/gemma-4-31b-it:free`, `nvidia/nemotron-3-ultra-550b-a55b:free`, `google/gemma-4-26b-a4b-it:free` (verified on OpenRouter's public `/models` list on 2026-12-07; Llama / Qwen / DeepSeek / Mistral free variants were not listed that day). Set `LLM_FALLBACK_MODELS=` (empty) to turn fallbacks off, or list your own ids. No new variable is required on Render when already using OpenRouter.

## Workplace-safety (จป.) knowledge

- `knowledge/*.md` holds Thai workplace-safety law summaries (OSH Act 2554, จป. decree 2565, key กฎกระทรวง, 2565–2569 changes) with sources and years. Public official-law facts only: never add company or employee data (the repo is public).
- `safety_kb.py` finds the best sections with character n-gram scoring (no extra package, no external API) and adds them to the prompt. `SAFETY_KB=off` turns it off.
- With `WEB_SEARCH=on`, safety/law questions about what is new (กฎหมาย, ใหม่, ล่าสุด, ประกาศ ...) also search the web, Thai government sites first (labour.go.th, ratchakitcha.soc.go.th). The same privacy screen runs first.
- Factory-environment (สิ่งแวดล้อม / Envi) knowledge: `knowledge/envi_th_*.md` (NEQA/EIA, Factory Act, environmental personnel, industrial waste 2566 + e-manifest + waste codes, effluent/air/noise standards, รว.1–3 reports, hazardous substances, PRTR, climate/carbon, ISO 14001, 2566–2569 changes; unverified items are marked "(ยังไม่ยืนยัน)"). `safety_kb.py` serves both: a question is routed to the safety and/or environment files it is about, so the two do not mix and IT questions get nothing. `ENVI_KB=off` turns off the environment part only; `SAFETY_KB` is independent and unchanged.
- With `WEB_SEARCH=on`, environment-law questions about what is new also search diw.go.th, pcd.go.th, onep.go.th and ratchakitcha.soc.go.th first (same privacy screen and link guard; official links inside the knowledge sections are allowed).
- To update the knowledge: edit the `.md` files (one `## section` per topic, a `แหล่ง:` line with source + year), commit, and Render redeploys. Tests: `python tests/safety_kb_test.py`, `python tests/envi_kb_test.py`.

## Public-safety notes

- No built-in account or password; the admin comes from the environment (when that account is missing) or `manage_users.py`. Extra non-admin accounts listed in `EXTRA_USERS` are created the same way when missing (password in `USER_PASSWORD_<NAME>`, at least 8 characters).
- Passwords are salted PBKDF2 hashes; sessions are signed HttpOnly cookies (Secure on https); failed logins are throttled per IP and per name.
- Per-IP rate limits, request-size and upload-size limits, security headers, no public API docs, and a per-user daily message cap
  (`DAILY_MESSAGE_LIMIT`) so a public site cannot run up your API bill without bound.
- Ordinary users can only chat with the assistant (and attach files). The `/team` page, team jobs and generated outputs are admin only.
- Web search and link reading are off by default; when turned on, queries are screened for personal data and links to private networks are refused.
- The app reads only files users upload into `DATA_DIR`; there is no feature that reads other paths on the server.

## Not included in this edition

Company-internal modules (knowledge bases, form drafting, Excel-from-chat cards, the tool-using agent mode, OCR/vision)
are not part of the public edition.

## Tests

`python tests/smoke_test.py` starts a fake OpenAI-compatible LLM and the app, then checks login, a chat round trip, the limits.
`python tests/ollama_backend_test.py` checks the Ollama backend against a fake Ollama.
`python tests/extra_users_test.py` checks that `EXTRA_USERS` accounts are created, skipped when the password is too short, and left alone if they already exist.
`python tests/llm_fallback_test.py` checks that a 429 (and similar failures) retries the same model, then falls back, and that exhaustion shows a friendly Thai message with no provider JSON.
