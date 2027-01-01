"""Rotas de Memórias: CRUD protegido por autenticação.

TODAS as rotas exigem Bearer token (Depends(get_current_user)) — não existe
memória pública. O user_id vem SEMPRE do token, nunca do cliente, garantindo
ownership. As exceções de domínio do service viram status HTTP aqui; um id
inexistente OU de outro usuário resulta no MESMO 404 (não revela existência).
"""

import uuid
from datetime import date

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import settings
from app.core.pagination import (
    NEXT_CURSOR_HEADER,
    CursorError,
    clamp_limit,
    decode_cursor,
)
from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.limits import limit_uploads, limit_writes
from app.models.user import User
from app.repositories.memory_repository import MemoryFilter
from app.schemas.memory import (
    MemoryCreate,
    MemoryMusicIn,
    MemoryRead,
    MemoryUpdate,
)
from app.api.routes.life_phase import (
    fase_do_corpo_inexistente,
    fase_do_filtro_inexistente,
)
from app.api.routes.trash import restore_conflict
from app.services import memory_service, trash_service
from app.services.life_phase_service import PhaseNotFoundError
from app.services.memory_service import (
    DuplicateMusicError,
    InvalidImageError,
    MemoryImageNotFoundError,
    MemoryMusicNotFoundError,
    MemoryNotFoundError,
    TooManyImagesError,
    TooManyTracksError,
)
from app.services.trash_service import RestoreConflictError

router = APIRouter(
    prefix="/memories", tags=["memories"],
    # Toda escrita deste router conta no teto de uso da pessoa (leitura não).
    dependencies=[Depends(limit_writes)],
)

_not_found = HTTPException(
    status_code=status.HTTP_404_NOT_FOUND,
    detail="Memória não encontrada.",
)


@router.post("", response_model=MemoryRead, status_code=status.HTTP_201_CREATED)
def create_memory(
    data: MemoryCreate,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Registra a memória e resolve o LUGAR em segundo plano.

    A resposta sai assim que a memória está salva: o usuário não espera pelo
    provedor de geocodificação (serviço de terceiros, centenas de ms). O lugar
    aparece logo depois; se o provedor falhar, a linha fica na fila de backfill."""
    try:
        created = memory_service.create(db, user_id=current_user.id, data=data)
    except PhaseNotFoundError:
        raise fase_do_corpo_inexistente()
    background.add_task(
        memory_service.geocode_memory,
        user_id=current_user.id,
        memory_id=created.id,
    )
    return created


@router.get("", response_model=list[MemoryRead])
def list_memories(
    response: Response,
    limit: int | None = Query(default=None),
    cursor: str | None = Query(default=None),
    life_phase_id: uuid.UUID | None = Query(default=None),
    city: str | None = Query(default=None, min_length=1, max_length=200),
    country_code: str | None = Query(
        default=None, min_length=2, max_length=2, pattern="^[A-Za-z]{2}$"
    ),
    has_images: bool = Query(default=False),
    created_on: date | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MemoryRead]:
    """Lista paginada por keyset. Corpo = ARRAY puro (retrocompatível); quando há
    próxima página, o cursor vai no header X-Next-Cursor. `?limit` é normalizado
    para [1, MAX_LIMIT]; `?cursor` opaco e malformado -> 400 (nunca 500).
    `?life_phase_id` recorta pela fase; fase que não é desta pessoa -> 404.

    Os recortes da coleção (cada número do Perfil abre um): `?city` e
    `?country_code` pelo lugar, `?has_images=true` só as que têm foto e
    `?created_on=AAAA-MM-DD` as registradas naquele dia. O cursor de uma página
    filtrada só vale com o mesmo filtro."""
    decoded = None
    if cursor is not None:
        try:
            decoded = decode_cursor(cursor)
        except CursorError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cursor de paginação inválido.",
            )
    try:
        items, next_cursor = memory_service.list_for_user(
            db,
            user_id=current_user.id,
            limit=clamp_limit(limit),
            cursor=decoded,
            life_phase_id=life_phase_id,
            filtro=MemoryFilter(
                city=city,
                country_code=country_code,
                has_images=has_images,
                created_on=created_on,
            ),
        )
    except PhaseNotFoundError:
        raise fase_do_filtro_inexistente()
    if next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = next_cursor
    return items


@router.get("/{memory_id}", response_model=MemoryRead)
def get_memory(
    memory_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    try:
        return memory_service.get(db, user_id=current_user.id, memory_id=memory_id)
    except MemoryNotFoundError:
        raise _not_found


@router.patch("/{memory_id}", response_model=MemoryRead)
def update_memory(
    memory_id: uuid.UUID,
    data: MemoryUpdate,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Edição parcial. Se a memória mudou de lugar, o lugar antigo some na hora
    e o novo é resolvido em segundo plano — o mesmo arranjo do create."""
    try:
        atualizada, mudou_de_lugar = memory_service.update(
            db, user_id=current_user.id, memory_id=memory_id, data=data
        )
    except MemoryNotFoundError:
        raise _not_found
    except PhaseNotFoundError:
        raise fase_do_corpo_inexistente()
    if mudou_de_lugar:
        background.add_task(
            memory_service.geocode_memory,
            user_id=current_user.id,
            memory_id=memory_id,
        )
    return atualizada


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_memory(
    memory_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    try:
        memory_service.delete(db, user_id=current_user.id, memory_id=memory_id)
    except MemoryNotFoundError:
        raise _not_found


@router.post("/{memory_id}/restore", response_model=MemoryRead)
def restore_memory(
    memory_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Desfaz a exclusão: a memória volta inteira (texto, fotos, músicas) e
    para a jornada de onde saiu. Vale enquanto ela aparece em `GET /trash`.

    404 para a que não existe, é de outra pessoa ou passou do prazo. Restaurar
    a que já está viva devolve 200 com ela — repetir o pedido não é erro. 409
    se outra alteração ocupou, no mesmo instante, o lugar dela no rastro.
    """
    try:
        return trash_service.restore_memory(
            db, user_id=current_user.id, memory_id=memory_id
        )
    except MemoryNotFoundError:
        raise _not_found
    except RestoreConflictError:
        raise restore_conflict()


@router.post(
    "/{memory_id}/images",
    response_model=MemoryRead,
    dependencies=[Depends(limit_uploads)],
)
def add_memory_image(
    memory_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Adiciona uma foto à memória do usuário (multipart), até o teto por memória.

    Lê o arquivo em blocos e corta no limite antes de materializar tudo na RAM.
    Rota síncrona: file.file.read roda em threadpool, sem travar o event loop."""
    max_bytes = settings.MAX_IMAGE_BYTES
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file.file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="A imagem é grande demais.",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="O arquivo está vazio.")
    try:
        return memory_service.add_image(
            db,
            user_id=current_user.id,
            memory_id=memory_id,
            data=data,
        )
    except MemoryNotFoundError:
        raise _not_found
    except InvalidImageError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Formato de imagem não aceito. Use JPEG, PNG ou WebP.",
        )
    except TooManyImagesError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esta memória já tem o máximo de fotos.",
        )
    except storage.StorageNotConfigured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O armazenamento de imagens não está configurado.",
        )
    except storage.StorageError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Não foi possível guardar a imagem. Tente de novo.",
        )


