"""Repository de Memórias: acesso a dados da tabela 'memories'.

Recebe sempre uma Session pronta (de get_db). Camada fina que sabe falar com o
banco — inclusive a parte ESPACIAL (PostGIS) e o ownership/soft delete.

Regras de ouro aplicadas aqui:
- Toda busca filtra por user_id (ownership) E por deleted_at IS NULL (soft delete).
- A localização é guardada como POINT(longitude, latitude) — longitude PRIMEIRO.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from geoalchemy2 import Geometry
from sqlalchemy import cast, func, or_, select, tuple_
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from app.domain.location import Location
from app.models.journey import Journey, JourneyMemory
from app.models.memory import Memory, MemoryImage, MemoryMusic
from app.repositories import trash_repository

# bbox geográfico no formato (min_lng, min_lat, max_lng, max_lat) em WGS84.
Bbox = tuple[float, float, float, float]


def _bbox_filter(bbox: Bbox):
    """Recorta por uma janela retangular (viewport do mapa). Casta a coluna
    GEOGRAPHY para GEOMETRY e usa ST_Intersects com um envelope SRID 4326."""
    min_lng, min_lat, max_lng, max_lat = bbox
    envelope = func.ST_MakeEnvelope(min_lng, min_lat, max_lng, max_lat, 4326)
    return func.ST_Intersects(cast(Memory.location, Geometry), envelope)


def in_phase(phase_id: uuid.UUID):
    """A memória está na fase quando foi MARCADA nela ou quando está numa
    jornada marcada nela.

    É a regra da lente (ver `app.domain.life_phase`): quem marca "Intercâmbio"
    numa jornada espera ver as lembranças dela ao filtrar por "Intercâmbio",
    sem ter de marcar uma por uma. Só contam vínculo e jornada ATIVOS — a
    memória que saiu da jornada deixa de herdar a fase dela.
    """
    via_jornada = (
        select(JourneyMemory.id)
        .join(Journey, Journey.id == JourneyMemory.journey_id)
        .where(
            JourneyMemory.memory_id == Memory.id,
            JourneyMemory.deleted_at.is_(None),
            Journey.deleted_at.is_(None),
            Journey.life_phase_id == phase_id,
        )
        .exists()
    )
    return or_(Memory.life_phase_id == phase_id, via_jornada)


def created_day():
    """O DIA em que a memória foi registrada — a unidade do "dias no app".

    Uma expressão só, usada pela contagem do Perfil, pela lista de dias e pelo
    filtro `created_on`: se cada um calculasse o dia do seu jeito, o quadrado
    diria 12 dias e a lista mostraria 11."""
    return func.date(Memory.created_at)


@dataclass(frozen=True)
class MemoryFilter:
    """Os recortes da coleção — cada número do Perfil abre um deles.

    `city` sozinha junta as homônimas de países diferentes; quem vem da lista
    de cidades manda também `country_code`, que separa Valencia de Valencia.
    Tudo opcional e combinável: o filtro vazio é a coleção inteira."""

    city: str | None = None
    country_code: str | None = None
    has_images: bool = False
    created_on: date | None = None

    def clauses(self) -> list:
        out = []
        if self.city is not None:
            out.append(Memory.city == self.city)
        if self.country_code is not None:
            out.append(Memory.country_code == self.country_code.upper())
        if self.has_images:
            out.append(
                select(MemoryImage.id)
                .where(
                    MemoryImage.memory_id == Memory.id,
                    MemoryImage.deleted_at.is_(None),
                )
                .exists()
            )
        if self.created_on is not None:
            out.append(created_day() == self.created_on)
        return out


def _point(latitude: float, longitude: float):
    """POINT(longitude latitude) geography. O texto WKT vai como PARÂMETRO
    vinculado (não é concatenado no SQL) e lat/long são floats já validados —
    portanto não há risco de injeção. Atenção à ordem: longitude primeiro."""
    return func.ST_GeogFromText(f"SRID=4326;POINT({longitude} {latitude})")


def create(
    db: Session,
    *,
    user_id: uuid.UUID,
    title: str,
    text: str,
    latitude: float,
    longitude: float,
    occurred_at: datetime,
    life_phase_id: uuid.UUID | None = None,
) -> Memory:
    memory = Memory(
        user_id=user_id,
        title=title,
        text=text,
        location=_point(latitude, longitude),
        occurred_at=occurred_at,
        life_phase_id=life_phase_id,
    )
    db.add(memory)
    db.commit()
    db.refresh(memory)
    return memory


def create_pending(
    db: Session,
    *,
    user_id: uuid.UUID,
    title: str,
    text: str,
    latitude: float,
    longitude: float,
    occurred_at: datetime,
) -> Memory:
    """Cria uma memoria na sessao atual sem commit.

    Usado por fluxos compostos que precisam persistir memory + outro vinculo de
    forma atomica, com um unico commit no service.
    """
    memory = Memory(
        user_id=user_id,
        title=title,
        text=text,
        location=_point(latitude, longitude),
        occurred_at=occurred_at,
    )
    db.add(memory)
    db.flush()
    db.refresh(memory)
    return memory


def get_by_id(db: Session, *, user_id: uuid.UUID, memory_id: uuid.UUID) -> Memory | None:
    """Memória do usuário, não apagada. None se não existe ou não é dele — o
    endpoint traduz None em 404 (sem revelar a existência de dado de outro)."""
    return db.scalar(
        select(Memory).where(
            Memory.id == memory_id,
            Memory.user_id == user_id,
            Memory.deleted_at.is_(None),
        )
    )


def list_by_user(
    db: Session,
    *,
    user_id: uuid.UUID,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None = None,
    life_phase_id: uuid.UUID | None = None,
    filtro: MemoryFilter | None = None,
) -> list[Memory]:
    """Página de memórias ativas do usuário, da mais recente para a mais antiga.

    Paginação por KEYSET (não offset): ordena por (occurred_at DESC, id DESC) —
    o id é o desempate que torna a ordem TOTAL e estável, sem o qual duas
    memórias com o mesmo occurred_at poderiam trocar de lugar entre requisições
    e o cursor pularia/duplicaria linhas.

    Busca `limit + 1` linhas de propósito: a linha extra é o sinal de que existe
    próxima página (quem chama corta em `limit` e usa a última como cursor). Com
    `cursor = (occurred_at, id)` da página anterior, filtramos as linhas que vêm
    DEPOIS dela na ordem DESC — ou seja, cujo par (occurred_at, id) é MENOR que o
    do cursor. Usamos comparação de tupla (row-value) `tuple_(...) < tuple_(...)`,
    que o Postgres avalia lexicograficamente (occurred_at < c_ts OR (occurred_at
    = c_ts AND id < c_id)) e resolve pelo índice ix_memories_user_occurred.

    `life_phase_id` recorta pela fase (regra em [in_phase]) e `filtro` pelos
    recortes da coleção ([MemoryFilter]). O keyset continua valendo: filtro só
    tira linhas, não muda a ordem de quem fica.
    """
    stmt = (
        select(Memory)
        .where(Memory.user_id == user_id, Memory.deleted_at.is_(None))
        .order_by(Memory.occurred_at.desc(), Memory.id.desc())
    )
    if cursor is not None:
        cursor_ts, cursor_id = cursor
        stmt = stmt.where(
            tuple_(Memory.occurred_at, Memory.id) < tuple_(cursor_ts, cursor_id)
        )
    if life_phase_id is not None:
        stmt = stmt.where(in_phase(life_phase_id))
    if filtro is not None:
        stmt = stmt.where(*filtro.clauses())
    return list(db.scalars(stmt.limit(limit + 1)))


def list_loose(
    db: Session,
    *,
    user_id: uuid.UUID,
    bbox: Bbox | None = None,
    life_phase_id: uuid.UUID | None = None,
) -> list[Memory]:
    """Memórias "soltas": ativas e SEM vínculo ativo em nenhuma jornada — os pins
    isolados do mapa. bbox opcional recorta pela viewport; `life_phase_id`, pela
    fase (solta não tem jornada de quem herdar, então vale só a marcação dela)."""
    has_active_link = (
        select(JourneyMemory.id)
        .where(
            JourneyMemory.memory_id == Memory.id,
            JourneyMemory.deleted_at.is_(None),
        )
        .exists()
    )
    stmt = (
        select(Memory)
        .where(
            Memory.user_id == user_id,
            Memory.deleted_at.is_(None),
            ~has_active_link,
        )
        # id como desempate: ordem determinística mesmo com occurred_at iguais.
        .order_by(Memory.occurred_at.desc(), Memory.id.desc())
    )
    if bbox is not None:
        stmt = stmt.where(_bbox_filter(bbox))
    if life_phase_id is not None:
        stmt = stmt.where(Memory.life_phase_id == life_phase_id)
    return list(db.scalars(stmt))


def update(
    db: Session,
    *,
    memory: Memory,
    title: str | None = None,
    text: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    occurred_at: datetime | None = None,
    reset_place: bool = False,
) -> Memory:
    """Atualização parcial de uma memória já carregada (e do dono). Só altera os
    campos passados; latitude/longitude vêm juntas e viram um novo POINT.

    `reset_place=True` (a memória MUDOU de lugar) apaga o lugar resolvido —
    cidade, país, rótulo, fuso — e zera `geocoded_at`, pondo a memória de volta
    na fila do backfill. Sem isso ela continuaria dizendo "Fortaleza" depois de
    ir para Lisboa, e o Passaporte contaria o lugar errado para sempre: o
    `geocoded_at` preenchido a deixava fora da fila."""
    if title is not None:
        memory.title = title
    if text is not None:
        memory.text = text
    if occurred_at is not None:
        memory.occurred_at = occurred_at
    if latitude is not None and longitude is not None:
        memory.location = _point(latitude, longitude)
        if reset_place:
            # Um Location só com as coordenadas: tudo nulo, menos o geohash,
            # que é derivado do ponto novo.
            vazio = Location(latitude=latitude, longitude=longitude)
            for column, value in vazio.to_columns().items():
                setattr(memory, column, value)
    db.commit()
    db.refresh(memory)
    return memory


def set_location(db: Session, *, memory: Memory, location: "Location") -> Memory:
    """Grava o Value Object de lugar nas colunas achatadas de `memories`.

    Este é o ÚNICO lugar do sistema que conhece o mapeamento objeto↔colunas
    (contraparte de `Location.to_columns`). Service e rotas falam só em `Location`.
    """
    for column, value in location.to_columns().items():
        setattr(memory, column, value)
    db.commit()
    db.refresh(memory)
    return memory


# --- Fotos da memória (memory_images) --------------------------------------


def add_image(
    db: Session, *, memory_id: uuid.UUID, image_path: str, position: int
) -> MemoryImage:
    image = MemoryImage(memory_id=memory_id, image_path=image_path, position=position)
    db.add(image)
    db.commit()
    db.refresh(image)
    return image


def list_images(db: Session, *, memory_id: uuid.UUID) -> list[MemoryImage]:
    """Fotos ativas de uma memória, na ordem (position, depois created_at)."""
    return list(
        db.scalars(
            select(MemoryImage)
            .where(MemoryImage.memory_id == memory_id, MemoryImage.deleted_at.is_(None))
            .order_by(MemoryImage.position, MemoryImage.created_at)
        )
    )


def list_images_for(
    db: Session, *, memory_ids: list[uuid.UUID]
) -> list[MemoryImage]:
    """Fotos ativas de VÁRIAS memórias (para assinar em lote na listagem)."""
    if not memory_ids:
        return []
    return list(
        db.scalars(
            select(MemoryImage)
            .where(
                MemoryImage.memory_id.in_(memory_ids),
                MemoryImage.deleted_at.is_(None),
            )
            .order_by(MemoryImage.position, MemoryImage.created_at)
        )
    )


def get_image(
    db: Session, *, memory_id: uuid.UUID, image_id: uuid.UUID
) -> MemoryImage | None:
    return db.scalar(
        select(MemoryImage).where(
            MemoryImage.id == image_id,
            MemoryImage.memory_id == memory_id,
            MemoryImage.deleted_at.is_(None),
        )
    )


def count_images(db: Session, *, memory_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count(MemoryImage.id)).where(
                MemoryImage.memory_id == memory_id,
                MemoryImage.deleted_at.is_(None),
            )
        )
        or 0
    )


def next_image_position(db: Session, *, memory_id: uuid.UUID) -> int:
    highest = db.scalar(
        select(func.max(MemoryImage.position)).where(
            MemoryImage.memory_id == memory_id,
            MemoryImage.deleted_at.is_(None),
        )
    )
    return (highest or 0) + 1


def soft_delete_image(db: Session, *, image: MemoryImage) -> None:
    image.deleted_at = func.now()
    db.commit()


def soft_delete(db: Session, *, memory: Memory) -> bool:
    """Soft delete: marca deleted_at = now(). A linha permanece no banco.

    Também soft-deleta o vínculo ativo da memória com qualquer jornada, no mesmo
    commit (espelha journey_repository.soft_delete). Sem isso o link órfão segue
    "ocupando o slot" no índice parcial uq_journey_memories_position_active — e
    um reorder posterior dos pontos restantes colide nesse slot, estourando
    IntegrityError (→ 500) numa jornada que nem tem mais essa memória.

    Memória e vínculo ficam com o MESMO `deleted_at` (um `now()` por
    transação): é por esse carimbo que "Apagados recentemente" sabe qual
    vínculo trazer de volta com ela (ver trash_repository). E apagar entra na
    fila da pessoa antes de marcar qualquer coisa, para nunca correr junto com
    uma restauração dela (`lock_owner`).

    Devolve False, sem gravar nada, se a memória JÁ estava apagada quando a
    vez chegou. Quem chama leu a memória viva ANTES da fila; outro DELETE igual
    (toque duplo, dois aparelhos) pode ter passado na frente. Carimbar de novo
    daria à memória um instante e ao vínculo outro — e restaurar a traria fora
    da jornada, com o vínculo esperando um carimbo que ninguém mais tem. Por
    isso a decisão é refeita DEPOIS da fila, numa leitura nova.
    """
    trash_repository.lock_owner(db, user_id=memory.user_id)
    if get_by_id(db, user_id=memory.user_id, memory_id=memory.id) is None:
        db.rollback()
        return False
    memory.deleted_at = func.now()
    db.execute(
        sa_update(JourneyMemory)
        .where(
            JourneyMemory.memory_id == memory.id,
            JourneyMemory.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )
    db.commit()
    return True


# --- Música ----------------------------------------------------------------


def add_music(
    db: Session,
    *,
    memory_id: uuid.UUID,
    data: dict,
    position: int,
) -> MemoryMusic:
    """Anexa uma faixa. A unicidade (mesma faixa duas vezes) é do índice."""
    track = MemoryMusic(memory_id=memory_id, position=position, **data)
    db.add(track)
    db.commit()
    db.refresh(track)
    return track


def list_music(db: Session, *, memory_id: uuid.UUID) -> list[MemoryMusic]:
    """As faixas ativas de uma memória, na ordem em que foram anexadas."""
    return list(
        db.scalars(
            select(MemoryMusic)
            .where(
                MemoryMusic.memory_id == memory_id,
                MemoryMusic.deleted_at.is_(None),
            )
            .order_by(MemoryMusic.position, MemoryMusic.created_at)
        )
    )


def list_music_for(
    db: Session, *, memory_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[MemoryMusic]]:
    """As faixas de VÁRIAS memórias de uma vez.

    Existe para a listagem não cair em N+1: uma página de 30 memórias faria 30
    consultas se cada uma buscasse as próprias faixas."""
    if not memory_ids:
        return {}
    linhas = db.scalars(
        select(MemoryMusic)
        .where(
            MemoryMusic.memory_id.in_(memory_ids),
            MemoryMusic.deleted_at.is_(None),
        )
        .order_by(MemoryMusic.position, MemoryMusic.created_at)
    )
    saida: dict[uuid.UUID, list[MemoryMusic]] = {}
    for linha in linhas:
        saida.setdefault(linha.memory_id, []).append(linha)
    return saida


def get_music(
    db: Session, *, memory_id: uuid.UUID, music_id: uuid.UUID
) -> MemoryMusic | None:
    return db.scalars(
        select(MemoryMusic).where(
            MemoryMusic.id == music_id,
            MemoryMusic.memory_id == memory_id,
            MemoryMusic.deleted_at.is_(None),
        )
    ).first()


def find_music_track(
    db: Session, *, memory_id: uuid.UUID, provider: str, external_id: str
) -> MemoryMusic | None:
    """A mesma faixa já anexada a esta memória, se houver."""
    return db.scalars(
        select(MemoryMusic).where(
            MemoryMusic.memory_id == memory_id,
            MemoryMusic.provider == provider,
            MemoryMusic.external_id == external_id,
            MemoryMusic.deleted_at.is_(None),
        )
    ).first()


def count_music(db: Session, *, memory_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(MemoryMusic)
            .where(
                MemoryMusic.memory_id == memory_id,
                MemoryMusic.deleted_at.is_(None),
            )
        )
        or 0
    )


def next_music_position(db: Session, *, memory_id: uuid.UUID) -> int:
    maior = db.scalar(
        select(func.max(MemoryMusic.position)).where(
            MemoryMusic.memory_id == memory_id,
            MemoryMusic.deleted_at.is_(None),
        )
    )
    return (maior or 0) + 1


def soft_delete_music(db: Session, *, track: MemoryMusic) -> None:
    track.deleted_at = func.now()
    db.commit()
