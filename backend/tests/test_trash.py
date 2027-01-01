"""Apagados recentemente: o que foi apagado tem volta enquanto o prazo corre.

Apagar aqui sempre foi marcar `deleted_at`, e o expurgo só leva a linha depois
de `PURGE_DELETED_AFTER_DAYS`. O prazo existe "para o toque errado ter volta" —
e a volta não existia: só mexendo no banco. Estes testes prendem a volta:

- a LISTA do que ainda pode voltar (`GET /trash`), só memórias e jornadas, só
  as da pessoa, só dentro do prazo;
- RESTAURAR uma memória ou uma jornada, e o que volta junto de cada uma;
- o vínculo entre as duas, que só volta quando os dois lados estão vivos — em
  qualquer ordem em que a pessoa restaure;
- e a corrida com o expurgo, que não pode apagar as fotos de uma memória que
  acabou de voltar.
"""

import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import settings
from app.db.session import engine as app_engine
from app.models.journey import Journey, JourneyMemory
from app.models.memory import Memory, MemoryImage
from app.models.track import JourneyTrack
from app.models.user import User
from app.repositories import journey_repository, memory_repository, trash_repository
from app.services import purge_service, trash_service

_PONTO = {"latitude": -3.7, "longitude": -38.5, "recorded_at": "2026-05-01T12:00:00Z"}


@pytest.fixture(autouse=True)
def cofre(monkeypatch):
    """Storage de mentira: assina qualquer caminho e anota o que mandaram apagar."""
    removidos: list[str] = []
    monkeypatch.setattr(storage, "enabled", lambda: True)
    monkeypatch.setattr(storage, "delete", lambda *a, **k: None)
    monkeypatch.setattr(storage, "remove", lambda path: removidos.append(path) or True)
    monkeypatch.setattr(storage, "sign_url", lambda path, ttl=None: f"https://s/{path}")
    monkeypatch.setattr(
        storage, "sign_urls", lambda paths, ttl=None: {p: f"https://s/{p}" for p in paths}
    )
    return removidos


def _memoria(client, h, **over) -> str:
    corpo = {
        "text": "x",
        "latitude": -3.73,
        "longitude": -38.52,
        "occurred_at": "2026-05-01T12:00:00Z",
    }
    corpo.update(over)
    r = client.post("/memories", headers=h, json=corpo)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _jornada(client, h, *, start: bool = False, **over) -> str:
    corpo = {"title": "Litoral"}
    corpo.update(over)
    r = client.post("/journeys", headers=h, json=corpo)
    assert r.status_code == 201, r.text
    jid = r.json()["id"]
    if start:
        assert client.post(f"/journeys/{jid}/start", headers=h).status_code == 200
    return jid


def _por_no_rastro(client, h, jid: str, *memorias: str) -> None:
    for mid in memorias:
        r = client.post(f"/journeys/{jid}/points", headers=h, json={"memory_id": mid})
        assert r.status_code == 200, r.text


def _rastro(client, h, jid: str) -> list[tuple[str, int]]:
    """As paradas da jornada, na ordem: (memória, posição)."""
    r = client.get(f"/journeys/{jid}", headers=h)
    assert r.status_code == 200, r.text
    return [(p["memory_id"], p["position"]) for p in r.json()["points"]]


def _soltas(client, h) -> set[str]:
    return {p["memory_id"] for p in client.get("/map", headers=h).json()["loose_points"]}


def _foto(db_session, memoria_id: str, caminho: str, position: int = 1) -> None:
    db_session.add(
        MemoryImage(
            memory_id=uuid.UUID(memoria_id), image_path=caminho, position=position
        )
    )
    db_session.commit()


def _envelhecer(db_session, tabela: str, dias: int, so: str | None = None) -> None:
    """Faz o que foi apagado parecer apagado há `dias` — tudo, ou `so` uma linha."""
    db_session.execute(
        text(
            f"UPDATE {tabela} SET deleted_at = now() - make_interval(days => :d) "
            "WHERE deleted_at IS NOT NULL AND (CAST(:so AS uuid) IS NULL OR id = :so)"
        ),
        {"d": dias, "so": so},
    )
    db_session.commit()


