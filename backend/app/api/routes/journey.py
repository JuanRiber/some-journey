import uuid

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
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
from app.core.pagination import NEXT_CURSOR_HEADER, CursorError
from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.limits import limit_uploads, limit_writes
from app.models.user import User
from app.schemas.journey import (
    JourneyCreate,
    JourneyDetailRead,
    JourneyFinish,
    JourneyMemoryAdd,
    JourneyMemoryCreate,
    JourneyRead,
    JourneyReorder,
    JourneyUpdate,
)
from app.api.routes.life_phase import (
    fase_do_corpo_inexistente,
    fase_do_filtro_inexistente,
)
from app.api.routes.trash import restore_conflict
from app.schemas.memory import MemoryRead
from app.services import journey_service, memory_service, trash_service
from app.services.trash_service import RestoreConflictError
from app.services.life_phase_service import PhaseNotFoundError
from app.services.journey_service import (
    ActiveJourneyExistsError,
    InvalidCoverImageError,
    InvalidJourneyDatesError,
    InvalidJourneyReorderError,
    InvalidJourneyTransitionError,
    JourneyClosedError,
    JourneyConflictError,
    JourneyLinkNotFoundError,
    JourneyNotFoundError,
    MemoryAlreadyInJourneyError,
)

router = APIRouter(
    prefix="/journeys", tags=["journeys"],
    # Toda escrita deste router conta no teto de uso da pessoa (leitura não).
    dependencies=[Depends(limit_writes)],
)

_not_found = HTTPException(
    status_code=status.HTTP_404_NOT_FOUND,
    detail="Jornada não encontrada.",
)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


