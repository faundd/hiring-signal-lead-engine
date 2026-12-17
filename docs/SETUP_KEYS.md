# Ключи и аккаунты: что нужно сделать тебе (~30–40 минут)

Все ключи вписывай в файл `.env` в корне проекта (скопируй `.env.example` → `.env`).
**Не присылай ключи в чат**: я прочитаю их из `.env` сам, когда буду подключать n8n.
`.env` уже в `.gitignore`, на GitHub он не попадёт.

## 1. Adzuna (вакансии в США), бесплатно
1. https://developer.adzuna.com → **Register**.
2. После входа: **Dashboard → API Access Details**.
3. В `.env`: `ADZUNA_APP_ID=...` и `ADZUNA_APP_KEY=...`

## 2. Gemini, ключ у тебя уже есть
- В `.env`: `GEMINI_API_KEY=...`
- Если ключ где-то потерялся: https://aistudio.google.com/apikey

## 3. Airtable (CRM), бесплатно
1. Зарегистрируйся на https://airtable.com.
2. Создай **пустую** базу (Create → Start from scratch) с названием `Lead Engine`.
   Таблицы и поля я создам сам через API.
3. Base ID — это часть ссылки на базу, которая начинается с `app...`
   (например, `https://airtable.com/appXXXXXXXX/...`). В `.env`: `AIRTABLE_BASE_ID=app...`
4. Токен: https://airtable.com/create/tokens → **Create token**
   - Scopes: `data.records:read`, `data.records:write`, `schema.bases:read`, `schema.bases:write`
   - Access: выбери базу `Lead Engine`
   - В `.env`: `AIRTABLE_TOKEN=pat...`

## 4. Telegram-бот
1. В Telegram открой **@BotFather** → `/newbot` → придумай имя → получишь токен.
   В `.env`: `TELEGRAM_BOT_TOKEN=...`
2. Создай **две группы**: `Lead Engine · Senior` и `Lead Engine · Junior`.
   Добавь в обе группы бота и напиши в каждой любое сообщение.
3. Chat ID групп я узнаю сам через бота, поле в `.env` можешь оставить пустым.

## 5. Ключ API для n8n (чтобы я сам импортировал и настраивал сценарии)
1. Открой http://localhost:5678 → **Settings → n8n API → Create an API key**.
2. Добавь в `.env` строку: `N8N_API_KEY=...`

## 6. GitHub
Нужен пустой публичный репозиторий `hiring-signal-lead-engine` на твоём аккаунте `faundd`.
Создать его можно позже, перед сдачей.

Когда закончишь, просто напиши «готово».
