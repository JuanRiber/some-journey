"""Apagados recentemente: o que foi apagado tem volta enquanto o prazo corre.

Apagar aqui sempre foi marcar `deleted_at`, e o expurgo só leva a linha depois
de `PURGE_DELETED_AFTER_DAYS`. O prazo existe "para o toque errado ter volta" —
e a volta não existia: só mexendo no banco. Este serviço é a volta.

**O que tem volta.** Memórias e jornadas. Não têm: a foto e a música tiradas
uma a uma de uma memória (o arquivo da foto sai do Storage na hora), a fase da
vida (ao ser apagada ela já soltou o que era dela) e o trecho de GPS apagado
sozinho.

**Até quando.** O mesmo corte do expurgo. Entre o prazo vencer e a passada do
expurgo chegar, a linha ainda está no banco — e já não é oferecida nem aceita:
senão a tela diria "some em 0 dias" sobre algo que pode sumir no meio do toque.

**O que volta junto.** A memória nunca perdeu fotos nem músicas (elas não são
marcadas quando a memória sai), então volta inteira. A jornada volta com as
paradas e os trechos que saíram com ela. O vínculo entre as duas só volta
quando os DOIS lados estão vivos; enquanto um continua apagado, o vínculo
espera por ele (ver `trash_repository.restamp_link`).

Nada aqui conhece HTTP: ausência é `MemoryNotFoundError`/`JourneyNotFoundError`
(as mesmas do resto, para a rota responder o mesmo 404) e corrida que o banco
recusou é `RestoreConflictError`.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import settings
from app.core.pagination import encode_cursor
from app.models.journey import Journey
from app.models.memory import Memory
from app.repositories import journey_repository, memory_repository, trash_repository
from app.schemas.journey import JourneyRead
from app.schemas.memory import MemoryRead
from app.schemas.trash import TrashItemRead
from app.services import journey_service, memory_service, purge_service
from app.services.journey_service import JourneyNotFoundError
from app.services.memory_service import MemoryNotFoundError

# Tamanho do trecho de texto numa linha da lista. É para reconhecer, não para
# ler: cabe em duas linhas de celular.
_EXCERPT_CHARS = 160


class RestoreConflictError(Exception):
    """O banco recusou a volta por causa de uma corrida — a rota traduz em 409.

    Acontece quando outra escrita da mesma pessoa ocupou, no mesmo instante, a
    vaga que a volta ia usar (a posição no rastro, a jornada em curso). Tentar
    de novo resolve: a segunda tentativa já enxerga a vaga ocupada."""


def _excerpt(body: str | None) -> str | None:
    """O começo do texto numa linha só; None se não há texto."""
    linha = " ".join((body or "").split())
    if not linha:
        return None
    if len(linha) <= _EXCERPT_CHARS:
        return linha
    return linha[:_EXCERPT_CHARS].rstrip() + "…"


def _expired(deleted_at: datetime | None) -> bool:
    """Apagado há mais que o prazo: já é do expurgo, não tem mais volta."""
    return deleted_at is not None and deleted_at < purge_service.retention_cutoff()


# --- a lista ----------------------------------------------------------------


def list_for_user(
    db: Session,
    *,
    user_id: uuid.UUID,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None = None,
) -> tuple[list[TrashItemRead], str | None]:
    """Página do que a pessoa apagou e ainda pode restaurar, + cursor da próxima.

    As imagens são assinadas em UMA chamada ao Storage para a página inteira
    (primeira foto de cada memória e capa de cada jornada)."""
    linhas = trash_repository.list_deleted(
        db,
        user_id=user_id,
        since=purge_service.retention_cutoff(),
        limit=limit,
        cursor=cursor,
    )
    tem_mais = len(linhas) > limit
    pagina = linhas[:limit]

    # A primeira foto de cada memória: as fotos vêm ordenadas, então a primeira
    # que aparece para cada memória é a capa dela.
    primeira_foto: dict[uuid.UUID, str] = {}
    for foto in memory_repository.list_images_for(
        db, memory_ids=[linha.id for linha in pagina if linha.kind == "memory"]
    ):
        primeira_foto.setdefault(foto.memory_id, foto.image_path)
    caminho = {
        linha.id: primeira_foto.get(linha.id)
        if linha.kind == "memory"
        else linha.cover_image_path
        for linha in pagina
    }
    assinadas = storage.sign_urls([c for c in caminho.values() if c])

    prazo = timedelta(days=settings.PURGE_DELETED_AFTER_DAYS)
    itens = [
        TrashItemRead(
            kind=linha.kind,
            id=linha.id,
            title=linha.title,
            excerpt=_excerpt(linha.body),
            occurred_at=linha.occurred_at,
            place_label=linha.place_label,
            status=linha.status,
            started_at=linha.started_at,
            ended_at=linha.ended_at,
            image_url=assinadas.get(caminho[linha.id] or ""),
            deleted_at=linha.deleted_at,
            purge_at=linha.deleted_at + prazo,
        )
        for linha in pagina
    ]
    proximo = (
        encode_cursor(pagina[-1].deleted_at, pagina[-1].id) if tem_mais else None
    )
    return itens, proximo


# --- restaurar uma memória --------------------------------------------------


def _revive_memory(db: Session, *, user_id: uuid.UUID, memory: Memory) -> None:
    """Tira o `deleted_at` da memória e devolve a parada dela ao rastro.

    Sem commit (quem chama comita tudo junto). Para cada vínculo que saiu com a
    memória:

    - a jornada também está apagada → o vínculo passa a esperar por ELA, com
      o lugar que tinha — ou com o fim do rastro, se esse lugar já é de uma
      parada que estava lá quando a jornada saiu. É a mesma regra de baixo,
      aplicada já: assim o rastro termina igual, volte primeiro a memória ou
      a jornada;
    - a jornada está viva → a parada volta, no lugar que tinha no rastro se ele
      ainda estiver vago. Desfazer na hora não pode reordenar a jornada nem
      mudar o traço no mapa. Se o lugar foi ocupado (o rastro foi reordenado
      nesse meio-tempo), ela vai para o fim.

    Jornada encerrada recebe a parada de volta: a regra é não ganhar ponto
    NOVO, e este já era dela quando o capítulo fechou.
    """
    carimbo = memory.deleted_at
    memory.deleted_at = None
    # Uma memória mora numa jornada só; depois da primeira casa, as demais ficam.
    em_jornada = (
        journey_repository.get_active_link_for_memory(db, memory_id=memory.id)
        is not None
    )
    for vinculo in trash_repository.links_deleted_with_memory(
        db, user_id=user_id, memory_id=memory.id, stamp=carimbo
    ):
        if vinculo.journey_deleted_at is not None:
            prometidas = trash_repository.positions_waiting_for_journey(
                db, journey_id=vinculo.journey_id, stamp=vinculo.journey_deleted_at
            )
            trash_repository.restamp_link(
                db,
                link_id=vinculo.id,
                stamp=vinculo.journey_deleted_at,
                position=(
                    vinculo.position
                    if vinculo.position not in prometidas
                    else max(prometidas) + 1
                ),
            )
            continue
        if em_jornada:
            continue
        ocupadas = trash_repository.active_positions(db, journey_id=vinculo.journey_id)
        posicao = (
            vinculo.position
            if vinculo.position not in ocupadas
            else max(ocupadas) + 1
        )
        trash_repository.revive_link(db, link_id=vinculo.id, position=posicao)
        em_jornada = True


def restore_memory(
    db: Session, *, user_id: uuid.UUID, memory_id: uuid.UUID
) -> MemoryRead:
    """Desfaz a exclusão de uma memória e a devolve como o resto da API a lê.

    De outra pessoa, inexistente, fora do prazo ou já expurgada: o mesmo
    `MemoryNotFoundError`. Memória que JÁ está viva não é erro — devolve ela.
    O app espera mais de um minuto por uma resposta; um pedido que deu certo
    aqui e estourou o relógio do lado de lá é repetido, e a repetição não pode
    dizer "não encontrada" sobre algo que acabou de voltar.
    """
    trash_repository.lock_owner(db, user_id=user_id)
    memory = trash_repository.get_memory_for_update(
        db, user_id=user_id, memory_id=memory_id
    )
    if memory is None or _expired(memory.deleted_at):
        db.rollback()
        raise MemoryNotFoundError()
    if memory.deleted_at is None:
        db.rollback()
    else:
        try:
            _revive_memory(db, user_id=user_id, memory=memory)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise RestoreConflictError() from exc
    return memory_service.get(db, user_id=user_id, memory_id=memory_id)


# --- restaurar uma jornada --------------------------------------------------


def _revive_journey(db: Session, *, user_id: uuid.UUID, journey: Journey) -> None:
    """Tira o `deleted_at` da jornada e traz o que saiu com ela. Sem commit.

    **Estado.** Só uma jornada fica em curso por pessoa. Se esta estava em
    curso e outra começou depois, esta volta em PAUSA: a que volta não derruba
    a que está andando, e a pessoa retoma quando quiser.

    **Paradas.** Cada vínculo que saiu com a jornada:

    - a memória está apagada → o vínculo passa a esperar por ELA. A não ser
      que ela já tenha o vínculo DELA esperando (o que saiu com ela, da
      jornada em que estava quando foi apagada): aí este, mais antigo, não
      entra na disputa — é para aquela jornada que a memória volta;
    - a memória entrou em outra jornada nesse meio-tempo → fica onde está;
    - senão volta, NA POSIÇÃO QUE TINHA — mesmo que sobre um buraco no meio
      (é o lugar de uma memória ainda apagada, que assim pode voltar para ele).
      Só quando duas chegam com a mesma posição a segunda vai para o fim.

    **Trechos.** Voltam encerrados (ver `trash_repository.revive_tracks`).
    """
    carimbo = journey.deleted_at
    if journey.status == "active" and journey_repository.has_active_journey(
        db, user_id=user_id, exclude_journey_id=journey.id
    ):
        journey.status = "paused"
    journey.deleted_at = None

    ocupadas = trash_repository.active_positions(db, journey_id=journey.id)
    de_volta: set[uuid.UUID] = set()
    sem_lugar: list[uuid.UUID] = []
    for vinculo in trash_repository.links_deleted_with_journey(
        db, user_id=user_id, journey_id=journey.id, stamp=carimbo
    ):
        if vinculo.memory_deleted_at is not None:
            if not vinculo.memory_has_own_link:
                trash_repository.restamp_link(
                    db,
                    link_id=vinculo.id,
                    stamp=vinculo.memory_deleted_at,
                    position=vinculo.position,
                )
            continue
        if vinculo.memory_placed or vinculo.memory_id in de_volta:
            continue
        de_volta.add(vinculo.memory_id)
        if vinculo.position in ocupadas:
            sem_lugar.append(vinculo.id)
            continue
        ocupadas.add(vinculo.position)
        trash_repository.revive_link(db, link_id=vinculo.id, position=vinculo.position)
    for link_id in sem_lugar:
        posicao = max(ocupadas, default=0) + 1
        ocupadas.add(posicao)
        trash_repository.revive_link(db, link_id=link_id, position=posicao)

    trash_repository.revive_tracks(db, journey_id=journey.id, stamp=carimbo)


def restore_journey(
    db: Session, *, user_id: uuid.UUID, journey_id: uuid.UUID
) -> JourneyRead:
    """Desfaz a exclusão de uma jornada. Mesmas regras de `restore_memory`:
    um 404 só para tudo o que não pode voltar, e jornada já viva não é erro."""
    trash_repository.lock_owner(db, user_id=user_id)
    journey = trash_repository.get_journey_for_update(
        db, user_id=user_id, journey_id=journey_id
    )
    if journey is None or _expired(journey.deleted_at):
        db.rollback()
        raise JourneyNotFoundError()
    if journey.deleted_at is None:
        db.rollback()
    else:
        try:
            _revive_journey(db, user_id=user_id, journey=journey)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise RestoreConflictError() from exc
    return journey_service.get(db, user_id=user_id, journey_id=journey_id)
