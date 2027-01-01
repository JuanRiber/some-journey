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

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import settings
from app.db.session import engine as app_engine
from app.models.journey import Journey, JourneyMemory
from app.models.memory import Memory, MemoryImage
from app.models.track import JourneyTrack
from app.models.user import User
from app.repositories import trash_repository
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


def test_posicoes_repetidas_na_volta_da_jornada_nao_viram_500(client, auth_headers):
    """O caminho em que duas paradas chegam com a mesma posição: a memória saiu,
    o rastro foi reordenado por cima do lugar dela, a jornada saiu, a memória
    voltou (ficou esperando a jornada) e então a jornada volta."""
    h = auth_headers()
    a, b = _memoria(client, h), _memoria(client, h)
    jid = _jornada(client, h, start=True)
    _por_no_rastro(client, h, jid, a, b)
    client.delete(f"/memories/{a}", headers=h)
    client.patch(f"/journeys/{jid}/points/reorder", headers=h, json={"memory_ids": [b]})
    client.delete(f"/journeys/{jid}", headers=h)
    client.post(f"/memories/{a}/restore", headers=h)

    r = client.post(f"/journeys/{jid}/restore", headers=h)

    assert r.status_code == 200, r.text
    rastro = _rastro(client, h, jid)
    assert {m for m, _ in rastro} == {a, b}
    assert sorted(p for _, p in rastro) == [1, 2]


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


def test_corrida_que_o_banco_recusa_vira_409_em_portugues(
    client, auth_headers, monkeypatch
):
    h = auth_headers()
    mid = _memoria(client, h)
    client.delete(f"/memories/{mid}", headers=h)

    def recusa(*a, **k):
        raise IntegrityError("UPDATE", {}, Exception("índice único"))

    monkeypatch.setattr(trash_service, "_revive_memory", recusa)

    r = client.post(f"/memories/{mid}/restore", headers=h)

    assert r.status_code == 409
    assert r.json()["detail"] == "Não foi possível restaurar agora. Tente de novo."
    assert client.get(f"/memories/{mid}", headers=h).status_code == 404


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