def _lixeira(client, h, **params) -> list[dict]:
    r = client.get("/trash", headers=h, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _instante(iso: str) -> datetime:
    """O instante, seja qual for o fuso em que o banco o devolveu: a API
    responde com o deslocamento da sessão do Postgres, e o app lê em UTC."""
    return datetime.fromisoformat(iso)


@contextmanager
def _sql_da_app():
    """Os comandos que a app manda ao banco enquanto o bloco roda, na ordem."""
    comandos: list[str] = []

    def anotar(conn, cursor, statement, parameters, context, executemany):
        comandos.append(" ".join(statement.split()))

    event.listen(app_engine, "before_cursor_execute", anotar)
    try:
        yield comandos
    finally:
        event.remove(app_engine, "before_cursor_execute", anotar)


def _primeiro(comandos: list[str], trecho: str) -> int:
    """Posição do primeiro comando que contém `trecho` (falha se não houver)."""
    achados = [i for i, c in enumerate(comandos) if trecho in c]
    assert achados, f"nenhum comando com {trecho!r} em:\n" + "\n".join(comandos)
    return achados[0]


# --- a lista ----------------------------------------------------------------


def test_sem_nada_apagado_a_lista_e_vazia(client, auth_headers):
    h = auth_headers()
    _memoria(client, h)

    r = client.get("/trash", headers=h)

    assert r.status_code == 200
    assert r.json() == []
    assert "x-next-cursor" not in r.headers


def test_sem_sessao_nao_ha_lista(client):
    assert client.get("/trash").status_code == 401


def test_memoria_e_jornada_apagadas_aparecem_da_mais_recente_para_a_mais_antiga(
    client, auth_headers
):
    h = auth_headers()
    mid = _memoria(client, h, title="Praia")
    jid = _jornada(client, h, title="Litoral")
    client.delete(f"/memories/{mid}", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)

    itens = _lixeira(client, h)

    assert [(i["kind"], i["id"], i["title"]) for i in itens] == [
        ("journey", jid, "Litoral"),
        ("memory", mid, "Praia"),
    ]


def test_o_que_esta_vivo_e_o_que_e_de_outra_pessoa_ficam_de_fora(client, auth_headers):
    ana, bia = auth_headers(), auth_headers()
    _memoria(client, ana)  # viva
    apagada = _memoria(client, ana)
    client.delete(f"/memories/{apagada}", headers=ana)
    da_bia = _jornada(client, bia)
    client.delete(f"/journeys/{da_bia}", headers=bia)

    assert [i["id"] for i in _lixeira(client, ana)] == [apagada]
    assert [i["id"] for i in _lixeira(client, bia)] == [da_bia]


def test_so_memorias_e_jornadas_entram(client, auth_headers, db_session):
    """Fase, trecho de GPS e foto apagados um a um não têm volta por aqui: a
    fase já soltou o que era dela, e o arquivo da foto sai na hora."""
    h = auth_headers()
    fase = client.post("/life-phases", headers=h, json={"name": "Faculdade"}).json()
    client.delete(f"/life-phases/{fase['id']}", headers=h)
    jid = _jornada(client, h, start=True)
    tid = client.post(
        f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"}
    ).json()["id"]
    client.delete(f"/journeys/{jid}/tracks/{tid}", headers=h)
    mid = _memoria(client, h)
    _foto(db_session, mid, "m/tirada.jpg")
    foto = db_session.scalars(select(MemoryImage)).one()
    client.delete(f"/memories/{mid}/images/{foto.id}", headers=h)

    assert _lixeira(client, h) == []


def test_cada_item_diz_quando_some_de_vez(client, auth_headers):
    h = auth_headers()
    client.delete(f"/memories/{_memoria(client, h)}", headers=h)

    (item,) = _lixeira(client, h)

    prazo = timedelta(days=settings.PURGE_DELETED_AFTER_DAYS)
    assert _instante(item["purge_at"]) - _instante(item["deleted_at"]) == prazo


def test_fora_do_prazo_ja_nao_aparece(client, auth_headers, db_session):
    """O expurgo roda de tempos em tempos: entre o prazo vencer e a passada
    chegar, a linha ainda está no banco — e a lista não pode oferecê-la."""
    h = auth_headers()
    client.delete(f"/memories/{_memoria(client, h)}", headers=h)
    client.delete(f"/journeys/{_jornada(client, h)}", headers=h)
    _envelhecer(db_session, "memories", settings.PURGE_DELETED_AFTER_DAYS + 1)
    _envelhecer(db_session, "journeys", settings.PURGE_DELETED_AFTER_DAYS + 1)

    assert _lixeira(client, h) == []


def test_a_memoria_vem_com_o_que_ajuda_a_reconhece_la(client, auth_headers, db_session):
    """Título é opcional: sem o começo do texto, a data, o lugar e a foto, uma
    memória apagada seria uma linha em branco na lista."""
    h = auth_headers()
    mid = _memoria(client, h, text="a" * 300, occurred_at="2026-03-10T00:00:00Z")
    _foto(db_session, mid, "m/segunda.jpg", position=2)
    _foto(db_session, mid, "m/primeira.jpg", position=1)
    db_session.execute(
        text("UPDATE memories SET place_label = 'Praia de Iracema, Fortaleza'")
    )
    db_session.commit()
    client.delete(f"/memories/{mid}", headers=h)

    (item,) = _lixeira(client, h)

    assert item["title"] == ""
    assert item["status"] is None  # estado é coisa de jornada
    assert item["excerpt"] == "a" * 160 + "…"
    assert _instante(item["occurred_at"]) == _instante("2026-03-10T00:00:00Z")
    assert item["place_label"] == "Praia de Iracema, Fortaleza"
    assert item["image_url"] == "https://s/m/primeira.jpg"


def test_texto_curto_vem_inteiro_e_texto_vazio_nao_vem(client, auth_headers):
    h = auth_headers()
    vazia = _memoria(client, h, text="")
    curta = _memoria(client, h, text="  Fim de tarde.  ")
    client.delete(f"/memories/{vazia}", headers=h)
    client.delete(f"/memories/{curta}", headers=h)

    por_id = {i["id"]: i for i in _lixeira(client, h)}

    assert por_id[curta]["excerpt"] == "Fim de tarde."
    assert por_id[vazia]["excerpt"] is None
    assert por_id[vazia]["image_url"] is None


def test_foto_tirada_da_memoria_nao_vira_a_miniatura(client, auth_headers, db_session):
    h = auth_headers()
    mid = _memoria(client, h)
    _foto(db_session, mid, "m/tirada.jpg", position=1)
    _foto(db_session, mid, "m/ficou.jpg", position=2)
    tirada = db_session.scalars(
        select(MemoryImage).where(MemoryImage.image_path == "m/tirada.jpg")
    ).one()
    client.delete(f"/memories/{mid}/images/{tirada.id}", headers=h)
    client.delete(f"/memories/{mid}", headers=h)

    (item,) = _lixeira(client, h)

    assert item["image_url"] == "https://s/m/ficou.jpg"


def test_a_jornada_vem_com_o_periodo_a_descricao_e_a_capa_escolhida(
    client, auth_headers, db_session
):
    h = auth_headers()
    jid = _jornada(
        client,
        h,
        title="Chapada",
        description="Sete dias de trilha.",
        started_at="2026-03-01T00:00:00Z",
        ended_at="2026-03-08T00:00:00Z",
    )
    db_session.execute(
        text("UPDATE journeys SET cover_image_path = 'j/capa.jpg' WHERE id = :id"),
        {"id": jid},
    )
    db_session.commit()
    client.delete(f"/journeys/{jid}", headers=h)

    (item,) = _lixeira(client, h)

    assert item["kind"] == "journey"
    assert item["status"] == "draft"
    assert item["excerpt"] == "Sete dias de trilha."
    assert _instante(item["started_at"]) == _instante("2026-03-01T00:00:00Z")
    assert _instante(item["ended_at"]) == _instante("2026-03-08T00:00:00Z")
    assert item["image_url"] == "https://s/j/capa.jpg"
    assert item["occurred_at"] is None and item["place_label"] is None


def test_a_lista_pagina_por_cursor_sem_pular_nem_repetir(client, auth_headers):
    h = auth_headers()
    apagadas = []
    for _ in range(3):
        mid = _memoria(client, h)
        client.delete(f"/memories/{mid}", headers=h)
        apagadas.append(mid)

    primeira = client.get("/trash", headers=h, params={"limit": 2})
    cursor = primeira.headers["x-next-cursor"]
    segunda = client.get("/trash", headers=h, params={"limit": 2, "cursor": cursor})

    vistas = [i["id"] for i in primeira.json()] + [i["id"] for i in segunda.json()]
    assert vistas == list(reversed(apagadas))
    assert "x-next-cursor" not in segunda.headers


def test_cursor_invalido_e_400_e_nao_500(client, auth_headers):
    r = client.get("/trash", headers=auth_headers(), params={"cursor": "isto-nao-e-cursor"})

    assert r.status_code == 400
    assert r.json()["detail"] == "Cursor de paginação inválido."


# --- restaurar uma memória --------------------------------------------------


def test_memoria_restaurada_volta_inteira(client, auth_headers, db_session):
    """Fotos e músicas nunca foram marcadas quando a memória saiu — voltam com
    ela, sem que ninguém precise restaurá-las uma a uma."""
    h = auth_headers()
    mid = _memoria(client, h, title="Show", text="Primeira fila.")
    _foto(db_session, mid, "m/show.jpg")
    client.post(
        f"/memories/{mid}/music",
        headers=h,
        json={"provider": "itunes", "external_id": "1", "title": "Sozinho", "artist": "Caetano"},
    )
    client.delete(f"/memories/{mid}", headers=h)
    assert client.get(f"/memories/{mid}", headers=h).status_code == 404

    r = client.post(f"/memories/{mid}/restore", headers=h)

    assert r.status_code == 200, r.text
    volta = r.json()
    assert (volta["id"], volta["title"], volta["text"]) == (mid, "Show", "Primeira fila.")
    assert [i["url"] for i in volta["images"]] == ["https://s/m/show.jpg"]
    assert [t["title"] for t in volta["music"]] == ["Sozinho"]
    assert client.get(f"/memories/{mid}", headers=h).status_code == 200
    assert mid in [m["id"] for m in client.get("/memories", headers=h).json()]
    assert _lixeira(client, h) == []


def test_restaurar_memoria_alheia_inexistente_ou_fora_do_prazo_e_o_mesmo_404(
    client, auth_headers, db_session
):
    ana, bia = auth_headers(), auth_headers()
    da_bia = _memoria(client, bia)
    client.delete(f"/memories/{da_bia}", headers=bia)
    vencida = _memoria(client, ana)
    client.delete(f"/memories/{vencida}", headers=ana)
    _envelhecer(db_session, "memories", settings.PURGE_DELETED_AFTER_DAYS + 1, so=vencida)

    respostas = [
        client.post(f"/memories/{alvo}/restore", headers=ana)
        for alvo in (da_bia, uuid.uuid4(), vencida)
    ]

    assert [r.status_code for r in respostas] == [404, 404, 404]
    assert {r.json()["detail"] for r in respostas} == {"Memória não encontrada."}
    assert db_session.scalar(select(Memory.deleted_at).where(Memory.id == uuid.UUID(da_bia)))
    assert db_session.scalar(select(Memory.deleted_at).where(Memory.id == uuid.UUID(vencida)))


def test_restaurar_de_novo_nao_e_erro(client, auth_headers):
    """O app espera até 75 s por uma resposta. Um pedido que deu certo no
    servidor e estourou o relógio do lado de cá é repetido — e a repetição não
    pode dizer "não encontrada" sobre uma memória que já voltou."""
    h = auth_headers()
    mid = _memoria(client, h)
    client.delete(f"/memories/{mid}", headers=h)

    primeira = client.post(f"/memories/{mid}/restore", headers=h)
    segunda = client.post(f"/memories/{mid}/restore", headers=h)

    assert (primeira.status_code, segunda.status_code) == (200, 200)
    assert segunda.json()["id"] == mid


def test_restaurar_conta_no_teto_de_escritas(client, auth_headers, monkeypatch):
    h = auth_headers()
    mid = _memoria(client, h)
    client.delete(f"/memories/{mid}", headers=h)
    monkeypatch.setattr(settings, "WRITE_RATE_LIMIT_ATTEMPTS", 2)  # as duas de cima

    assert client.post(f"/memories/{mid}/restore", headers=h).status_code == 429


def test_memoria_volta_ao_lugar_que_tinha_no_rastro(client, auth_headers):
    """Desfazer na hora não pode reordenar a jornada: a parada volta para onde
    estava, e o traço no mapa fica como era."""
    h = auth_headers()
    a, b, c = (_memoria(client, h) for _ in range(3))
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b, c)
    client.delete(f"/memories/{b}", headers=h)
    assert _rastro(client, h, jid) == [(a, 1), (c, 3)]

    assert client.post(f"/memories/{b}/restore", headers=h).status_code == 200

    assert _rastro(client, h, jid) == [(a, 1), (b, 2), (c, 3)]
    assert b not in _soltas(client, h)


