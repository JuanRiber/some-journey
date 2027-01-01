"""Contrato de "Apagados recentemente" (`GET /trash`)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.schemas.journey import JourneyStatus

TrashKind = Literal["memory", "journey"]


class TrashItemRead(BaseModel):
    """Uma memória ou uma jornada apagada que ainda pode voltar.

    Os dois tipos vêm na MESMA lista, em ordem de exclusão — é como a pessoa
    procura ("apaguei ontem"), e não em duas abas. `kind` diz qual rota
    restaura: `POST /memories/{id}/restore` ou `POST /journeys/{id}/restore`.

    Traz só o que ajuda a RECONHECER o item numa linha de lista: título e
    começo do texto, a data, o lugar, uma imagem. Não é o detalhe — o detalhe
    de algo apagado não existe; ele volta quando o item volta.

    Campos que só um dos tipos tem vêm nulos no outro (`occurred_at` e
    `place_label` são da memória; `status`, `started_at` e `ended_at`, da
    jornada).
    """

    kind: TrashKind
    id: uuid.UUID
    # Título da memória é opcional: chega "" quando ela não tem. Quem desenha
    # decide o que mostrar no lugar.
    title: str
    # Começo do texto da memória (ou da descrição da jornada), numa linha só.
    excerpt: str | None = None
    occurred_at: datetime | None = None
    place_label: str | None = None
    # O estado em que a jornada estava ao ser apagada. Quem restaura compara
    # com o estado em que ela voltou: "em curso" que volta "em pausa" é a regra
    # de uma jornada em curso por pessoa, e a tela precisa poder dizer isso.
    status: JourneyStatus | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    # URL assinada e temporária: a primeira foto da memória, ou a capa que a
    # pessoa escolheu para a jornada.
    image_url: str | None = None
    deleted_at: datetime
    # Quando o expurgo leva de vez: deleted_at + PURGE_DELETED_AFTER_DAYS.
    purge_at: datetime
