"""Repository dos apagados: quem lê linhas com `deleted_at` para MOSTRAR e para
TRAZER DE VOLTA.

Toda outra consulta do sistema filtra `deleted_at IS NULL` — é a regra que faz
o apagado sumir. "Apagados recentemente" é a exceção, e ela mora inteira aqui
para continuar sendo uma exceção que se acha com um grep: o que lista o que foi
apagado, e o que o traz de volta. (A outra leitura de linhas apagadas é a do
expurgo, em `purge_service`: a que as leva de vez.)

As outras regras continuam valendo. Toda busca que parte do pedido exige
`user_id` (ownership): a lista, as duas leituras `*_for_update` e as duas
`links_deleted_with_*`. As funções auxiliares (`active_positions`,
`positions_waiting_for_journey`, `revive_link`, `restamp_link`,
`revive_tracks`) recebem ids que o serviço acabou de obter por uma dessas
buscas, na mesma transação. E nada aqui comita — quem comita é o serviço, de
uma vez só, para a memória (ou a jornada) e os vínculos voltarem juntos ou não
voltarem.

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
    transação. Por pessoa: a chave são os 4 primeiros bytes do id. Duas contas
    só dividiriam a fila se esses bytes coincidissem, e aí uma esperaria a
    outra por um instante — nada se perde. Quem chama pede ANTES de gravar
    qualquer coisa, para nunca esperar a fila segurando uma linha.

    Quem esperou decide de novo DEPOIS da espera, relendo: o que foi lido antes
    pode ter mudado na mão de quem estava na frente. Isso só funciona porque
    cada comando vê o que já foi gravado (READ COMMITTED, o padrão do
    Postgres); um teste em `tests/test_trash.py` avisa se isso mudar.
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
    índices parciais `ix_*_user_deleted`, que só guardam linhas apagadas. A
    ordem é feita depois de juntar os dois (conferido com EXPLAIN: um Sort
    sobre o Append, não um passeio em ordem pelos índices): cada página lê os
    apagados da pessoa dentro do prazo — uma lista curta por natureza.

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
    # A memória está apagada e já tem o vínculo DELA esperando: o que saiu com
    # ela, da jornada em que estava quando foi apagada.
    memory_has_own_link: bool


def links_deleted_with_memory(
    db: Session, *, user_id: uuid.UUID, memory_id: uuid.UUID, stamp: datetime
) -> list[MemoryLink]:
    """Os vínculos que esperam por ESTA memória (têm o carimbo dela), do mais
    novo para o mais antigo.

    É um só: o que saiu com ela, ou — se ela estava solta — o que uma jornada
    restaurada deixou esperando por ela (ver `restamp_link`). Uma jornada que
    volta nunca põe um segundo na fila (`JourneyLink.memory_has_own_link`):
    com dois, não haveria como saber de qual ela saiu. A ordem é só o
    desempate para o dia em que houver mais de um mesmo assim.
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
    # Com a memória viva `Memory.deleted_at` é NULL, e a comparação não casa.
    dela = aliased(JourneyMemory)
    ja_tem_o_dela = (
        select(dela.id)
        .where(
            dela.memory_id == JourneyMemory.memory_id,
            dela.id != JourneyMemory.id,
            dela.deleted_at == Memory.deleted_at,
        )
        .exists()
    )
    linhas = db.execute(
        select(
            JourneyMemory.id,
            JourneyMemory.memory_id,
            JourneyMemory.position,
            Memory.deleted_at,
            ja_em_jornada,
            ja_tem_o_dela,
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


def positions_waiting_for_journey(
    db: Session, *, journey_id: uuid.UUID, stamp: datetime
) -> set[int]:
    """As posições já prometidas a quem vai voltar COM a jornada apagada: os
    vínculos que têm o carimbo dela — os que estavam no rastro quando ela saiu
    e os que ficaram esperando por ela depois."""
    return set(
        db.scalars(
            select(JourneyMemory.position).where(
                JourneyMemory.journey_id == journey_id,
                JourneyMemory.deleted_at == stamp,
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


def restamp_link(
    db: Session, *, link_id: uuid.UUID, stamp: datetime, position: int
) -> None:
    """Passa o vínculo para o carimbo de QUEM AINDA está apagado.

    Um vínculo só vive com os dois lados vivos. Quando um lado volta e o outro
    continua apagado, o vínculo continua apagado — mas passa a pertencer à
    exclusão do outro lado, para voltar quando ELE voltar. É o que faz a ordem
    das restaurações não importar: jornada antes da memória ou o contrário, a
    parada termina no mesmo lugar.

    `position` é o lugar com que ele fica esperando — o que tinha, ou o fim do
    rastro quando o dele já é de outra parada (quem chama decide).
    """
    db.execute(
        sa_update(JourneyMemory)
        .where(JourneyMemory.id == link_id)
        .values(deleted_at=stamp, position=position)
    )


def revive_tracks(db: Session, *, journey_id: uuid.UUID, stamp: datetime) -> None:
    """Traz de volta os trechos que saíram com a jornada — ENCERRADOS.

    Um trecho que estava aberto volta com fim no instante em que a jornada
    saiu: ninguém gravou nada depois disso. (Ou no próprio começo, se o
    relógio do aparelho estava adiantado e o trecho diz que começou depois:
    um trecho não termina antes de começar.) Voltando aberto, ele ocuparia a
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
            ended_at=func.coalesce(
                JourneyTrack.ended_at, func.greatest(JourneyTrack.started_at, stamp)
            ),
        )
    )