def test_lugar_ja_ocupado_no_rastro_manda_a_memoria_para_o_fim(client, auth_headers):
    """Reordenar depois de apagar reaproveita a posição — e duas paradas na
    mesma posição é o que o índice único recusa. Não pode virar 500."""
    h = auth_headers()
    a, b, c = (_memoria(client, h) for _ in range(3))
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b, c)
    client.delete(f"/memories/{b}", headers=h)
    client.patch(f"/journeys/{jid}/points/reorder", headers=h, json={"memory_ids": [c, a]})

    assert client.post(f"/memories/{b}/restore", headers=h).status_code == 200

    assert _rastro(client, h, jid) == [(c, 1), (a, 2), (b, 3)]


def test_memoria_de_jornada_encerrada_volta_para_ela(client, auth_headers):
    """Jornada encerrada não recebe ponto NOVO. Esta parada não é nova: já era
    dela quando o capítulo fechou."""
    h = auth_headers()
    a = _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a)
    client.post(f"/journeys/{jid}/finish", headers=h)
    client.delete(f"/memories/{a}", headers=h)

    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200

    assert _rastro(client, h, jid) == [(a, 1)]


def test_memoria_tirada_da_jornada_antes_de_apagar_volta_solta(client, auth_headers):
    """Quem tirou a parada do rastro tomou uma decisão; apagar e restaurar a
    memória depois não a desfaz."""
    h = auth_headers()
    a = _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a)
    client.delete(f"/journeys/{jid}/points/{a}", headers=h)
    client.delete(f"/memories/{a}", headers=h)

    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200

    assert _rastro(client, h, jid) == []
    assert a in _soltas(client, h)


