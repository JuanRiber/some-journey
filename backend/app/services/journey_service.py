import uuid
from datetime import UTC, datetime

from geoalchemy2.shape import to_shape
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import images, storage
from app.core.pagination import clamp_limit, decode_cursor, encode_cursor

from app.models.journey import Journey
from app.models.memory import Memory
from app.repositories import journey_repository, memory_repository
from app.schemas.memory import MemoryRead
from app.services import life_phase_service, memory_service
from app.schemas.journey import (
    JourneyCreate,
    JourneyDetailRead,
    JourneyFinish,
    JourneyMemoryAdd,
    JourneyMemoryCreate,
    JourneyPointRead,
    JourneyRead,
    JourneyReorder,
    JourneyRoute,
    JourneyUpdate,
)


class JourneyNotFoundError(Exception):
    """Journey ou memory inexistente, apagada ou de outro usuario."""


class ActiveJourneyExistsError(Exception):
    """Ja existe outra journey ativa para o usuario."""


class MemoryAlreadyInJourneyError(Exception):
    """A memory ja pertence a uma journey (MVP: um ponto em uma journey so)."""


class JourneyClosedError(Exception):
    """Nao da pra adicionar pontos numa journey finished (encerrada)."""


class JourneyLinkNotFoundError(Exception):
    """A memory nao esta vinculada a esta journey."""


class JourneyConflictError(Exception):
    """Backstop de concorrencia: o banco recusou por violar uma constraint
    (posicao/uniqueness) numa corrida. A rota traduz em 409."""


class InvalidJourneyTransitionError(Exception):
    """Transicao de status invalida para o estado atual da journey."""


class InvalidJourneyReorderError(Exception):
    """A reordenacao precisa conter exatamente os pontos atuais."""


class InvalidCoverImageError(Exception):
    """Tipo de imagem de capa não suportado — a rota traduz em 400."""


class InvalidJourneyDatesError(Exception):
    """Período incoerente (ended_at anterior a started_at) — a rota traduz em 422."""


# Tipos aceitos para a capa -> extensão no path do Storage (mesmo critério das
# fotos de memória).
_COVER_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


# Transicoes de status permitidas a partir do estado atual. Qualquer outra vira
# 409 (InvalidJourneyTransitionError). 'finished' e terminal.
_ALLOWED_FROM = {
    "start": {"draft"},
    "pause": {"active"},
    "resume": {"paused"},
    "finish": {"active", "paused"},
}


def _ensure_transition(journey: Journey, action: str) -> None:
    if journey.status not in _ALLOWED_FROM[action]:
        raise InvalidJourneyTransitionError(
            f"journey em '{journey.status}' nao permite '{action}'"
        )


def _journey_to_read(
    journey: Journey, points_count: int, cover_url: str | None = None
) -> JourneyRead:
    return JourneyRead(
        id=journey.id,
        title=journey.title,
        description=journey.description,
        mood=journey.mood,
        is_private=journey.is_private,
        # URL assinada e temporária da capa (própria ou fallback), ou None.
        cover_image_url=cover_url,
        status=journey.status,  # type: ignore[arg-type]
        started_at=journey.started_at,
        ended_at=journey.ended_at,
        points_count=points_count,
        created_at=journey.created_at,
        life_phase_id=journey.life_phase_id,
    )


def _cover_path(db: Session, journey: Journey) -> str | None:
    """Caminho da capa: a explícita (upload) ou, sem ela, a primeira foto da
    primeira memória do rastro (fallback automático)."""
    if journey.cover_image_path:
        return journey.cover_image_path
    return journey_repository.first_memory_image_paths(
        db, journey_ids=[journey.id]
    ).get(journey.id)


def _cover_url(db: Session, journey: Journey) -> str | None:
    path = _cover_path(db, journey)
    return storage.sign_url(path) if path else None


def _point_to_read(memory: Memory, position: int) -> JourneyPointRead:
    point = to_shape(memory.location)
    return JourneyPointRead(
        memory_id=memory.id,
        position=position,
        title=memory.title,
        text=memory.text,
        latitude=point.y,
        longitude=point.x,
        occurred_at=memory.occurred_at,
        created_at=memory.created_at,
        place_label=memory.place_label,
    )


def _build_route(points: list[JourneyPointRead]) -> JourneyRoute | None:
    """Rastro do mapa. Um LineString GeoJSON exige >= 2 posicoes; com 0 ou 1
    ponto nao ha rastro (retorna None — o front desenha so os pins)."""
    if len(points) < 2:
        return None
    return JourneyRoute(
        coordinates=[[point.longitude, point.latitude] for point in points]
    )


