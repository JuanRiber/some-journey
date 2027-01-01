"""Rota de "Apagados recentemente": a lista do que ainda pode voltar.

Só lê. Restaurar mora no router de cada coisa — `POST /memories/{id}/restore`
e `POST /journeys/{id}/restore` — porque é uma escrita sobre aquela memória ou
jornada: conta no teto de uso dela e responde no formato dela.

Como todo o resto: exige Bearer token, e o `user_id` vem do token.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.core.pagination import (
    NEXT_CURSOR_HEADER,
    CursorError,
    clamp_limit,
    decode_cursor,
)
from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.trash import TrashItemRead
from app.services import trash_service

router = APIRouter(prefix="/trash", tags=["trash"])


def restore_conflict() -> HTTPException:
    """O 409 das duas rotas de restaurar, com a MESMA frase.

    O app mostra o `detail` como está; "tente de novo" é a instrução certa,
    porque a segunda tentativa já enxerga o lugar que a primeira disputou."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Não foi possível restaurar agora. Tente de novo.",
    )


@router.get("", response_model=list[TrashItemRead])
def list_trash(
    response: Response,
    # Sem ge/le aqui de propósito: o teto/piso é do contrato compartilhado
    # (clamp_limit), igual às outras listagens.
    limit: int | None = Query(default=None),
    cursor: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TrashItemRead]:
    """Memórias e jornadas que a pessoa apagou e ainda pode restaurar, da
    exclusão mais recente para a mais antiga.

    Entra o que foi apagado há menos que o prazo do expurgo
    (`PURGE_DELETED_AFTER_DAYS`); cada item diz em `purge_at` quando some de
    vez. Mesmo contrato das outras listagens: ARRAY puro, `?limit` e `?cursor`,
    próxima página no header X-Next-Cursor, cursor malformado -> 400.
    """
    decoded = None
    if cursor is not None:
        try:
            decoded = decode_cursor(cursor)
        except CursorError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cursor de paginação inválido.",
            )
    items, next_cursor = trash_service.list_for_user(
        db, user_id=current_user.id, limit=clamp_limit(limit), cursor=decoded
    )
    if next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = next_cursor
    return items