def test_memoria_restaurada_antes_da_jornada_entra_nela_quando_a_jornada_volta(
    client, auth_headers
):
    """Apagou a memória, depois a jornada; restaura a memória primeiro. Ela não
    pode ficar presa a uma jornada que não existe — volta solta — e também não
    pode perder o lugar: quando a jornada voltar, a parada volta com ela."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/memories/{a}", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)

    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200
    assert a in _soltas(client, h)

    assert client.post(f"/journeys/{jid}/restore", headers=h).status_code == 200
    assert _rastro(client, h, jid) == [(a, 1), (b, 2)]
    assert _soltas(client, h) == set()


def test_apagar_e_restaurar_de_novo_continua_trazendo_tudo(client, auth_headers):
    """A segunda exclusão é uma exclusão nova, com carimbo novo: o que voltou
    sai de novo junto, e volta de novo junto."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.post(f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"})

    for recurso, alvo in (("memories", a), ("journeys", jid)) * 2:
        assert client.delete(f"/{recurso}/{alvo}", headers=h).status_code == 204
        assert client.post(f"/{recurso}/{alvo}/restore", headers=h).status_code == 200

    assert _rastro(client, h, jid) == [(a, 1), (b, 2)]
    assert len(client.get(f"/journeys/{jid}/tracks", headers=h).json()) == 1


def test_memoria_volta_para_a_jornada_de_onde_saiu_e_nao_para_uma_anterior(
    client, auth_headers
):
    """A memória passou por duas jornadas. O vínculo ANTIGO, de uma jornada
    restaurada enquanto a memória estava apagada, não disputa com o vínculo que
    saiu com ela: a memória volta para onde estava quando foi apagada."""
    h = auth_headers()
    a = _memoria(client, h)
    primeira = _jornada(client, h, title="Primeira")
    _por_no_rastro(client, h, primeira, a)
    client.delete(f"/journeys/{primeira}", headers=h)
    segunda = _jornada(client, h, title="Segunda")
    _por_no_rastro(client, h, segunda, a)
    client.delete(f"/journeys/{segunda}", headers=h)
    client.post(f"/journeys/{primeira}/restore", headers=h)
    assert _rastro(client, h, primeira) == [(a, 1)]
    client.delete(f"/memories/{a}", headers=h)  # apagada ESTANDO na primeira
    client.post(f"/journeys/{segunda}/restore", headers=h)

    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200

    assert _rastro(client, h, primeira) == [(a, 1)]
    assert _rastro(client, h, segunda) == []


# --- restaurar uma jornada --------------------------------------------------


def test_jornada_restaurada_volta_com_as_paradas_e_o_percurso(client, auth_headers):
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True, title="Litoral")
    _por_no_rastro(client, h, jid, a, b)
    tid = client.post(
        f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"}
    ).json()["id"]
    client.post(f"/journeys/{jid}/tracks/{tid}/points", headers=h, json={"points": [_PONTO]})
    client.post(f"/journeys/{jid}/tracks/{tid}/finish", headers=h)
    client.post(f"/journeys/{jid}/finish", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)
    assert _soltas(client, h) == {a, b}

    r = client.post(f"/journeys/{jid}/restore", headers=h)

    assert r.status_code == 200, r.text
    volta = r.json()
    assert (volta["id"], volta["title"], volta["status"]) == (jid, "Litoral", "finished")
    assert volta["points_count"] == 2
    assert _rastro(client, h, jid) == [(a, 1), (b, 2)]
    trechos = client.get(f"/journeys/{jid}/tracks", headers=h).json()
    assert [(t["id"], t["point_count"]) for t in trechos] == [(tid, 1)]
    assert _soltas(client, h) == set()
    assert _lixeira(client, h) == []


def test_jornada_em_curso_volta_em_pausa_se_outra_ja_esta_em_curso(client, auth_headers):
    """Só uma jornada fica em curso por pessoa. A que volta não derruba a que
    começou depois: volta pausada, e a pessoa retoma quando quiser."""
    h = auth_headers()
    antiga = _jornada(client, h, start=True, title="Antiga")
    client.delete(f"/journeys/{antiga}", headers=h)
    nova = _jornada(client, h, start=True, title="Nova")

    r = client.post(f"/journeys/{antiga}/restore", headers=h)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "paused"
    assert client.get(f"/journeys/{nova}", headers=h).json()["status"] == "active"