def _detail(db: Session, *, user_id: uuid.UUID, journey: Journey) -> JourneyDetailRead:
    rows = journey_repository.list_points(db, journey_id=journey.id, user_id=user_id)
    points = [_point_to_read(memory, item.position) for item, memory in rows]
    base = _journey_to_read(journey, len(points), cover_url=_cover_url(db, journey))
    return JourneyDetailRead(
        **base.model_dump(), points=points, route=_build_route(points)
    )


def create(db: Session, *, user_id: uuid.UUID, data: JourneyCreate) -> JourneyRead:
    """Levanta `PhaseNotFoundError` se `life_phase_id` não for uma fase ativa
    desta pessoa — antes de gravar qualquer coisa."""
    fase = life_phase_service.owned_phase_id(
        db, user_id=user_id, phase_id=data.life_phase_id
    )
    journey = journey_repository.create_journey(
        db,
        user_id=user_id,
        title=data.title,
        description=data.description,
        mood=data.mood,
        is_private=data.is_private,
        started_at=data.started_at,
        ended_at=data.ended_at,
        life_phase_id=fase,
    )
    return _journey_to_read(journey, 0)


def list_memories(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID
) -> list[MemoryRead]:
    """Memórias da jornada em ordem CRONOLÓGICA (por occurred_at) — a timeline
    da jornada. 404 se a jornada não é do usuário. Reaproveita o builder de
    memórias (assina as fotos em lote), então cada item já traz image_url."""
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    memories = journey_repository.list_memories_chronological(
        db, journey_id=journey.id, user_id=user_id
    )
    return memory_service.reads_for(db, memories)


def update(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, data: JourneyUpdate
) -> JourneyRead:
    """Edita título/descrição da jornada (metadados). Permitido em qualquer
    status — não é uma transição de ciclo de vida. 404 se não é do usuário."""
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    campos = data.model_dump(exclude_unset=True)
    # O período que vai ficar gravado: o que veio, ou o que já estava (null é
    # no-op neste PATCH). Conferido ANTES de gravar — create e finish já
    # recusavam fim antes do início, e o PATCH deixava passar.
    inicio = campos.get("started_at") or journey.started_at
    fim = campos.get("ended_at") or journey.ended_at
    if inicio is not None and fim is not None and fim < inicio:
        raise InvalidJourneyDatesError()
    # A fase sai antes do repository, que ignora nulos: aqui `null` quer dizer
    # SOLTAR. Gravada no objeto, ela vai no mesmo commit do update abaixo.
    if "life_phase_id" in campos:
        journey.life_phase_id = life_phase_service.owned_phase_id(
            db, user_id=user_id, phase_id=campos.pop("life_phase_id")
        )
    updated = journey_repository.update_journey(db, journey=journey, **campos)
    return _read_with_count(db, user_id=user_id, journey=updated)


def list_for_user(
    db: Session,
    *,
    user_id: uuid.UUID,
    limit: int | None = None,
    cursor: str | None = None,
    life_phase_id: uuid.UUID | None = None,
) -> tuple[list[JourneyRead], str | None]:
    """Listagem paginada por keyset das jornadas do usuário.

    Contrato compartilhado (idêntico ao das Memórias): devolve a página de itens
    E um cursor opaco da PRÓXIMA página (ou None quando acabou) — a rota expõe o
    cursor no header X-Next-Cursor e responde um array JSON puro. Decodificar um
    cursor inválido levanta CursorError (a rota traduz em 400).

    Busca limit+1 no repositório para saber se há próxima página sem uma query
    de COUNT extra: se veio a linha excedente, corta-se ao limite e monta-se o
    cursor a partir do (created_at, id) do último item devolvido.
    """
    clamped = clamp_limit(limit)
    decoded = decode_cursor(cursor) if cursor else None
    # Fase alheia ou inexistente: PhaseNotFoundError (a rota responde 404).
    if life_phase_id is not None:
        life_phase_service.get_phase(db, phase_id=life_phase_id, user_id=user_id)
    rows = journey_repository.list_journeys(
        db,
        user_id=user_id,
        limit=clamped,
        cursor=decoded,
        life_phase_id=life_phase_id,
    )
    has_next = len(rows) > clamped
    page = rows[:clamped]
    # Capas em LOTE: fallback (primeira foto) numa query + UMA assinatura para
    # todas — a listagem não faz N idas ao banco/Storage.
    fallbacks = journey_repository.first_memory_image_paths(
        db, journey_ids=[journey.id for journey, _ in page]
    )
    paths = {
        journey.id: journey.cover_image_path or fallbacks.get(journey.id)
        for journey, _ in page
    }
    signed = storage.sign_urls([p for p in paths.values() if p])
    items = [
        _journey_to_read(
            journey,
            points_count,
            cover_url=signed.get(paths[journey.id] or ""),
        )
        for journey, points_count in page
    ]
    next_cursor = None
    if has_next and page:
        last_journey = page[-1][0]
        next_cursor = encode_cursor(last_journey.created_at, last_journey.id)
    return items, next_cursor


