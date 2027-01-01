import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import text

import app.models  # noqa: F401 - register models in SQLAlchemy metadata
from app.api.routes import (
    auth,
    journey,
    life_phase,
    map,
    memory,
    profile,
    track,
    trash,
)
from app.core.body_limit import BodySizeLimitMiddleware
from app.core.config import settings
from app.core.error_handlers import register_error_handlers
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.pagination import NEXT_CURSOR_HEADER
from app.db.session import SessionLocal
from app.services import purge_service

logger = logging.getLogger(__name__)


# A primeira passada do expurgo espera a API assentar: o boot já roda as
# migrations e atende o health check, e nada do que o expurgo apaga tem pressa.
_PURGE_FIRST_RUN_SECONDS = 300


async def _purge_loop() -> None:
    """Roda o expurgo de tempos em tempos, enquanto a API estiver de pé.

    É uma tarefa do próprio processo porque o plano grátis do Render não tem
    cron. O trabalho de banco vai para uma thread — a sessão é síncrona e não
    pode segurar o laço de eventos. Uma passada que falha é registrada (só o
    tipo do erro) e a seguinte tenta de novo: o expurgo é idempotente.
    """
    await asyncio.sleep(_PURGE_FIRST_RUN_SECONDS)
    while True:
        try:
            await asyncio.to_thread(purge_service.run_once)
        except Exception as exc:  # noqa: BLE001 - o laço não pode morrer
            logger.warning("Expurgo falhou: %s", type(exc).__name__)
        await asyncio.sleep(settings.purge_interval_hours * 3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # O schema é gerido por migrations versionadas (Alembic): rode
    # `alembic upgrade head` antes de subir a API. Não criamos tabelas no
    # startup — isso mascarava drift (create_all nunca altera tabelas existentes).
    expurgo = None
    if settings.purge_interval_hours > 0:
        expurgo = asyncio.create_task(_purge_loop())
    try:
        yield
    finally:
        if expurgo is not None:
            expurgo.cancel()


def create_app() -> FastAPI:
    """Fábrica do app FastAPI.

    Em produção (APP_ENV=production) os docs interativos (/docs, /redoc) e o
    /openapi.json ficam desabilitados; nos demais ambientes seguem ativos.
    """
    application = FastAPI(
        title="Some Journey API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # Guarda de tamanho de corpo. Adicionado PRIMEIRO => fica como middleware
    # mais INTERNO: roda depois de CORS/TrustedHost (a resposta 413 sai decorada
    # por eles), mas ainda ANTES de o handler ler/bufferizar o corpo.
    application.add_middleware(
        BodySizeLimitMiddleware,
        max_body_bytes=settings.MAX_JSON_BODY_BYTES,
        # o multipart embrulha o arquivo — dá uma folga sobre MAX_IMAGE_BYTES.
        upload_max_body_bytes=settings.MAX_IMAGE_BYTES + 1024 * 1024,
    )

    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.trusted_hosts,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        # Property (não o campo cru): em produção suprime o regex localhost de dev.
        allow_origin_regex=settings.cors_allow_origin_regex,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        # O contrato de paginação por cursor devolve o próximo cursor neste
        # header; sem expô-lo, o navegador o esconde do cliente (fetch/XHR).
        # O WWW-Authenticate marca o 401 de SESSÃO (token vencido ou revogado)
        # e o distingue dos outros 401 — senha atual errada, login recusado. É
        # por ele que o app sabe quando vale renovar a sessão e tentar de novo.
        expose_headers=[NEXT_CURSOR_HEADER, "WWW-Authenticate"],
    )

    # Adicionado POR ÚLTIMO => o mais EXTERNO: decora toda resposta, inclusive o
    # 400 do TrustedHost e o 413 do limite de corpo.
    application.add_middleware(
        SecurityHeadersMiddleware, production=settings.is_production
    )

    register_error_handlers(application)

    application.include_router(auth.router)
    application.include_router(memory.router)
    application.include_router(journey.router)
    application.include_router(life_phase.router)
    application.include_router(track.router)
    application.include_router(map.router)
    application.include_router(profile.router)
    application.include_router(trash.router)

    @application.get("/health")
    def health_check() -> dict[str, str]:
        # LIVENESS: o processo está de pé? NÃO toca o banco de propósito — se o
        # Postgres estiver dormindo/instável (ex.: Supabase free), o container
        # ainda responde 200 aqui e não é morto pelo health check do Render.
        return {"status": "ok"}

    @application.get("/health/ready")
    def health_ready() -> dict[str, str]:
        # READINESS: o app consegue FALAR com o banco? Roda um SELECT 1 numa
        # sessão curta (aberta e fechada aqui, fora do get_db de request) e
        # devolve 503 se falhar — assim o keep-warm que bate aqui também aquece
        # o caminho do banco (evita cold start da 1a query real). Não logamos a
        # exceção (pode conter detalhe de conexão); só sinalizamos indisponível.
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="O banco de dados ainda não está pronto.",
            )
        finally:
            db.close()
        return {"status": "ready"}

    return application


app = create_app()
