import os
import time
import logging
from contextlib import asynccontextmanager
from typing import List, Optional, Dict, Any
from fastapi import FastAPI, HTTPException, Depends, status, Request
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from authlib.integrations.starlette_client import OAuth, OAuthError
from jose import jwt, JWTError
from database import NotesDatabase
from models import NoteBase, NoteRead
from starlette.middleware.sessions import SessionMiddleware

# -------------------- Config --------------------

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
STREAMLIT_URL = os.getenv("STREAMLIT_URL", "http://localhost:8501").strip()

# куда Google возвращает пользователя (должно совпадать с Redirect URI в Google Console)
# пример для локалки: http://localhost:8000/auth/google/callback
# для сервера: https://api.your-domain.com/auth/google/callback
# Лучше задавать явно через env, но можно собрать из request.url_for в runtime.
# Здесь оставим динамически (через url_for), так надежнее при смене хоста.

JWT_ALG = "HS256"
JWT_TTL_SEC = 60 * 60 * 24 * 7  # 7 дней

# -------------------- Logger --------------------

logger = logging.getLogger("app")
logger.setLevel(logging.INFO)

# -------------------- DB dependency --------------------

def get_db():
    return NotesDatabase()

# -------------------- JWT helpers --------------------

def create_jwt(payload: Dict[str, Any]) -> str:
    if not JWT_SECRET:
        raise RuntimeError("JWT_SECRET is not set")

    now = int(time.time())
    to_encode = {
        **payload,
        "iat": now,
        "exp": now + JWT_TTL_SEC,
    }
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALG)


def verify_jwt(token: str) -> Dict[str, Any]:
    if not JWT_SECRET:
        raise RuntimeError("JWT_SECRET is not set")
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])

# -------------------- Auth dependency --------------------

bearer = HTTPBearer(auto_error=False)

def get_current_user(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
) -> Dict[str, Any]:
    if creds is None or not creds.credentials:
        raise HTTPException(status_code=401, detail="Not authenticated")

    token = creds.credentials
    try:
        data = verify_jwt(token)
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    user_id = data.get("user_id")
    email = data.get("email")
    if not user_id or not email:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    return {"id": int(user_id), "email": str(email)}

# -------------------- OAuth setup --------------------

oauth = OAuth()

if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

# -------------------- App lifespan --------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Service started")
    yield
    logger.info("Service stopped")


app = FastAPI(title="NotesAPI", version="1.0.0", lifespan=lifespan)

# Нужно для OAuth (state хранится в session)
app.add_middleware(
    SessionMiddleware,
    secret_key=JWT_SECRET or "dev-session-secret-change-me",
    same_site="lax",
    https_only=True,  # локально False, на сервере True
)

# -------------------- System --------------------

@app.get("/health", tags=["System"])
async def health_check():
    return {"status": "ok"}

# -------------------- Auth endpoints --------------------

@app.get("/auth/google/login", tags=["Auth"])
async def google_login(request: Request):
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        raise HTTPException(status_code=500, detail="Google OAuth is not configured")

    redirect_uri = str(request.url_for("google_callback"))
    return await oauth.google.authorize_redirect(request, redirect_uri)


@app.get("/auth/google/callback", tags=["Auth"], name="google_callback")
async def google_callback(request: Request, db: NotesDatabase = Depends(get_db)):
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        raise HTTPException(status_code=500, detail="Google OAuth is not configured")

    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError as e:
        logger.exception("OAuthError")
        raise HTTPException(status_code=400, detail=f"OAuth error: {e.error}")

    # token содержит id_token; достанем userinfo
    userinfo = None

    # 1) пробуем распарсить id_token (OpenID Connect)
    if "id_token" in token:
        try:
            userinfo = await oauth.google.parse_id_token(request, token)
        except KeyError:
            # У некоторых конфигураций Google токен приходит без id_token — это нормально.
            userinfo = None
        except Exception as e:
            logger.warning(f"parse_id_token failed: {e}")
            userinfo = None

    else:
        logger.info("No id_token in token, using userinfo endpoint fallback")

    # 2) fallback: дергаем userinfo endpoint по ПОЛНОМУ URL
    if not userinfo:
        try:
            resp = await oauth.google.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                token=token,
            )
            # важно увидеть статус/текст, если Google ругается
            logger.info("userinfo status=%s text=%s", resp.status_code, getattr(resp, "text", ""))
            resp.raise_for_status()
            userinfo = resp.json()
        except Exception as e:
            logger.exception("userinfo fetch failed: %s", e)
            userinfo = None

    if not userinfo:
        raise HTTPException(status_code=400, detail="Failed to fetch user info")

    email = (userinfo.get("email") or "").strip().lower()
    name = (userinfo.get("name") or "").strip() or None
    if not email:
        raise HTTPException(status_code=400, detail="Email not provided by Google")

    # Создать/найти пользователя в БД
    user = db.get_or_create_user(email=email, name=name)

    # Выдать JWT
    jwt_token = create_jwt({"user_id": user["id"], "email": user["email"]})

    # Редирект обратно в Streamlit, передадим токен параметром
    # Streamlit потом сохранит token в session_state
    target = f"{STREAMLIT_URL}/?token={jwt_token}"
    return RedirectResponse(url=target)


@app.get("/auth/me", tags=["Auth"])
async def auth_me(user: Dict[str, Any] = Depends(get_current_user), db: NotesDatabase = Depends(get_db)):
    # можно вернуть email/имя для UI
    u = db.get_user_by_id(user["id"])
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    return u


# -------------------- Notes (protected) --------------------

@app.post("/notes/", response_model=NoteRead, status_code=status.HTTP_201_CREATED, tags=["Notes"])
async def create_note(
    note_in: NoteBase,
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    """Создание новой заметки (только для текущего пользователя)."""
    if not note_in.title.strip():
        raise HTTPException(status_code=400, detail="Title cannot be empty")

    user_id = user["id"]
    note_id = db.create_note(user_id, note_in.title, note_in.text or "")
    created_note = db.get_note_by_id(user_id, note_id)

    if not created_note:
        raise HTTPException(status_code=500, detail="Database error")

    return created_note


@app.get("/notes/", response_model=List[NoteRead], tags=["Notes"])
async def get_notes(
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    """Получение списка заметок текущего пользователя."""
    return db.get_all_notes(user["id"])


@app.get("/notes/{note_id}", response_model=NoteRead, tags=["Notes"])
async def get_note(
    note_id: int,
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    note = db.get_note_by_id(user["id"], note_id)
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    return note


@app.put("/notes/{note_id}", response_model=NoteRead, tags=["Notes"])
async def update_note(
    note_id: int,
    note_in: NoteBase,
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    if not db.update_note(user["id"], note_id, note_in.title, note_in.text or ""):
        raise HTTPException(status_code=404, detail="Note not found")

    updated = db.get_note_by_id(user["id"], note_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Note not found")
    return updated


@app.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Notes"])
async def delete_note(
    note_id: int,
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    if not db.delete_note(user["id"], note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return None


@app.get("/search", response_model=List[NoteRead], tags=["Notes"])
async def search_notes(
    q: str,
    db: NotesDatabase = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_user),
):
    if not q:
        return []
    return db.search_notes(user["id"], q)