def get(db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID) -> JourneyDetailRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    return _detail(db, user_id=user_id, journey=journey)


def _read_with_count(
    db: Session, *, user_id: uuid.UUID, journey: Journey
) -> JourneyRead:
    return _journey_to_read(
        journey,
        journey_repository.points_count(db, journey_id=journey.id, user_id=user_id),
        cover_url=_cover_url(db, journey),
    )


def set_cover(
    db: Session,
    *,
    user_id: uuid.UUID,
    journey_id: uuid.UUID,
    data: bytes,
    content_type: str,
) -> JourneyRead:
    """Define a capa da jornada (do dono): sobe o arquivo no Storage privado,
    grava o caminho e apaga a capa antiga (best-effort). Pode levantar
    InvalidCoverImageError (400), JourneyNotFoundError (404) e os erros de
    Storage (503/502, propagados para a rota).

    O tipo é decidido pelos MAGIC BYTES do conteúdo (images.sniff_image_type),
    nunca pelo Content-Type do cliente (que pode mentir): o mime DETECTADO é a
    fonte da verdade para a extensão do path e o Content-Type de armazenamento.

    Rollback de consistência: o upload ao Storage acontece ANTES do write no
    banco. Se o write falhar, o arquivo recém-subido ficaria órfão no bucket —
    então apagamos o NOVO path e repropagamos, tudo isso ANTES de tocar na capa
    antiga (que só é removida depois de o novo caminho estar persistido)."""
    preparada = images.prepare(data)
    if preparada is None:
        raise InvalidCoverImageError()
    # A capa também sobe sem metadados.
    mime, data = preparada
    ext = _COVER_EXT[mime]
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    old_path = journey.cover_image_path
    path = f"{user_id}/journeys/{journey_id}/cover-{uuid.uuid4().hex}.{ext}"
    storage.upload(path, data, mime)
    try:
        journey_repository.set_cover_path(db, journey=journey, path=path)
    except Exception:
        # O write falhou: não deixa arquivo órfão no bucket e mantém a capa
        # antiga intacta (ela ainda nem foi tocada).
        storage.delete(path)
        raise
    if old_path:
        storage.delete(old_path)
    return _read_with_count(db, user_id=user_id, journey=journey)


def remove_cover(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID
) -> JourneyRead:
    """Remove a capa explícita (a listagem volta ao fallback da primeira foto)."""
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    old_path = journey.cover_image_path
    if old_path:
        journey_repository.set_cover_path(db, journey=journey, path=None)
        storage.delete(old_path)
    return _read_with_count(db, user_id=user_id, journey=journey)


def _activate(
    db: Session, *, user_id: uuid.UUID, journey: Journey, action: str
) -> JourneyRead:
    """Leva a journey para 'active' (start de draft ou resume de paused),
    garantindo que nao haja outra ativa. O indice parcial unico no banco e o
    backstop final caso duas requisicoes corram ao mesmo tempo."""
    _ensure_transition(journey, action)
    if journey_repository.has_active_journey(
        db, user_id=user_id, exclude_journey_id=journey.id
    ):
        raise ActiveJourneyExistsError()
    started_at = journey.started_at or datetime.now(UTC)
    try:
        updated = journey_repository.set_status(
            db, journey=journey, status="active", started_at=started_at
        )
    except IntegrityError as exc:
        db.rollback()
        raise ActiveJourneyExistsError() from exc
    return _read_with_count(db, user_id=user_id, journey=updated)


def start(db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID) -> JourneyRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    return _activate(db, user_id=user_id, journey=journey, action="start")


def resume(db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID) -> JourneyRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    return _activate(db, user_id=user_id, journey=journey, action="resume")


def pause(db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID) -> JourneyRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    _ensure_transition(journey, "pause")
    updated = journey_repository.set_status(db, journey=journey, status="paused")
    return _read_with_count(db, user_id=user_id, journey=updated)


