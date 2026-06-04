#!/usr/bin/env python3
"""
WebSocket голосовой сервер — HTTP + WS на одном порту 8443.
https://192.168.50.250:8443  — веб-интерфейс
wss://192.168.50.250:8443    — WebSocket
"""

import asyncio
import base64
import json
import os
import ssl
import threading
import urllib.request
from http import HTTPStatus
from pathlib import Path

import websockets
from websockets.http11 import Request, Response, Headers

# ── Config ────────────────────────────────────────────────────────────────────
VOICEBOX_URL        = "http://127.0.0.1:17493"
VOICEBOX_PROFILE_ID = "c5984ef4-a2a9-4fe3-88e9-9e375bb24ee1"
TTS_LANGUAGE        = "ru"

LLM_ORDER = ["local", "mistral", "claude"]
LLM_CONFIG = {
    "local": {
        "label": "Local",
        "base_url": "http://localhost:11434/v1",
        "api_key": "ollama",
        "model": "gemma:latest",
    },
    "mistral": {
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "api_key": os.environ.get("MISTRAL_API_KEY", ""),
        "model": "mistral-small-latest",
    },
    "claude": {
        "label": "Claude",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": os.environ.get("OPENROUTER_API_KEY", ""),
        "model": "anthropic/claude-sonnet-4-5",
    },
}
SYSTEM_PROMPT = (
    "Отвечай коротко — максимум 3-4 предложения. "
    "Только обычный текст, без markdown. "
    "Язык ответа — тот же, что и язык вопроса."
)

PORT      = 8443
CERT_FILE = Path(__file__).parent / "cert.pem"
KEY_FILE  = Path(__file__).parent / "key.pem"
HTML_FILE = Path(__file__).parent / "index.html"

llm_mode = LLM_ORDER[0]


# ── SSL ───────────────────────────────────────────────────────────────────────
def make_ssl():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_FILE, KEY_FILE)
    return ctx


# ── Voicebox STT ──────────────────────────────────────────────────────────────
def transcribe_bytes(audio_bytes: bytes, mime: str = "audio/webm") -> str:
    boundary = "VDBound9f2a"
    ext = "webm" if "webm" in mime else "wav"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nru\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"audio.{ext}\"\r\nContent-Type: {mime}\r\n\r\n"
    ).encode() + audio_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{VOICEBOX_URL}/transcribe",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read()).get("text", "").strip()


# ── Voicebox TTS ──────────────────────────────────────────────────────────────
def tts_bytes(text: str) -> bytes:
    body = json.dumps({
        "profile_id": VOICEBOX_PROFILE_ID,
        "text": text,
        "language": TTS_LANGUAGE,
    }).encode()
    req = urllib.request.Request(
        f"{VOICEBOX_URL}/generate/stream",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


# ── LLM стриминг ──────────────────────────────────────────────────────────────
def stream_llm(text: str, on_chunk):
    cfg = LLM_CONFIG[llm_mode]
    body = json.dumps({
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": 512,
        "stream": True,
    }).encode()
    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    full = ""
    with urllib.request.urlopen(req, timeout=120) as resp:
        for raw in resp:
            line = raw.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                delta = json.loads(payload)["choices"][0]["delta"].get("content", "")
                if delta:
                    full += delta
                    on_chunk(delta)
            except Exception:
                pass
    return full


# ── HTTP handler (для не-WS запросов) ────────────────────────────────────────
async def process_request(connection, request: Request):
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None  # передать WebSocket handler
    body = HTML_FILE.read_bytes()
    return Response(
        status_code=200,
        reason_phrase="OK",
        headers=Headers([
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(body))),
        ]),
        body=body,
    )


# ── WebSocket handler ─────────────────────────────────────────────────────────
async def handle(websocket):
    global llm_mode
    loop = asyncio.get_event_loop()

    async def send(obj):
        await websocket.send(json.dumps(obj))

    await send({"type": "llm_mode", "mode": llm_mode, "label": LLM_CONFIG[llm_mode]["label"]})

    async for raw in websocket:
        try:
            msg = json.loads(raw)
        except Exception:
            continue

        mtype = msg.get("type")

        if mtype == "switch_llm":
            idx = (LLM_ORDER.index(llm_mode) + 1) % len(LLM_ORDER)
            llm_mode = LLM_ORDER[idx]
            cfg = LLM_CONFIG[llm_mode]
            await send({"type": "llm_mode", "mode": llm_mode,
                        "label": cfg["label"], "model": cfg["model"]})

        elif mtype == "audio":
            await send({"type": "status", "text": "Транскрибирую…"})
            audio_bytes = base64.b64decode(msg.get("data", ""))
            mime = msg.get("mime", "audio/webm")
            try:
                text = await loop.run_in_executor(
                    None, lambda: transcribe_bytes(audio_bytes, mime)
                )
                await send({"type": "transcription", "text": text})
            except Exception as e:
                await send({"type": "error", "text": str(e)})

        elif mtype == "ask":
            text = msg.get("text", "").strip()
            if not text:
                continue
            await send({"type": "status", "text": f"Думает {LLM_CONFIG[llm_mode]['label']}…"})

            queue = asyncio.Queue()

            def producer():
                try:
                    full = stream_llm(text, lambda c: asyncio.run_coroutine_threadsafe(
                        queue.put(("chunk", c)), loop).result())
                    asyncio.run_coroutine_threadsafe(queue.put(("done", full)), loop).result()
                except Exception as e:
                    asyncio.run_coroutine_threadsafe(queue.put(("error", str(e))), loop).result()

            threading.Thread(target=producer, daemon=True).start()

            full_response = ""
            while True:
                kind, data = await queue.get()
                if kind == "chunk":
                    await send({"type": "llm_chunk", "text": data})
                elif kind == "done":
                    full_response = data
                    await send({"type": "llm_done"})
                    break
                elif kind == "error":
                    await send({"type": "error", "text": data})
                    break

            if full_response:
                await send({"type": "status", "text": "Озвучиваю…"})
                try:
                    audio = await loop.run_in_executor(None, lambda: tts_bytes(full_response))
                    await send({
                        "type": "tts_audio",
                        "data": base64.b64encode(audio).decode(),
                        "mime": "audio/wav",
                    })
                except Exception as e:
                    await send({"type": "error", "text": f"TTS: {e}"})

        elif mtype == "tts":
            text = msg.get("text", "").strip()
            if not text:
                continue
            await send({"type": "status", "text": "Озвучиваю…"})
            try:
                audio = await loop.run_in_executor(None, lambda: tts_bytes(text))
                await send({
                    "type": "tts_audio",
                    "data": base64.b64encode(audio).decode(),
                    "mime": "audio/wav",
                })
            except Exception as e:
                await send({"type": "error", "text": str(e)})


# ── Запуск ────────────────────────────────────────────────────────────────────
async def main():
    print(f"Сервер: http://192.168.50.250:{PORT}")
    async with websockets.serve(
        handle, "0.0.0.0", PORT,
        process_request=process_request,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
