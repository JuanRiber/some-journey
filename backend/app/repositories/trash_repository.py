"""Repository dos apagados: o ÚNICO lugar que lê linhas com `deleted_at`.

Toda outra consulta do sistema filtra `deleted_at IS NULL` — é a regra que faz
o apagado sumir. "Apagados recentemente" é a exceção, e ela mora inteira aqui
para continuar sendo uma exceção que se acha com um grep: o que lista o que foi
apagado, e o que o traz de volta.

As outras regras continuam valendo: toda busca exige `user_id` (ownership), e
nada aqui comita — quem comita é o serviço, de uma vez só, para a memória (ou a
jornada) e os vínculos voltarem juntos ou não voltarem.

**Como se sabe o que saiu JUNTO.** Apagar uma jornada marca os vínculos e os
trechos dela na mesma transação, e `now()` no Postgres é o início da transação:
jornada, vínculos e trechos ficam com o MESMO `deleted_at`. O mesmo vale para a
memória e o vínculo dela. Esse instante é o carimbo de quem está segurando cada
vínculo apagado, e é por igualdade com ele que a volta acha o que trazer — sem
coluna nova, e valendo também para o que já estava apagado antes de isto
existir. Um vínculo desfeito à mão tem o carimbo da própria remoção: não casa
com o de ninguém, e por isso nunca volta sozinho.
"""

import uuid
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import (
    DateTime,
    Integer,
    Text,
    cast,
    func,
    literal_column,
    null,
    select,
    tuple_,
)
from sqlalchemy import update as sa_update
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session, aliased

from app.models.journey import Journey, JourneyMemory
from app.models.memory import Memory
from app.models.track import JourneyTrack

# Quanto do texto sai do banco para virar o trecho da lista. O trecho mostrado
# é bem menor; a folga é para o que se perde ao juntar quebras de linha.
_BODY_CHARS = 600

# Primeiro dos dois inteiros da trava consultiva ("SJ"). Separa esta fila de
# qualquer outra trava consultiva que o sistema venha a ter.
_LOCK_SPACE = 0x534A


def lock_owner(db: Session, *, user_id: uuid.UUID) -> None:
    """Põe a transação na fila de apagar/restaurar DESTA pessoa.

    Restaurar decide olhando o outro lado ("a jornada desta memória está
    viva?") e só depois grava o vínculo; apagar marca os vínculos vivos e só
    depois a linha. Correndo juntos para a mesma pessoa, cada um decidia sobre
    um estado que o outro estava mudando, e sobrava um vínculo VIVO apontando
    para uma jornada (ou memória) apagada: a memória sumia do mapa e não
    entrava em outra jornada.

    A trava é consultiva (`pg_advisory_xact_lock`): não trava linha nenhuma,
    só faz quem a pede esperar quem a tem, e é solta sozinha no fim da
    transação. Por pessoa — ninguém espera por causa de outra conta. Quem chama
    pede ANTES de gravar qualquer coisa, para nunca esperar a fila segurando
    uma linha.
    """
    chave = int.from_bytes(user_id.bytes[:4], "big", signed=True)
    # Os casts escolhem a variante (int4, int4) da função sem depender de como
    # o driver tipa um inteiro pequeno.
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                cast(_LOCK_SPACE, Integer), cast(chave, Integer)
            )
        )
    )


# --- a lista ----------------------------------------------------------------