def test_jornada_em_curso_volta_em_curso_se_nenhuma_outra_esta(client, auth_headers):
    h = auth_headers()
    jid = _jornada(client, h, start=True)
    client.delete(f"/journeys/{jid}", headers=h)

    assert client.post(f"/journeys/{jid}/restore", headers=h).json()["status"] == "active"


def test_trecho_que_ficou_aberto_volta_encerrado(client, auth_headers, db_session):
    """Ninguém estava gravando uma jornada apagada. Se o trecho voltasse
    aberto, a próxima gravação bateria em 409 sem que nada estivesse gravando."""
    h = auth_headers()
    jid = _jornada(client, h, start=True)
    tid = client.post(
        f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"}
    ).json()["id"]
    client.delete(f"/journeys/{jid}", headers=h)
    saiu_em = db_session.scalar(select(Journey.deleted_at).where(Journey.id == uuid.UUID(jid)))

    client.post(f"/journeys/{jid}/restore", headers=h)

    (trecho,) = client.get(f"/journeys/{jid}/tracks", headers=h).json()
    assert (trecho["id"], trecho["is_active"]) == (tid, False)
    assert _instante(trecho["ended_at"]) == saiu_em
    nova = client.post(
        f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"}
    )
    assert nova.status_code < 300, nova.text


def test_trecho_apagado_a_mao_antes_da_jornada_nao_volta(client, auth_headers):
    h = auth_headers()
    jid = _jornada(client, h, start=True)
    tid = client.post(
        f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"}
    ).json()["id"]
    client.post(f"/journeys/{jid}/tracks/{tid}/finish", headers=h)
    client.delete(f"/journeys/{jid}/tracks/{tid}", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)

    client.post(f"/journeys/{jid}/restore", headers=h)

    assert client.get(f"/journeys/{jid}/tracks", headers=h).json() == []


def test_trecho_aberto_nao_volta_terminando_antes_de_comecar(client, auth_headers):
    """O relógio do aparelho pode estar adiantado: o trecho diz que começou
    DEPOIS do instante em que o servidor marcou a exclusão. Fechado com esse
    instante, ele terminaria antes de começar."""
    h = auth_headers()
    jid = _jornada(client, h, start=True)
    adiantado = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    aberto = client.post(
        f"/journeys/{jid}/tracks/start",
        headers=h,
        json={"source": "gps_live", "started_at": adiantado},
    )
    assert aberto.status_code < 300, aberto.text
    client.delete(f"/journeys/{jid}", headers=h)

    client.post(f"/journeys/{jid}/restore", headers=h)

    (trecho,) = client.get(f"/journeys/{jid}/tracks", headers=h).json()
    assert trecho["is_active"] is False
    assert _instante(trecho["ended_at"]) >= _instante(trecho["started_at"])


def test_parada_tirada_a_mao_nao_volta_com_a_jornada(client, auth_headers):
    """O outro lado de "tirou a parada, tomou uma decisão": quem tirou a parada
    do rastro e depois apagou a jornada recebe a jornada de volta SEM ela."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/journeys/{jid}/points/{a}", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)

    assert client.post(f"/journeys/{jid}/restore", headers=h).status_code == 200

    assert [m for m, _ in _rastro(client, h, jid)] == [b]
    assert a in _soltas(client, h)


def test_memoria_apagada_depois_da_jornada_fica_de_fora_e_volta_ao_seu_lugar(
    client, auth_headers
):
    """A outra ordem: apagou a jornada, depois uma memória dela; restaura a
    jornada primeiro. A parada apagada não aparece — e, restaurada, volta para
    a jornada e para a posição que tinha."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/journeys/{jid}", headers=h)
    client.delete(f"/memories/{a}", headers=h)

    assert client.post(f"/journeys/{jid}/restore", headers=h).status_code == 200
    assert _rastro(client, h, jid) == [(b, 2)]

    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200
    assert _rastro(client, h, jid) == [(a, 1), (b, 2)]


def test_memoria_que_entrou_em_outra_jornada_nao_e_puxada_de_volta(client, auth_headers):
    """Uma memória mora em uma jornada só. Se ela ganhou outra casa enquanto a
    antiga estava apagada, a antiga volta sem ela — e sem 500."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    antiga = _jornada(client, h, title="Antiga")
    _por_no_rastro(client, h, antiga, a, b)
    client.delete(f"/journeys/{antiga}", headers=h)
    outra = _jornada(client, h, title="Outra")
    _por_no_rastro(client, h, outra, a)

    r = client.post(f"/journeys/{antiga}/restore", headers=h)

    assert r.status_code == 200, r.text
    assert _rastro(client, h, antiga) == [(b, 2)]
    assert _rastro(client, h, outra) == [(a, 1)]


@pytest.mark.parametrize("ordem", [("memories", "journeys"), ("journeys", "memories")])
def test_lugar_tomado_antes_de_a_jornada_sair_vale_nas_duas_ordens(
    client, auth_headers, ordem
):
    """A memória saiu, o rastro foi reordenado por cima do lugar dela, e então
    a jornada saiu: são duas paradas querendo a mesma posição. Quem estava no
    rastro quando a jornada foi apagada fica onde estava; a que tinha saído
    antes vai para o fim — restaure a pessoa a memória primeiro (ela fica
    esperando a jornada) ou a jornada primeiro. E nunca vira 500."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/memories/{a}", headers=h)
    client.patch(f"/journeys/{jid}/points/reorder", headers=h, json={"memory_ids": [b]})
    client.delete(f"/journeys/{jid}", headers=h)
    alvos = {"memories": a, "journeys": jid}

    respostas = [
        client.post(f"/{recurso}/{alvos[recurso]}/restore", headers=h)
        for recurso in ordem
    ]

    assert [r.status_code for r in respostas] == [200, 200]
    assert _rastro(client, h, jid) == [(b, 1), (a, 2)]


