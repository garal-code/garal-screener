import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.auth.router import router as auth_router
from app.database import init_db
from app.routers.carteras import router as carteras_router
from app.routers.importaciones import router as importaciones_router
from app.routers.instrumentos import router as instrumentos_router
from app.routers.movimientos import router as movimientos_router
from app.routers.posiciones import router as posiciones_router
from app.routers.user_api_keys import INTERNAL_USER_API_KEYS_PATH, USER_API_KEYS_PATH
from app.routers.user_api_keys import internal_router as internal_user_api_keys_router
from app.routers.user_api_keys import router as user_api_keys_router

load_dotenv()  # carga .env en local; en Railway las vars vienen del entorno directamente


def _allowed_origins() -> list[str]:
    """
    Lee ALLOWED_ORIGINS del entorno.
    Acepta '*' o una lista de dominios separados por coma:
      ALLOWED_ORIGINS=https://garal.vercel.app,https://staging.garal.vercel.app
    """
    raw = os.getenv("ALLOWED_ORIGINS", "*")
    if raw.strip() == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Garal Cartera API",
    description="Backend para gestión de cartera de inversión personal",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/api/v1")
app.include_router(carteras_router, prefix="/api/v1")
app.include_router(instrumentos_router, prefix="/api/v1")
app.include_router(movimientos_router, prefix="/api/v1")
app.include_router(posiciones_router, prefix="/api/v1")
app.include_router(importaciones_router, prefix="/api/v1")
app.include_router(user_api_keys_router, prefix="/api/v1")
app.include_router(internal_user_api_keys_router, prefix="/api/v1")

# Routes whose request bodies carry secrets: their 422 responses never echo what was sent.
SUBMITTED_VALUES_HIDDEN_PATH_PREFIXES = ("/api/v1" + USER_API_KEYS_PATH, "/api/v1" + INTERNAL_USER_API_KEYS_PATH)


@app.exception_handler(RequestValidationError)
async def hide_submitted_values_in_validation_errors(request: Request, exception: RequestValidationError) -> JSONResponse:
    """Drop `input` and `ctx` (the submitted values) from the 422 of the secret-carrying routes.

    Every other route keeps FastAPI's default 422 body.
    """
    if not request.url.path.startswith(SUBMITTED_VALUES_HIDDEN_PATH_PREFIXES):
        return await request_validation_exception_handler(request, exception)
    validation_errors_without_submitted_values = [
        {
            field_name: field_content
            for field_name, field_content in validation_error.items()
            if field_name not in ("input", "ctx")
        }
        for validation_error in exception.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(validation_errors_without_submitted_values)})


@app.get("/health")
def health():
    return {"status": "ok"}