def list_deleted(
    db: Session,
    *,
    user_id: uuid.UUID,
    since: datetime,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None = None,
) -> list[Row]:
    """Memórias e jornadas apagadas desde `since`, da exclusão mais recente
    para a mais antiga, numa lista só.

    Mesmo contrato de keyset das outras listagens: ordena por (deleted_at DESC,
    id DESC), busca `limit + 1` linhas (a extra avisa que há próxima página) e
    `cursor` é o par do fim da página anterior. Os dois SELECTs saem pelos
    índices parciais `ix_*_user_deleted`, que só guardam linhas apagadas.

    Colunas: kind, id, title, body, occurred_at, place_label, status,
    started_at, ended_at, cover_image_path, deleted_at.
    """
    sem_data = cast(null(), DateTime(timezone=True))
    sem_texto = cast(null(), Text)
    memorias = select(
        literal_column("'memory'").label("kind"),
        Memory.id.label("id"),
        Memory.title.label("title"),
        func.left(Memory.text, _BODY_CHARS).label("body"),
        Memory.occurred_at.label("occurred_at"),
        Memory.place_label.label("place_label"),
        sem_texto.label("status"),
        sem_data.label("started_at"),
        sem_data.label("ended_at"),
        sem_texto.label("cover_image_path"),
        Memory.deleted_at.label("deleted_at"),
    ).where(
        Memory.user_id == user_id,
        Memory.deleted_at.is_not(None),
        Memory.deleted_at >= since,
    )
    jornadas = select(
        literal_column("'journey'"),
        Journey.id,
        Journey.title,
        func.left(Journey.description, _BODY_CHARS),
        sem_data,
        sem_texto,
        Journey.status,
        Journey.started_at,
        Journey.ended_at,
        Journey.cover_image_path,
        Journey.deleted_at,
    ).where(
        Journey.user_id == user_id,
        Journey.deleted_at.is_not(None),
        Journey.deleted_at >= since,
    )
    apagados = memorias.union_all(jornadas).subquery("apagados")
    stmt = select(apagados).order_by(
        apagados.c.deleted_at.desc(), apagados.c.id.desc()
    )
    if cursor is not None:
        stmt = stmt.where(
            tuple_(apagados.c.deleted_at, apagados.c.id) < tuple_(*cursor)
        )
    return list(db.execute(stmt.limit(limit + 1)))


# --- a volta: o alvo --------------------------------------------------------