@router.delete("/{memory_id}/images/{image_id}", response_model=MemoryRead)
def delete_memory_image(
    memory_id: uuid.UUID,
    image_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Remove UMA foto da memória (apaga o arquivo, best-effort). 404 se a
    memória ou a foto não são do usuário."""
    try:
        return memory_service.remove_image(
            db,
            user_id=current_user.id,
            memory_id=memory_id,
            image_id=image_id,
        )
    except (MemoryNotFoundError, MemoryImageNotFoundError):
        raise _not_found


@router.post(
    "/{memory_id}/music",
    response_model=MemoryRead,
    status_code=status.HTTP_201_CREATED,
)
def add_memory_music(
    memory_id: uuid.UUID,
    data: MemoryMusicIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Anexa a canção que estava tocando.

    O corpo é o snapshot da faixa que o app obteve do catálogo — a API não
    consulta provedor nenhum. 409 se a faixa já está nesta memória ou se o teto
    por memória foi atingido; 404 se a memória não é do usuário."""
    try:
        return memory_service.add_music(
            db, user_id=current_user.id, memory_id=memory_id, data=data
        )
    except MemoryNotFoundError:
        raise _not_found
    except DuplicateMusicError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esta música já está na memória.",
        )
    except TooManyTracksError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esta memória já tem o máximo de músicas.",
        )


@router.delete("/{memory_id}/music/{music_id}", response_model=MemoryRead)
def delete_memory_music(
    memory_id: uuid.UUID,
    music_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MemoryRead:
    """Remove UMA faixa da memória. 404 se a memória ou a faixa não são do
    usuário — o mesmo 404 dos dois casos, como no resto da API."""
    try:
        return memory_service.remove_music(
            db, user_id=current_user.id, memory_id=memory_id, music_id=music_id
        )
    except (MemoryNotFoundError, MemoryMusicNotFoundError):
        raise _not_found