@pytest.mark.parametrize("ordem", [("antiga", "nova"), ("nova", "antiga")])
def test_entre_duas_jornadas_apagadas_fica_com_a_memoria_a_que_voltar_primeiro(
    client, auth_headers, ordem
):
    """A memória passou pelas duas, e as duas foram apagadas com ela viva: são
    dois vínculos esperando, um em cada jornada, e ela só mora em uma. Não há
    como saber qual a pessoa prefere — fica com a memória a que voltar
    primeiro, e a outra volta sem ela."""
    h = auth_headers()
    a = _memoria(client, h)
    jornadas = {}
    for nome in ("antiga", "nova"):
        jornadas[nome] = _jornada(client, h, title=nome)
        _por_no_rastro(client, h, jornadas[nome], a)
        client.delete(f"/journeys/{jornadas[nome]}", headers=h)

    for nome in ordem:
        r = client.post(f"/journeys/{jornadas[nome]}/restore", headers=h)
        assert r.status_code == 200, r.text

    primeira, segunda = (jornadas[nome] for nome in ordem)
    assert _rastro(client, h, primeira) == [(a, 1)]
    assert _rastro(client, h, segunda) == []


def test_restaurar_jornada_alheia_inexistente_ou_fora_do_prazo_e_o_mesmo_404(
    client, auth_headers, db_session
):
    ana, bia = auth_headers(), auth_headers()
    da_bia = _jornada(client, bia)
    client.delete(f"/journeys/{da_bia}", headers=bia)
    vencida = _jornada(client, ana)
    client.delete(f"/journeys/{vencida}", headers=ana)
    _envelhecer(db_session, "journeys", settings.PURGE_DELETED_AFTER_DAYS + 1, so=vencida)

    respostas = [
        client.post(f"/journeys/{alvo}/restore", headers=ana)
        for alvo in (da_bia, uuid.uuid4(), vencida)
    ]

    assert [r.status_code for r in respostas] == [404, 404, 404]
    assert {r.json()["detail"] for r in respostas} == {"Jornada não encontrada."}


def test_restaurar_jornada_de_novo_nao_e_erro(client, auth_headers):
    h = auth_headers()
    jid = _jornada(client, h)
    client.delete(f"/journeys/{jid}", headers=h)

    primeira = client.post(f"/journeys/{jid}/restore", headers=h)
    segunda = client.post(f"/journeys/{jid}/restore", headers=h)

    assert (primeira.status_code, segunda.status_code) == (200, 200)
    assert segunda.json()["id"] == jid


# --- o que a volta supõe, e as corridas -------------------------------------