@router.post("", response_model=JourneyRead, status_code=status.HTTP_201_CREATED)
def create_journey(
    data: JourneyCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    try:
        return journey_service.create(db, user_id=current_user.id, data=data)
    except PhaseNotFoundError:
        raise fase_do_corpo_inexistente()


@router.get("", response_model=list[JourneyRead])
def list_journeys(
    response: Response,
    # Sem ge/le aqui de propósito: o teto/piso é do contrato compartilhado
    # (clamp_limit → [1, MAX_LIMIT]); valores fora do intervalo são normalizados,
    # não rejeitados.
    limit: int | None = Query(default=None),
    cursor: str | None = Query(default=None),
    life_phase_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[JourneyRead]:
    """Jornadas do usuário (mais recentes primeiro), paginadas por keyset.

    Contrato compartilhado: corpo é um ARRAY JSON puro (retrocompatível); aceita
    ?limit (default DEFAULT_LIMIT, teto MAX_LIMIT) e ?cursor (opaco, o do fim da
    página anterior); havendo próxima página, o cursor volta no header
    X-Next-Cursor. Cursor inválido -> 400. `?life_phase_id` recorta pela
    fase (marcada nela, ou com alguma memória dela); fase alheia -> 404."""
    try:
        items, next_cursor = journey_service.list_for_user(
            db,
            user_id=current_user.id,
            limit=limit,
            cursor=cursor,
            life_phase_id=life_phase_id,
        )
    except PhaseNotFoundError:
        raise fase_do_filtro_inexistente()
    except CursorError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cursor de paginação inválido.",
        )
    if next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = next_cursor
    return items


@router.get("/{journey_id}", response_model=JourneyDetailRead)
def get_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyDetailRead:
    try:
        return journey_service.get(db, user_id=current_user.id, journey_id=journey_id)
    except JourneyNotFoundError:
        raise _not_found


@router.patch("/{journey_id}", response_model=JourneyRead)
def update_journey(
    journey_id: uuid.UUID,
    data: JourneyUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    """Edita título/descrição da jornada (não mexe no status/ciclo de vida).
    Período incoerente (fim antes do início, contando o que já está gravado)
    responde 422, como no create e no finish."""
    try:
        return journey_service.update(
            db, user_id=current_user.id, journey_id=journey_id, data=data
        )
    except JourneyNotFoundError:
        raise _not_found
    except PhaseNotFoundError:
        raise fase_do_corpo_inexistente()
    except InvalidJourneyDatesError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="O fim da jornada não pode ser antes do começo.",
        )


@router.post("/{journey_id}/start", response_model=JourneyRead)
def start_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    try:
        return journey_service.start(db, user_id=current_user.id, journey_id=journey_id)
    except JourneyNotFoundError:
        raise _not_found
    except ActiveJourneyExistsError:
        raise _conflict("Já existe outra jornada em andamento.")
    except InvalidJourneyTransitionError:
        raise _conflict("Só uma jornada em rascunho pode ser iniciada.")


@router.post("/{journey_id}/pause", response_model=JourneyRead)
def pause_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    try:
        return journey_service.pause(db, user_id=current_user.id, journey_id=journey_id)
    except JourneyNotFoundError:
        raise _not_found
    except InvalidJourneyTransitionError:
        raise _conflict("Só uma jornada em andamento pode ser pausada.")


@router.post("/{journey_id}/resume", response_model=JourneyRead)
def resume_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    try:
        return journey_service.resume(db, user_id=current_user.id, journey_id=journey_id)
    except JourneyNotFoundError:
        raise _not_found
    except ActiveJourneyExistsError:
        raise _conflict("Já existe outra jornada em andamento.")
    except InvalidJourneyTransitionError:
        raise _conflict("Só uma jornada pausada pode ser retomada.")


@router.post("/{journey_id}/finish", response_model=JourneyRead)
def finish_journey(
    journey_id: uuid.UUID,
    data: JourneyFinish | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    try:
        return journey_service.finish(
            db,
            user_id=current_user.id,
            journey_id=journey_id,
            data=data or JourneyFinish(),
        )
    except JourneyNotFoundError:
        raise _not_found
    except InvalidJourneyTransitionError:
        raise _conflict("Só uma jornada em andamento ou pausada pode ser encerrada.")
    except InvalidJourneyDatesError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="O fim da jornada não pode ser antes do começo.",
        )


@router.post("/{journey_id}/points", response_model=JourneyDetailRead)
def add_memory_to_journey(
    journey_id: uuid.UUID,
    data: JourneyMemoryAdd,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyDetailRead:
    try:
        return journey_service.add_existing_memory(
            db, user_id=current_user.id, journey_id=journey_id, data=data
        )
    except JourneyNotFoundError:
        raise _not_found
    except MemoryAlreadyInJourneyError:
        raise _conflict("Memory already belongs to a journey. Unlink it first.")
    except JourneyClosedError:
        raise _conflict("Não dá para adicionar pontos a uma jornada encerrada.")


@router.get("/{journey_id}/memories", response_model=list[MemoryRead])
def list_journey_memories(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MemoryRead]:
    """Memórias da jornada em ordem cronológica (timeline da jornada). 404 se a
    jornada não é do usuário."""
    try:
        return journey_service.list_memories(
            db, user_id=current_user.id, journey_id=journey_id
        )
    except JourneyNotFoundError:
        raise _not_found


@router.post("/{journey_id}/memories", response_model=JourneyDetailRead, status_code=status.HTTP_201_CREATED)
def create_memory_in_journey(
    journey_id: uuid.UUID,
    data: JourneyMemoryCreate,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyDetailRead:
    """Cria a memória já vinculada. O lugar é resolvido em segundo plano, como
    em POST /memories — a resposta não espera o provedor."""
    try:
        detalhe, memoria_id = journey_service.create_memory_in_journey(
            db, user_id=current_user.id, journey_id=journey_id, data=data
        )
    except JourneyNotFoundError:
        raise _not_found
    except JourneyClosedError:
        raise _conflict("Não dá para adicionar pontos a uma jornada encerrada.")
    except JourneyConflictError:
        raise _conflict("Could not add the point due to a conflict. Try again.")
    background.add_task(
        memory_service.geocode_memory,
        user_id=current_user.id,
        memory_id=memoria_id,
    )
    return detalhe


@router.delete(
    "/{journey_id}/points/{memory_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_memory_from_journey(
    journey_id: uuid.UUID,
    memory_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Desvincula a memory da journey SEM apagar a memory (ela volta a ser um
    ponto solto). 404 se a journey nao e do usuario ou o vinculo nao existe."""
    try:
        journey_service.unlink_memory(
            db, user_id=current_user.id, journey_id=journey_id, memory_id=memory_id
        )
    except (JourneyNotFoundError, JourneyLinkNotFoundError):
        raise _not_found


@router.patch("/{journey_id}/points/reorder", response_model=JourneyDetailRead)
def reorder_journey_points(
    journey_id: uuid.UUID,
    data: JourneyReorder,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyDetailRead:
    try:
        return journey_service.reorder_points(
            db, user_id=current_user.id, journey_id=journey_id, data=data
        )
    except JourneyNotFoundError:
        raise _not_found
    except InvalidJourneyReorderError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A nova ordem precisa ter exatamente as memórias da jornada.",
        )


@router.post(
    "/{journey_id}/cover",
    response_model=JourneyRead,
    dependencies=[Depends(limit_uploads)],
)
def set_journey_cover(
    journey_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    """Define a capa da jornada (multipart, campo `file`). Mesmo teto e leitura
    em blocos do upload de foto de memória."""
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
        return journey_service.set_cover(
            db,
            user_id=current_user.id,
            journey_id=journey_id,
            data=data,
            content_type=file.content_type or "",
        )
    except JourneyNotFoundError:
        raise _not_found
    except InvalidCoverImageError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Formato de imagem não aceito. Use JPEG, PNG ou WebP.",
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


@router.delete("/{journey_id}/cover", response_model=JourneyRead)
def remove_journey_cover(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    """Remove a capa explícita (volta ao fallback: primeira foto do rastro)."""
    try:
        return journey_service.remove_cover(
            db, user_id=current_user.id, journey_id=journey_id
        )
    except JourneyNotFoundError:
        raise _not_found


@router.delete("/{journey_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    try:
        journey_service.delete(db, user_id=current_user.id, journey_id=journey_id)
    except JourneyNotFoundError:
        raise _not_found


@router.post("/{journey_id}/restore", response_model=JourneyRead)
def restore_journey(
    journey_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JourneyRead:
    """Desfaz a exclusão: a jornada volta com as paradas e os percursos que
    saíram com ela. Vale enquanto ela aparece em `GET /trash`.

    Se estava em curso e outra jornada começou depois, volta em pausa. 404 para
    a que não existe, é de outra pessoa ou passou do prazo; restaurar a que já
    está viva devolve 200 com ela. 409 se outra alteração disputou a vaga no
    mesmo instante.
    """
    try:
        return trash_service.restore_journey(
            db, user_id=current_user.id, journey_id=journey_id
        )
    except JourneyNotFoundError:
        raise _not_found
    except RestoreConflictError:
        raise restore_conflict()
