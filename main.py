"""FastAPI server: serves the office page and the job API.

Run:  ./run.sh   (or: uvicorn main:app --host 0.0.0.0 --port 8000 --proxy-headers)
"""
from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import comfy
import auth
import llm
import team
from chat_api import router as chat_router  # chat page API (added)
from config import BASE_DIR, IMAGE_GEN, LLM_BACKEND, OLLAMA_MODEL, OUTPUT_DIR
from guard import redact
from ratelimit import Guard
from store import AGENTS, store

STATIC_DIR = BASE_DIR / "static"


class ModelIn(BaseModel):
    model: str = Field(default="", max_length=100)  # "" = use the default model


class JobIn(BaseModel):
    kind: str = Field(pattern="^(image|assign)$")
    prompt: str = Field(min_length=1, max_length=4000)


class RatingIn(BaseModel):
    rating: str = Field(pattern="^(up|down)$")
    note: str = Field(default="", max_length=300)  # what to change, when 👎


class ProposalIn(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")


app = FastAPI(title="Dos AI", docs_url=None, redoc_url=None, openapi_url=None)  # no public API docs
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")
app.include_router(chat_router)  # chat page API (added)
auth.install(app)  # login gate for every route, including /team, /outputs and /static
app.add_middleware(Guard)  # added last = outermost: rate limits, size limits and security headers run first


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "solo.html")


@app.get("/team")
async def team_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict:
    llm_status, image_status = await asyncio.gather(llm.health(), comfy.health())
    return {"llm": llm_status, "image": image_status}


@app.get("/api/state")
async def state() -> dict:
    return store.snapshot()


@app.get("/api/models")
async def models() -> dict:
    try:
        names = await llm.list_models()
    except Exception as exc:  # shown in the UI instead of crashing
        return {"models": [], "default": OLLAMA_MODEL, "error": f"เชื่อมต่อโมเดลไม่ได้: {type(exc).__name__}"}
    return {"models": names, "default": OLLAMA_MODEL, "error": None}


@app.put("/api/agents/{agent_id}/model")
async def set_agent_model(agent_id: str, body: ModelIn) -> dict:
    if agent_id not in {a["id"] for a in AGENTS}:
        raise HTTPException(404, "ไม่พบ agent นี้")
    model = body.model.strip()
    if model:
        try:
            names = await llm.list_models()
        except Exception as exc:
            raise HTTPException(503, "เชื่อมต่อโมเดลไม่ได้")
        if model not in names:
            raise HTTPException(400, f"ไม่พบโมเดล {model} ในระบบโมเดลที่ตั้งไว้")
    store.set_agent_model(agent_id, model)
    return {"agent": agent_id, "model": store.model_for(agent_id)}


@app.post("/api/jobs", status_code=201)
async def create_job(body: JobIn) -> dict:
    if body.kind == "image" and not IMAGE_GEN:
        raise HTTPException(400, "ปิดใช้งานการสร้างภาพในระบบนี้")
    prompt, found = redact(body.prompt.strip())  # personal data is never saved
    if found:
        hidden = ", ".join(f"{kind} {n} รายการ" for kind, n in found.items())
        store.event("security", "ซ่อนข้อมูลส่วนตัวในโจทย์", hidden, kind="info")
    job = store.create_job(body.kind, prompt)
    team.submit(job["id"])
    return job


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict:
    job = store.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "ไม่พบงานนี้")
    return job


@app.get("/api/jobs/{job_id}/txt")
async def job_txt(job_id: str) -> PlainTextResponse:
    job = store.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "ไม่พบงานนี้")
    body = job["result"] or job["error"] or ""
    text = f"โจทย์: {job['prompt']}\n\n{body}"
    return PlainTextResponse(
        "﻿" + text,  # BOM so Windows Notepad shows Thai correctly
        headers={"Content-Disposition": f'attachment; filename="job-{job_id}.txt"'},
        media_type="text/plain; charset=utf-8",
    )


@app.post("/api/jobs/{job_id}/rating")
async def rate_job(job_id: str, body: RatingIn) -> dict:
    job = store.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "ไม่พบงานนี้")
    if job["status"] != "done":
        raise HTTPException(409, "ให้คะแนนได้หลังงานเสร็จแล้วเท่านั้น")
    store.rate_job(job_id, body.rating, body.note)
    return store.jobs[job_id]


@app.delete("/api/lessons/{lesson_id}")
async def delete_lesson(lesson_id: str) -> dict:
    if not store.delete_lesson(lesson_id):
        raise HTTPException(404, "ไม่พบบทเรียนนี้")
    return {"ok": True}


@app.post("/api/review", status_code=202)
async def start_review() -> dict:
    if store.review["status"] in ("queued", "running"):
        return store.review  # already on its way
    if not store.lessons:
        raise HTTPException(400, "ยังไม่มีบทเรียนให้ทบทวน")
    team.start_review()
    return store.review


@app.put("/api/proposals/{proposal_id}")
async def decide_proposal(proposal_id: str, body: ProposalIn) -> dict:
    item = store.decide_proposal(proposal_id, body.status)
    if item is None:
        raise HTTPException(404, "ไม่พบข้อเสนอนี้")
    return item


@app.delete("/api/proposals/{proposal_id}")
async def delete_proposal(proposal_id: str) -> dict:
    if not store.delete_proposal(proposal_id):
        raise HTTPException(404, "ไม่พบข้อเสนอนี้")
    return {"ok": True}