def test_apagar_carimba_o_que_vai_junto_com_o_mesmo_instante(
    client, auth_headers, db_session
):
    """A volta reconhece o que saiu JUNTO pelo `deleted_at` igual: vínculo e
    trecho são marcados na mesma transação que a jornada (ou a memória), e
    `now()` é o início dela. Se alguém trocar isso por um relógio por linha, ou
    comitar no meio, restaurar para de trazer as paradas — em silêncio."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.post(f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"})

    client.delete(f"/memories/{a}", headers=h)
    client.delete(f"/journeys/{jid}", headers=h)

    memoria = db_session.scalar(select(Memory.deleted_at).where(Memory.id == uuid.UUID(a)))
    jornada = db_session.scalar(select(Journey.deleted_at).where(Journey.id == uuid.UUID(jid)))
    vinculos = dict(
        db_session.execute(select(JourneyMemory.memory_id, JourneyMemory.deleted_at)).all()
    )
    trecho = db_session.scalar(select(JourneyTrack.deleted_at))
    assert memoria != jornada
    assert vinculos == {uuid.UUID(a): memoria, uuid.UUID(b): jornada}
    assert trecho == jornada


@pytest.mark.parametrize("recurso", ["memories", "journeys"])
def test_apagar_e_restaurar_entram_na_mesma_fila_da_pessoa(client, auth_headers, recurso):
    """Restaurar decide olhando o outro lado ("a jornada está viva?") e só
    depois grava o vínculo. Um DELETE da mesma pessoa correndo nesse intervalo
    deixava um vínculo vivo numa jornada apagada — a memória sumia do mapa e
    não entrava em outra jornada. Os dois pegam a MESMA trava, por pessoa,
    antes de tocar em qualquer vínculo: um espera o outro terminar."""
    h = auth_headers()
    a = _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a)
    alvo = a if recurso == "memories" else jid

    with _sql_da_app() as ao_apagar:
        assert client.delete(f"/{recurso}/{alvo}", headers=h).status_code == 204
    with _sql_da_app() as ao_restaurar:
        assert client.post(f"/{recurso}/{alvo}/restore", headers=h).status_code == 200

    for comandos in (ao_apagar, ao_restaurar):
        trava = _primeiro(comandos, "pg_advisory_xact_lock")
        assert trava < _primeiro(comandos, "UPDATE journey_memories")
        assert trava < _primeiro(comandos, f"UPDATE {recurso}")


def test_a_fila_e_de_cada_pessoa(client, auth_headers, db_session, monkeypatch):
    """A trava é por pessoa: enquanto a Ana restaura, a fila DELA está ocupada
    e a da Bia, livre — ninguém espera por causa de outra conta."""
    ana = auth_headers("ana@test.com")
    auth_headers("bia@test.com")
    ids = dict(db_session.execute(select(User.email, User.id)).all())
    mid = _memoria(client, ana)
    client.delete(f"/memories/{mid}", headers=ana)
    reviver = trash_service._revive_memory
    visto: dict[str, str] = {}

    def fila(user_id: uuid.UUID) -> str:
        # Outra conexão tenta entrar na fila, sem esperar mais que um instante.
        with Session(db_session.get_bind()) as outra:
            outra.execute(text("SET lock_timeout = '300ms'"))
            try:
                trash_repository.lock_owner(outra, user_id=user_id)
                return "livre"
            except OperationalError:
                return "ocupada"
            finally:
                outra.rollback()

    def reviver_espiando(db, **k):
        visto["ana"] = fila(ids["ana@test.com"])
        visto["bia"] = fila(ids["bia@test.com"])
        return reviver(db, **k)

    monkeypatch.setattr(trash_service, "_revive_memory", reviver_espiando)

    assert client.post(f"/memories/{mid}/restore", headers=ana).status_code == 200
    assert visto == {"ana": "ocupada", "bia": "livre"}


@pytest.mark.parametrize("recurso", ["memories", "journeys"])
def test_apagar_de_novo_por_cima_nao_troca_o_carimbo(
    client, auth_headers, db_session, monkeypatch, recurso
):
    """Dois DELETEs da mesma coisa correndo juntos — toque duplo, dois
    aparelhos, pedidos que se acumularam enquanto o servidor acordava. O
    segundo já leu a linha VIVA quando o primeiro termina. Se carimbar de novo,
    a jornada fica com um instante e as paradas e os trechos com outro:
    restaurar traz a jornada vazia, e o resto fica esperando um carimbo que
    ninguém mais tem, até o expurgo levar. Quem esperou na fila decide de novo
    DEPOIS dela: encontra a linha já apagada e responde como responderia se
    tivesse chegado depois."""
    h = auth_headers()
    a = _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a)
    client.post(f"/journeys/{jid}/tracks/start", headers=h, json={"source": "gps_live"})
    repositorio, modelo, nome, alvo = (
        (memory_repository, Memory, "memory", a)
        if recurso == "memories"
        else (journey_repository, Journey, "journey", jid)
    )
    apagar = repositorio.soft_delete

    def apagar_depois_de_outro_igual(db, **k):
        # O outro pedido passa inteiro entre a leitura deste e a vez dele.
        with Session(db_session.get_bind()) as outra:
            apagar(outra, **{nome: outra.get(modelo, uuid.UUID(alvo))})
        return apagar(db, **k)

    with monkeypatch.context() as so_aqui:
        so_aqui.setattr(repositorio, "soft_delete", apagar_depois_de_outro_igual)
        segundo = client.delete(f"/{recurso}/{alvo}", headers=h)

    assert client.post(f"/{recurso}/{alvo}/restore", headers=h).status_code == 200
    assert _rastro(client, h, jid) == [(a, 1)]
    assert len(client.get(f"/journeys/{jid}/tracks", headers=h).json()) == 1
    assert segundo.status_code == 404


def test_a_fila_supoe_que_cada_comando_ve_o_que_ja_foi_gravado():
    """Quem espera a fila decide relendo DEPOIS dela, e só enxerga o que o da
    frente gravou porque, no Postgres, cada comando vê o que já foi comitado
    (READ COMMITTED, o padrão). Com REPEATABLE READ a leitura feita depois da
    espera mostraria o banco de ANTES dela, e a fila não protegeria nada. Se
    alguém mudar o nível de isolamento da app, é aqui que fica sabendo."""
    with Session(app_engine) as db:
        assert db.scalar(text("SHOW transaction_isolation")) == "read committed"


def test_jornada_que_o_banco_recusa_na_volta_vira_409_e_continua_apagada(
    client, auth_headers, monkeypatch
):
    """Conferir "há outra em curso?" e gravar não são o mesmo instante: outra
    jornada pode começar entre os dois. O banco recusa a segunda em curso
    (índice único) — e isso é um 409 que manda tentar de novo, não um 500. A
    jornada continua entre os apagados, e a tentativa seguinte a traz em pausa."""
    h = auth_headers()
    antiga = _jornada(client, h, start=True)
    client.delete(f"/journeys/{antiga}", headers=h)
    _jornada(client, h, start=True)

    with monkeypatch.context() as so_aqui:
        # A leitura ainda não viu a jornada que acabou de começar.
        so_aqui.setattr(journey_repository, "has_active_journey", lambda *_, **__: False)
        r = client.post(f"/journeys/{antiga}/restore", headers=h)

    assert r.status_code == 409
    assert r.json()["detail"] == "Não foi possível restaurar agora. Tente de novo."
    assert client.get(f"/journeys/{antiga}", headers=h).status_code == 404
    de_novo = client.post(f"/journeys/{antiga}/restore", headers=h)
    assert (de_novo.status_code, de_novo.json()["status"]) == (200, "paused")


def test_lugar_que_o_banco_recusa_na_volta_vira_409_e_a_memoria_continua_apagada(
    client, auth_headers, monkeypatch
):
    """O mesmo para o lugar no rastro: outra escrita pode ocupá-lo entre a
    leitura das posições e a gravação."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/memories/{a}", headers=h)
    client.patch(f"/journeys/{jid}/points/reorder", headers=h, json={"memory_ids": [b]})

    with monkeypatch.context() as so_aqui:
        # A leitura das posições ainda não viu o lugar ocupado.
        so_aqui.setattr(trash_repository, "active_positions", lambda *_, **__: set())
        r = client.post(f"/memories/{a}/restore", headers=h)

    assert r.status_code == 409
    assert r.json()["detail"] == "Não foi possível restaurar agora. Tente de novo."
    assert client.get(f"/memories/{a}", headers=h).status_code == 404
    assert _rastro(client, h, jid) == [(b, 1)]
    assert client.post(f"/memories/{a}/restore", headers=h).status_code == 200
    assert _rastro(client, h, jid) == [(b, 1), (a, 2)]


