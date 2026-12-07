"""Client for ComfyUI's HTTP API (SD 1.5 text-to-image)."""
from __future__ import annotations

import asyncio
import random
import uuid
from pathlib import Path
from typing import Any

import httpx

from config import (COMFY_CFG, COMFY_CKPT, COMFY_STEPS, COMFY_TIMEOUT,
                    COMFY_URL, IMAGE_GEN, IMAGE_SIZE, OUTPUT_DIR)


def build_workflow(positive: str, negative: str, seed: int) -> dict[str, Any]:
    """Standard txt2img graph in ComfyUI's API format."""
    return {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": COMFY_STEPS, "cfg": COMFY_CFG,
            "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
            "latent_image": ["5", 0]}},
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": COMFY_CKPT}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {
            "width": IMAGE_SIZE, "height": IMAGE_SIZE, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": positive, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {
            "filename_prefix": "dos_ai", "images": ["8", 0]}},
    }


async def health() -> dict[str, Any]:
    if not IMAGE_GEN:
        return {"ok": False, "ckpt": COMFY_CKPT, "error": "ปิดใช้งานการสร้างภาพ (IMAGE_GEN=off)", "disabled": True}
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.get(f"{COMFY_URL}/system_stats")
            resp.raise_for_status()
    except Exception as exc:
        return {"ok": False, "ckpt": COMFY_CKPT, "error": f"เชื่อมต่อ ComfyUI ไม่ได้: {exc}"}
    return {"ok": True, "ckpt": COMFY_CKPT, "error": None}


async def generate(positive: str, negative: str) -> Path:
    """Queue one image, wait for it to finish, save it into OUTPUT_DIR."""
    if not IMAGE_GEN:
        raise RuntimeError("ปิดใช้งานการสร้างภาพ (IMAGE_GEN=off)")
    workflow = build_workflow(positive, negative, random.randint(1, 2**31 - 1))
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{COMFY_URL}/prompt",
                                 json={"prompt": workflow, "client_id": uuid.uuid4().hex})
        if resp.status_code != 200:
            raise RuntimeError(f"ComfyUI ไม่รับงาน ({resp.status_code}): {resp.text[:300]}")
        prompt_id = resp.json()["prompt_id"]

        loop = asyncio.get_running_loop()
        deadline = loop.time() + COMFY_TIMEOUT
        while loop.time() < deadline:
            await asyncio.sleep(1.0)
            history = (await client.get(f"{COMFY_URL}/history/{prompt_id}")).json()
            entry = history.get(prompt_id)
            if not entry:
                continue  # still in the queue or running
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI ผิดพลาด: {str(status.get('messages'))[:300]}")
            for node in entry.get("outputs", {}).values():
                for img in node.get("images", []):
                    view = await client.get(f"{COMFY_URL}/view", params={
                        "filename": img["filename"],
                        "subfolder": img.get("subfolder", ""),
                        "type": img.get("type", "output"),
                    })
                    view.raise_for_status()
                    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                    dest = OUTPUT_DIR / f"{prompt_id[:8]}_{Path(img['filename']).name}"
                    dest.write_bytes(view.content)
                    return dest
            raise RuntimeError("ComfyUI ทำงานเสร็จแต่ไม่พบรูปผลลัพธ์")
    raise TimeoutError("ComfyUI ใช้เวลานานเกินกำหนด")
