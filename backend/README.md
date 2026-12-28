# Chatbot API (Django + DRF)

Python Django અને Django REST Framework (DRF) સાથે બનાવેલ starter chatbot backend template. AI/LLM provider હજી configure કરેલ નથી — `chat/services.py` માં તમારો preferred provider (Gemini, OpenAI, Ollama, વગેરે) સરળતાથી add કરી શકાશે.

## Project Structure

```text
chatbot/
├── config/                 # Django project settings & root URLs
├── chat/                   # Chatbot app (models, serializers, views, services, tests)
│   ├── models.py           # Conversation & Message models (UUID PKs)
│   ├── serializers.py      # DRF serializers
│   ├── services.py         # Placeholder LLM reply generator
│   ├── views.py            # Health check, Conversation CRUD, Chat endpoint
│   ├── urls.py             # /api/chat/ routes
│   ├── admin.py            # Django admin configuration
│   └── tests.py            # API tests
├── .env.example            # Environment variables template
├── .gitignore
├── manage.py
└── requirements.txt
```

## Local Setup

```bash
# 1. Virtual environment activate કરો
source .venv/bin/activate

# 2. Dependencies install કરો
pip install -r requirements.txt

# 3. Environment file બનાવો (જો ન હોય તો) અને DATABASE_URL set કરો
cp .env.example .env

# 4. PostgreSQL database start હોવાનું confirm કરો (macOS Homebrew)
brew services start postgresql@17

# 5. Migrations run કરો
python manage.py migrate

# 6. Development server start કરો
python manage.py runserver
```

## Database Setup (PostgreSQL)

Project `DATABASE_URL` વાપરે છે (`dj-database-url` + `psycopg[binary]`):

- **Local (Homebrew)**: `DATABASE_URL=postgresql://chatbot_user:<password>@localhost:5432/chatbot_db`
- **Production / Cloud (Neon, Supabase, RDS, Render)**: `.env` માં ફક્ત `DATABASE_URL` replace કરો (`?sslmode=require` સાથે).

Note: `python manage.py test` વખતે Django test database (`test_chatbot_db`) create કરવા માટે local user પાસે `CREATEDB` permission હોવી જોઈએ.

## API Endpoints

Chat endpoints માટે authentication જરૂરી છે (`Authorization: Token <token>` header અથવા session login). દરેક user ફક્ત પોતાની જ conversation history જોઈ, reopen અને manage કરી શકે છે.

| Method | Endpoint | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/api/health/` | Public | Health check (database + active `ai_provider`) |
| `POST` | `/api/auth/register/` | Public | Create user and return auth token |
| `POST` | `/api/auth/login/` | Public | Login with username/password and return auth token |
| `GET` | `/api/auth/me/` | Token / Session | Get current authenticated user |
| `GET` | `/api/chat/conversations/` | Token / Session | List current user's conversations (paginated, includes `message_count`) |
| `POST` | `/api/chat/conversations/` | Token / Session | Create a new conversation for current user |
| `GET` | `/api/chat/conversations/<uuid>/` | Token / Session | Reopen conversation with all messages in chronological order |
| `PATCH` | `/api/chat/conversations/<uuid>/` | Token / Session | Update own conversation title |
| `DELETE` | `/api/chat/conversations/<uuid>/` | Token / Session | Delete own conversation |
| `GET` | `/api/chat/conversations/<uuid>/messages/` | Token / Session | Fetch own conversation messages chronologically (paginated) |
| `POST` | `/api/chat/conversations/<uuid>/messages/` | Token / Session | Send a message to an existing own conversation |
| `GET` | `/api/chat/conversations/<uuid>/requirements/` | Token / Session | List requirements linked to an own conversation |
| `POST` | `/api/chat/conversations/<uuid>/requirements/` | Token / Session | Create a requirement linked to an own conversation |
| `POST` | `/api/chat/messages/` | Token / Session | Send a message (`conversation_id` optional — creates new conversation if omitted) |
| `GET` | `/api/chat/requirements/` | Token / Session | List requirements (`?conversation_id=`, `?status=`; admins see all) |
| `POST` | `/api/chat/requirements/` | Token / Session | Save a new project requirement (`draft`) |
| `GET` | `/api/chat/requirements/<uuid>/` | Owner / Admin | View individual requirement details |
| `PATCH` / `PUT` | `/api/chat/requirements/<uuid>/` | Owner / Admin | Update requirement (`title`, `description`, `conversation`) |
| `DELETE` | `/api/chat/requirements/<uuid>/` | Owner / Admin | Delete requirement |
| `POST` | `/api/chat/requirements/<uuid>/submit/` | Owner / Admin | Submit `draft`/`confirmed`/`rejected` requirement for approval (`pending`) |
| `POST` | `/api/chat/requirements/<uuid>/approve/` | Admin (`is_staff`) | Approve a `pending` requirement (records `approved_by`, `approved_at`) |
| `POST` | `/api/chat/requirements/<uuid>/reject/` | Admin (`is_staff`) | Reject a `pending` requirement with `rejection_reason` |

### Example Request (`POST /api/chat/messages/`)

```json
{
  "message": "Hello chatbot"
}
```

Existing conversation continue કરવા માટે `conversation_id` pass કરો:

```json
{
  "conversation_id": "<uuid>",
  "message": "Follow-up message"
}
```

## LLM Setup (Google Gemini API)

1. [Google AI Studio](https://aistudio.google.com/apikey) પરથી Gemini API key generate કરો.
2. `.env` file માં તમારી API key paste કરો:
   ```env
   AI_PROVIDER=gemini
   GEMINI_API_KEY=your-real-api-key
   AI_MODEL=gemini-helium
   AI_SYSTEM_PROMPT=You are a helpful, concise AI assistant.
   AI_MAX_OUTPUT_TOKENS=4096
   AI_MAX_HISTORY_MESSAGES=20
   AI_CLARIFICATION_ENABLED=True
   ```
   *(Offline testing માટે `AI_PROVIDER=echo` set કરી શકો છો.)*

   `AI_CLARIFICATION_ENABLED=True` હોય ત્યારે Gemini unclear requests માટે JSON structured output થી `needs_clarification=true` અને `clarification_questions` return કરે છે; user એ જ `conversation_id` માં જવાબ આપે ત્યારે collected context પરથી `needs_clarification=false` સાથે final answer મળે છે.
3. Server start કરીને user register કરો અને chat test કરો:
   ```bash
   python manage.py runserver

   # User register કરીને token મેળવો
   curl -X POST http://127.0.0.1:8000/api/auth/register/ \
     -H "Content-Type: application/json" \
     -d '{"username": "parth", "password": "password123"}'

   # Message મોકલો (token સાથે)
   curl -X POST http://127.0.0.1:8000/api/chat/messages/ \
     -H "Authorization: Token <your-token>" \
     -H "Content-Type: application/json" \
     -d '{"message": "Explain Django REST Framework in 2 sentences."}'

   # Conversation history list અને reopen કરો
   curl -H "Authorization: Token <your-token>" \
     http://127.0.0.1:8000/api/chat/conversations/
   curl -H "Authorization: Token <your-token>" \
     http://127.0.0.1:8000/api/chat/conversations/<conversation-uuid>/
   ```

## Useful Commands

```bash
python manage.py check
python manage.py test
python manage.py createsuperuser
```