def test_o_expurgo_trava_a_memoria_antes_de_ler_as_fotos(
    client, auth_headers, db_session, monkeypatch, cofre
):
    """Enquanto apagado não tinha volta, o expurgo podia ler os caminhos das
    fotos e só depois apagar as linhas. Agora uma restauração pode chegar bem
    nesse intervalo: a memória sobreviveria ao DELETE (já não está apagada) com
    as fotos na fila de exclusão. A trava vem antes da leitura — quem tentar
    restaurar nesse instante espera, e encontra a memória já expurgada."""
    h = auth_headers()
    mid = _memoria(client, h)
    _foto(db_session, mid, "m/quase.jpg")
    client.delete(f"/memories/{mid}", headers=h)
    _envelhecer(db_session, "memories", settings.PURGE_DELETED_AFTER_DAYS + 1)

    no_meio: list[str] = []
    enfileirar = purge_service.enqueue_files

    def enfileirar_com_intruso(db, paths):
        # Outra conexão tenta reviver a memória depois de os caminhos lidos.
        with db.get_bind().connect() as intruso:
            intruso.execute(text("SET lock_timeout = '300ms'"))
            try:
                intruso.execute(
                    text("UPDATE memories SET deleted_at = NULL WHERE id = :id"),
                    {"id": mid},
                )
                intruso.commit()
                no_meio.append("reviveu")
            except OperationalError:
                intruso.rollback()
                no_meio.append("esperou")
        return enfileirar(db, paths)

    monkeypatch.setattr(purge_service, "enqueue_files", enfileirar_com_intruso)

    relatorio = purge_service.purge_expired(db_session)

    assert no_meio == ["esperou"]
    assert relatorio.memories == 1
    assert cofre == ["m/quase.jpg"]
    assert db_session.scalar(select(Memory.id).where(Memory.id == uuid.UUID(mid))) is None


def test_o_expurgo_trava_a_jornada_antes_de_ler_a_capa(
    client, auth_headers, db_session, monkeypatch, cofre
):
    """O mesmo para a jornada e a capa escolhida dela: o arquivo não pode ir
    para a fila de exclusão de uma jornada que voltou no meio da passada."""
    h = auth_headers()
    jid = _jornada(client, h)
    db_session.execute(text("UPDATE journeys SET cover_image_path = 'c/quase.jpg'"))
    db_session.commit()
    client.delete(f"/journeys/{jid}", headers=h)
    _envelhecer(db_session, "journeys", settings.PURGE_DELETED_AFTER_DAYS + 1)

    no_meio: list[str] = []
    enfileirar = purge_service.enqueue_files

    def enfileirar_com_intruso(db, paths):
        with db.get_bind().connect() as intruso:
            intruso.execute(text("SET lock_timeout = '300ms'"))
            try:
                intruso.execute(
                    text("UPDATE journeys SET deleted_at = NULL WHERE id = :id"),
                    {"id": jid},
                )
                intruso.commit()
                no_meio.append("reviveu")
            except OperationalError:
                intruso.rollback()
                no_meio.append("esperou")
        return enfileirar(db, paths)

    monkeypatch.setattr(purge_service, "enqueue_files", enfileirar_com_intruso)

    relatorio = purge_service.purge_expired(db_session)

    assert no_meio == ["esperou"]
    assert relatorio.journeys == 1
    assert cofre == ["c/quase.jpg"]
    assert db_session.scalar(select(Journey.id).where(Journey.id == uuid.UUID(jid))) is None


def _ate_alguem_esperar(db_session, limite: float = 10.0) -> None:
    """Espera até alguma conexão do banco ficar parada numa trava."""
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        parados = db_session.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
        db_session.rollback()
        if parados:
            return
        time.sleep(0.02)
    raise AssertionError("ninguém ficou esperando uma trava")


@pytest.mark.parametrize("recurso", ["memories", "journeys"])
def test_a_volta_que_chega_antes_faz_o_expurgo_esperar_e_deixar_em_paz(
    client, auth_headers, db_session, monkeypatch, cofre, recurso
):
    """A outra ordem da mesma corrida: a restauração pega a linha primeiro, e
    uma passada do expurgo — com um corte que a alcançaria — chega antes de ela
    gravar. O expurgo espera, relê e vê que a linha já não está apagada: não a
    leva, e não põe o arquivo dela na fila de exclusão."""
    h = auth_headers()
    if recurso == "memories":
        alvo = _memoria(client, h)
        _foto(db_session, alvo, "m/voltou.jpg")
    else:
        alvo = _jornada(client, h)
        db_session.execute(text("UPDATE journeys SET cover_image_path = 'c/voltou.jpg'"))
        db_session.commit()
    client.delete(f"/{recurso}/{alvo}", headers=h)
    _envelhecer(db_session, recurso, 5)
    nome = "_revive_memory" if recurso == "memories" else "_revive_journey"
    reviver = getattr(trash_service, nome)
    passadas: list[object] = []

    def expurgar():
        try:
            with Session(db_session.get_bind()) as propria:
                passadas.append(purge_service.purge_expired(propria, older_than_days=1))
        except Exception as falha:  # noqa: BLE001 - o teste mostra o que houve
            passadas.append(falha)

    expurgo = threading.Thread(target=expurgar)

    def reviver_com_o_expurgo_chegando(db, **k):
        # A linha já é da restauração (FOR UPDATE); o expurgo chega agora e fica
        # parado nela até a restauração gravar.
        expurgo.start()
        _ate_alguem_esperar(db_session)
        return reviver(db, **k)

    monkeypatch.setattr(trash_service, nome, reviver_com_o_expurgo_chegando)

    assert client.post(f"/{recurso}/{alvo}/restore", headers=h).status_code == 200
    expurgo.join(timeout=10)

    assert not expurgo.is_alive()
    (relatorio,) = passadas
    assert isinstance(relatorio, purge_service.PurgeReport), relatorio
    assert (relatorio.memories, relatorio.journeys, relatorio.files_queued) == (0, 0, 0)
    assert cofre == []
    assert client.get(f"/{recurso}/{alvo}", headers=h).status_code == 200
