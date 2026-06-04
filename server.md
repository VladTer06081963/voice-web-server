# STT Server на Ubuntu VPS

## Архитектура

```
Mac / любой девайс
  ↓  записывает mic → WAV
  ↓  POST /transcribe (API key в заголовке)
Ubuntu VPS (24 GB RAM, CPU)
  ↓  faster-whisper → текст
  ↓  JSON ответ
Mac / любой девайс
  ↓  вставляет текст в курсор
```

## Стек сервера

- **faster-whisper** — Whisper на CPU, int8 квантизация
- **FastAPI + uvicorn** — HTTP API
- **systemd** — автозапуск
- Модель: `large-v3-turbo` (лучшее качество/скорость, ~1.6 GB RAM)

---

## 1. Установка на сервере

```bash
sudo apt update
sudo apt install python3 python3-pip python3-venv ffmpeg -y

mkdir ~/stt-server && cd ~/stt-server
python3 -m venv venv
source venv/bin/activate

pip install faster-whisper fastapi "uvicorn[standard]" python-multipart
```

---

## 2. Файл сервера — stt_server.py

Создать файл `~/stt-server/stt_server.py`:

```python
import os
import tempfile
from fastapi import FastAPI, UploadFile, File, Header, HTTPException
from faster_whisper import WhisperModel

API_KEY = os.environ.get("STT_API_KEY", "замени-на-свой-ключ")
MODEL_SIZE = "large-v3-turbo"

app = FastAPI()
model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")


@app.post("/transcribe")
async def transcribe(
    audio: UploadFile = File(...),
    x_api_key: str = Header(...),
):
    if x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(await audio.read())
        tmp = f.name

    try:
        segments, _ = model.transcribe(tmp, language="ru", beam_size=5)
        text = " ".join(s.text.strip() for s in segments)
    finally:
        os.unlink(tmp)

    return {"text": text}


@app.get("/health")
def health():
    return {"status": "ok"}
```

---

## 3. Systemd сервис

Создать файл `/etc/systemd/system/stt-server.service`:

```ini
[Unit]
Description=STT Server
After=network.target

[Service]
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/stt-server
Environment="STT_API_KEY=замени-на-свой-ключ"
ExecStart=/home/YOUR_USERNAME/stt-server/venv/bin/uvicorn stt_server:app --host 0.0.0.0 --port 8765
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Заменить `YOUR_USERNAME` на своё имя пользователя на сервере.

```bash
sudo systemctl daemon-reload
sudo systemctl enable stt-server
sudo systemctl start stt-server

# Проверить статус
sudo systemctl status stt-server
```

---

## 4. Файрвол

```bash
sudo ufw allow 8765/tcp
```

Или лучше — закрыть порт и использовать только через SSH-туннель (безопаснее, аудио не идёт открытым текстом):

```bash
# На Mac — пробросить порт через SSH
ssh -L 8765:localhost:8765 user@твой-vps-ip
# Тогда API доступен на localhost:8765, без открытого порта
```

---

## 5. Изменения в stt_daemon.py на Mac

Заменить функцию `transcribe()` и добавить конфиг:

```python
# Добавить в импорты
import urllib.request

# Конфиг сервера (вместо MODEL_REPO и MODEL_PATH)
STT_SERVER_URL = "http://localhost:8765/transcribe"  # или http://IP:8765/transcribe
STT_API_KEY = "замени-на-свой-ключ"

# Новая функция transcribe()
def transcribe(path):
    with open(path, "rb") as f:
        audio_data = f.read()

    boundary = "----boundary"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="audio"; filename="audio.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode() + audio_data + f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        STT_SERVER_URL,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-Api-Key": STT_API_KEY,
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        import json
        return json.loads(resp.read())["text"]
```

Также убрать или закомментировать `_resolve_model_path()` и `MODEL_PATH / MODEL_REPO` — они больше не нужны.

---

## 6. Перенос через FileZilla

Файлы для переноса на сервер:

| Локальный путь | Путь на сервере |
|---|---|
| (новый файл) | `~/stt-server/stt_server.py` |

Файлы с Mac **не нужны** — сервер использует свою модель и своё окружение.

Подключение в FileZilla:
- **Host:** sftp://твой-vps-ip
- **Port:** 22
- **Protocol:** SFTP

---

## 7. Первый запуск и проверка

```bash
# На сервере — первый запуск загрузит модель (~1.6 GB)
sudo systemctl start stt-server
sudo journalctl -u stt-server -f

# Проверить API (с любого устройства)
curl http://твой-vps-ip:8765/health
# → {"status":"ok"}

# Тест транскрипции
curl -X POST http://твой-vps-ip:8765/transcribe \
  -H "X-Api-Key: замени-на-свой-ключ" \
  -F "audio=@test.wav"
```

---

## Ожидаемая скорость

На CPU 24 GB RAM с `large-v3-turbo` + int8:
- 5 сек речи → ~3-5 сек транскрипции
- 15 сек речи → ~8-12 сек транскрипции

Если слишком медленно — заменить на `medium` (модель ~500 MB, скорость ×2-3).

---

## Другие устройства

Любой девайс с микрофоном может слать аудио на тот же endpoint. Нужен только HTTP клиент и API ключ. Под Android — например Tasker + HTTP запрос.