def get_memory_for_update(
    db: Session, *, user_id: uuid.UUID, memory_id: uuid.UUID
) -> Memory | None:
    """A memória da pessoa, apagada OU NÃO, travada até o fim da transação.

    A trava é o que separa a volta do expurgo: os dois querem a mesma linha, e
    quem chega depois espera. Se o expurgo chegou antes, a linha já não existe
    quando esta consulta anda (None). `populate_existing` garante que o que se
    lê é a linha como ficou DEPOIS da espera, e não uma cópia da sessão.
    """
    return db.scalar(
        select(Memory)
        .where(Memory.id == memory_id, Memory.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def get_journey_for_update(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID
) -> Journey | None:
    """A jornada da pessoa, apagada OU NÃO, travada (ver a irmã, acima)."""
    return db.scalar(
        select(Journey)
        .where(Journey.id == journey_id, Journey.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


# --- a volta: os vínculos ---------------------------------------------------


class MemoryLink(NamedTuple):
    """Um vínculo que saiu com a memória, e o estado da jornada dele."""

    id: uuid.UUID
    journey_id: uuid.UUID
    position: int
    journey_deleted_at: datetime | None


class JourneyLink(NamedTuple):
    """Um vínculo que saiu com a jornada, e o estado da memória dele."""

    id: uuid.UUID
    memory_id: uuid.UUID
    position: int
    memory_deleted_at: datetime | None
    # A memória já está em algum vínculo ATIVO (uma memória mora numa jornada só).
    memory_placed: bool


def links_deleted_with_memory(
    db: Session, *, user_id: uuid.UUID, memory_id: uuid.UUID, stamp: datetime
) -> list[MemoryLink]:
    """Os vínculos que a exclusão DESTA memória apagou (mesmo carimbo), do mais
    novo para o mais antigo.

    Quase sempre é um só. Pode haver mais quando uma jornada restaurada
    devolveu a esta memória um vínculo antigo (ver `restamp_link`); o mais novo
    é a jornada em que ela estava quando foi apagada.
    """
    linhas = db.execute(
        select(
            JourneyMemory.id,
            JourneyMemory.journey_id,
            JourneyMemory.position,
            Journey.deleted_at,
        )
        .join(Journey, Journey.id == JourneyMemory.journey_id)
        .where(
            JourneyMemory.memory_id == memory_id,
            JourneyMemory.deleted_at == stamp,
            Journey.user_id == user_id,
        )
        .order_by(JourneyMemory.created_at.desc(), JourneyMemory.id.desc())
    )
    return [MemoryLink(*linha) for linha in linhas]


def links_deleted_with_journey(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID, stamp: datetime
) -> list[JourneyLink]:
    """Os vínculos que a exclusão DESTA jornada apagou (mesmo carimbo), na
    ordem do rastro."""
    outro = aliased(JourneyMemory)
    ja_em_jornada = (
        select(outro.id)
        .where(outro.memory_id == JourneyMemory.memory_id, outro.deleted_at.is_(None))
        .exists()
    )
    linhas = db.execute(
        select(
            JourneyMemory.id,
            JourneyMemory.memory_id,
            JourneyMemory.position,
            Memory.deleted_at,
            ja_em_jornada,
        )
        .join(Memory, Memory.id == JourneyMemory.memory_id)
        .where(
            JourneyMemory.journey_id == journey_id,
            JourneyMemory.deleted_at == stamp,
            Memory.user_id == user_id,
        )
        .order_by(JourneyMemory.position, JourneyMemory.created_at, JourneyMemory.id)
    )
    return [JourneyLink(*linha) for linha in linhas]


def active_positions(db: Session, *, journey_id: uuid.UUID) -> set[int]:
    """As posições do rastro que já têm dono (vínculos ativos da jornada)."""
    return set(
        db.scalars(
            select(JourneyMemory.position).where(
                JourneyMemory.journey_id == journey_id,
                JourneyMemory.deleted_at.is_(None),
            )
        )
    )


# As três escritas abaixo são UPDATEs diretos, não atributos do ORM, de
# propósito: o expurgo pode levar a linha entre a leitura e a escrita (ela era
# de uma jornada já vencida), e um UPDATE que não acha a linha simplesmente não
# faz nada — o ORM, esperando alterar uma, levantaria erro.


def revive_link(db: Session, *, link_id: uuid.UUID, position: int) -> None:
    """Traz o vínculo de volta ao rastro, na posição dada."""
    db.execute(
        sa_update(JourneyMemory)
        .where(JourneyMemory.id == link_id)
        .values(deleted_at=None, position=position)
    )


def restamp_link(db: Session, *, link_id: uuid.UUID, stamp: datetime) -> None:
    """Passa o vínculo para o carimbo de QUEM AINDA está apagado.

    Um vínculo só vive com os dois lados vivos. Quando um lado volta e o outro
    continua apagado, o vínculo continua apagado — mas passa a pertencer à
    exclusão do outro lado, para voltar quando ELE voltar. É o que faz a ordem
    das restaurações não importar: jornada antes da memória ou o contrário, a
    parada termina no mesmo lugar.
    """
    db.execute(
        sa_update(JourneyMemory)
        .where(JourneyMemory.id == link_id)
        .values(deleted_at=stamp)
    )


def revive_tracks(db: Session, *, journey_id: uuid.UUID, stamp: datetime) -> None:
    """Traz de volta os trechos que saíram com a jornada — ENCERRADOS.

    Um trecho que estava aberto volta com fim no instante em que a jornada
    saiu: ninguém gravou nada depois disso. Voltando aberto, ele ocuparia a
    vaga do índice único de "um trecho aberto por jornada", e a próxima
    gravação bateria em 409 sem que nada estivesse gravando. Trecho apagado à
    mão antes da jornada tem outro carimbo e fica onde está.
    """
    db.execute(
        sa_update(JourneyTrack)
        .where(
            JourneyTrack.journey_id == journey_id,
            JourneyTrack.deleted_at == stamp,
        )
        .values(
            deleted_at=None,
            ended_at=func.coalesce(JourneyTrack.ended_at, stamp),
        )
    )
