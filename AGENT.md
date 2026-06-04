# Задача для агента: установить STT сервер на Ubuntu

## Контекст

Это сервер для распознавания речи (Speech-to-Text). Пользователь нажимает хоткей на Mac или другом устройстве, записывается аудио, отправляется на этот сервер, возвращается текст. Сервер должен работать постоянно в фоне.

Подробная документация — в файле `server.md` рядом с этим файлом.

---

## Окружение сервера

- **OS:** Ubuntu (последняя LTS)
- **RAM:** 24 GB
- **CPU only** — GPU нет, всё на процессоре
- **Пользователь:** уточни у пользователя имя пользователя на сервере перед началом

---

## Способ установки: Docker (основной)

Используем Docker. Если у пользователя уже есть общий `docker-compose.yml` с другими сервисами — интегрировать туда через `compose-snippet.yml`. Если нет — запустить отдельно через `docker-compose.yml`.

### 1. Проверить окружение

```bash
docker --version        # нужен 20+
docker compose version  # нужен v2
df -h                   # нужно ~5 GB свободного места
```

Если Docker не установлен:
```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
newgrp docker
```

### 2. Перенести файлы на сервер

Через FileZilla (SFTP, порт 22) скопировать всю папку `Server/` в `~/stt/` на сервере.

Итоговая структура на сервере:
```
~/stt/
├── Dockerfile
├── docker-compose.yml
├── stt_server.py
├── requirements.txt
└── .env
```

### 3. Создать .env файл

Сгенерировать API ключ:
```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Создать файл `~/stt/.env`:
```bash
echo "STT_API_KEY=сгенерированный_ключ" > ~/stt/.env
```

Записать ключ — он понадобится для клиентов (Mac и других устройств).

### 4а. Отдельный запуск (если общего compose нет)

```bash
cd ~/stt
docker compose up -d --build
```

### 4б. Интеграция в общий docker-compose.yml

Если у пользователя уже есть `docker-compose.yml` с другими сервисами:

1. Открыть файл `compose-snippet.yml` — там готовый блок
2. Скопировать секцию `stt:` в `services:` общего compose
3. Скопировать `stt-model-cache:` в `volumes:` общего compose
4. Убедиться что `STT_API_KEY` есть в `.env` общего проекта
5. Пересобрать:
```bash
docker compose up -d --build stt
```

### 5. Проверить запуск

```bash
docker compose logs -f stt
```

При первом запуске скачается модель (~1.6 GB) — займёт несколько минут. Дождаться:
```
INFO:     Application startup complete.
```

### 6. Проверить API

```bash
curl http://localhost:8765/health
# Ожидаемый ответ: {"status":"ok"}
```

### 7. Открыть порт (опционально)

Если нужен доступ снаружи без SSH-туннеля:
```bash
sudo ufw allow 8765/tcp
```

Если клиенты подключаются через SSH-туннель — порт открывать не нужно.

---

## Финальный тест

```bash
python3 -c "
import wave, struct
with wave.open('/tmp/test.wav', 'w') as f:
    f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
    f.writeframes(struct.pack('<' + 'h' * 16000, *([0] * 16000)))
"

curl -X POST http://localhost:8765/transcribe \
  -H "X-Api-Key: ВАШ_API_КЛЮЧ" \
  -F "audio=@/tmp/test.wav"
# Ожидаемый ответ: {"text":""}
```

---

## Что сообщить пользователю по завершении

1. IP адрес сервера и порт (`8765`)
2. Сгенерированный API ключ
3. Команда для проверки с Mac:
   ```bash
   curl http://IP_СЕРВЕРА:8765/health
   ```
4. Как посмотреть логи: `docker compose logs stt`
5. Как перезапустить: `docker compose restart stt`

---

## Если что-то пошло не так

| Проблема | Что проверить |
|---|---|
| Контейнер не стартует | `docker compose logs stt` |
| Модель не скачивается | Проверить интернет и место: `df -h` |
| 401 Unauthorized | API ключ в `.env` не совпадает с заголовком |
| Медленно | Заменить `large-v3-turbo` на `medium` в `stt_server.py` |
| Порт занят | `sudo lsof -i :8765` — найти и остановить процесс |
| Нет места | Модель кэшируется в volume `stt-model-cache`, `docker volume ls` |