def finish(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, data: JourneyFinish
) -> JourneyRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    _ensure_transition(journey, "finish")
    ended_at = data.ended_at or datetime.now(UTC)
    # Coerência do período: uma jornada não pode terminar ANTES de começar.
    # Compara-se contra o started_at já persistido (fonte da verdade); ambos são
    # UTC-aware (coluna TIMESTAMPTZ; ended_at normalizado por AwareUtcDatetime ou
    # datetime.now(UTC)).
    if journey.started_at is not None and ended_at < journey.started_at:
        raise InvalidJourneyDatesError()
    # Fecha qualquer trecho de GPS ainda aberto no MESMO commit do set_status
    # (uma jornada 'finished' não fica com gravação em aberto).
    journey_repository.close_open_tracks(db, journey_id=journey.id)
    updated = journey_repository.set_status(
        db, journey=journey, status="finished", ended_at=ended_at
    )
    return _read_with_count(db, user_id=user_id, journey=updated)


def _ensure_open(journey: Journey) -> None:
    """Journey 'finished' e terminal: nao recebe novos pontos."""
    if journey.status == "finished":
        raise JourneyClosedError()


def add_existing_memory(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, data: JourneyMemoryAdd
) -> JourneyDetailRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    memory = memory_repository.get_by_id(db, user_id=user_id, memory_id=data.memory_id)
    if journey is None or memory is None:
        raise JourneyNotFoundError()
    _ensure_open(journey)
    # MVP: um ponto em uma journey so. Se a memory ja esta vinculada a qualquer
    # journey ativa, recusa (precisa desvincular antes).
    if journey_repository.get_active_link_for_memory(db, memory_id=memory.id):
        raise MemoryAlreadyInJourneyError()
    try:
        journey_repository.add_memory(
            db,
            journey_id=journey.id,
            memory_id=memory.id,
            position=journey_repository.next_position(db, journey_id=journey.id),
        )
    except IntegrityError as exc:
        db.rollback()
        # Corrida com outro vinculo da mesma memory (uq por memory_id).
        raise MemoryAlreadyInJourneyError() from exc
    return _detail(db, user_id=user_id, journey=journey)


def create_memory_in_journey(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, data: JourneyMemoryCreate
) -> tuple[JourneyDetailRead, uuid.UUID]:
    """Cria a memória já dentro da jornada. Devolve o detalhe e o id da memória
    nova — a rota precisa dele para resolver o LUGAR em segundo plano, como o
    POST /memories faz; sem isso estas memórias nasciam sem cidade nem país e
    só ganhavam lugar se alguém rodasse o backfill à mão."""
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    _ensure_open(journey)

    try:
        memory = memory_repository.create_pending(
            db,
            user_id=user_id,
            title=data.title,
            text=data.text,
            latitude=data.latitude,
            longitude=data.longitude,
            occurred_at=data.occurred_at,
        )
        journey_repository.add_memory_pending(
            db,
            journey_id=journey.id,
            memory_id=memory.id,
            position=journey_repository.next_position(db, journey_id=journey.id),
        )
        db.commit()
    except IntegrityError as exc:
        # Corrida na posicao (uq journey_id+position) entre criacoes simultaneas.
        db.rollback()
        raise JourneyConflictError() from exc
    except Exception:
        db.rollback()
        raise
    return _detail(db, user_id=user_id, journey=journey), memory.id


def unlink_memory(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, memory_id: uuid.UUID
) -> None:
    """Remove a memory da journey SEM apagar a memory (soft-delete do vinculo).
    404 se a journey nao e do usuario ou a memory nao esta vinculada a ela."""
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    link = journey_repository.get_journey_memory(
        db, journey_id=journey.id, memory_id=memory_id
    )
    if link is None:
        raise JourneyLinkNotFoundError()
    journey_repository.unlink_memory(db, link=link)


def reorder_points(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, data: JourneyReorder
) -> JourneyDetailRead:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    rows = journey_repository.list_points(db, journey_id=journey.id, user_id=user_id)
    current_ids = [memory.id for _, memory in rows]
    if set(current_ids) != set(data.memory_ids) or len(current_ids) != len(data.memory_ids):
        raise InvalidJourneyReorderError()
    positions = {memory_id: index + 1 for index, memory_id in enumerate(data.memory_ids)}
    journey_repository.reorder(
        db,
        items=[item for item, _ in rows],
        positions=positions,
    )
    return _detail(db, user_id=user_id, journey=journey)


def delete(db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID) -> None:
    journey = journey_repository.get_journey(db, user_id=user_id, journey_id=journey_id)
    if journey is None:
        raise JourneyNotFoundError()
    # False: outro DELETE igual apagou primeiro, enquanto este esperava a vez.
    # A resposta é a de quem chegou depois.
    if not journey_repository.soft_delete(db, journey=journey):
        raise JourneyNotFoundError()
