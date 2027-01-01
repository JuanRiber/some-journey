# Modelagem

Modelagem **atual** do domínio (PostgreSQL + PostGIS). IDs são `UUID` gerados pelo banco;
timestamps são `TIMESTAMPTZ`. Gerida por migrations Alembic (`0001`..`0020`, ver
[`04-decisoes-tecnicas.md`](04-decisoes-tecnicas.md)).

## Diagrama
```
User
 ├── Memories            (pontos no mapa; podem ser soltos)
 │      ├── MemoryImages      (até 5 fotos por memória)
 │      └── MemoryMusic       (até 5 faixas por memória)
 ├── Journeys            (trajetórias)
 │      ├── JourneyMemories   (vínculo ordenado jornada ↔ memória)
 │      │      └── Memory
 │      └── JourneyTracks     (percurso real por GPS)
 │             └── JourneyTrackPoints
 ├── LifePhases          (capítulos; memórias e jornadas apontam para eles, ON DELETE SET NULL)
 ├── PasswordResetTokens (recuperação de senha)
 └── RefreshTokens       (sessões: uma família por aparelho)

AuthRateLimits           (baldes do limite de tentativas; sem dono — a chave é um hash)
PendingFileDeletions     (arquivos a apagar do Storage; sem dono — só o caminho)
```

Toda tabela "de alguém" chega a `users` por chave estrangeira com `ON DELETE CASCADE`,
direto ou por uma tabela que chega. É o que faz a exclusão de conta ser **uma** linha
apagada: o banco leva o resto. Tabela nova com dado de pessoa precisa manter isso — o teste
`test_a_lista_de_tabelas_esta_completa` para a suíte se uma tabela nascer sem ser classificada.

## users
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| name | varchar(120) | |
| email | varchar(255) | único |
| password_hash | text \| null | nunca exposto pela API; nulo em conta que só entra pelo Google |
| google_sub | varchar(255) \| null | `sub` do id_token do Google; único. O vínculo é por ele, nunca pelo e-mail |
| password_changed_at | timestamptz | JWTs emitidos antes desta data são recusados |
| username | varchar(30) \| null | `@username` público, único; reservados são recusados |
| avatar_path | text \| null | caminho no Storage (não URL pública) |
| bio | varchar(160) \| null | frase pessoal do Perfil |
| created_at / updated_at | timestamptz | |
| is_active | bool | soft-disable da conta |

Usuário é o **dono** das memórias e jornadas.

## memories
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| user_id | UUID | FK → users (ON DELETE CASCADE) |
| title | varchar(120) | opcional na API (default `""`), `NOT NULL` no banco |
| text | text | opcional na API (default `""`), `NOT NULL` no banco |
| location | `GEOGRAPHY(POINT, 4326)` | PostGIS; guarda `POINT(longitude, latitude)` |
| occurred_at | timestamptz | quando aconteceu — nunca um dia que ainda não chegou; anos 1000 a 2999 |
| created_at / updated_at | timestamptz | |
| deleted_at | timestamptz \| null | soft delete |

Campos do **lugar** (migração `0009`, todos nullable — ver [`10-localizacao.md`](10-localizacao.md)):

| Campo | Tipo | Notas |
|---|---|---|
| place_name | text \| null | nome do ponto ("Praia de Iracema") |
| place_label | text \| null | rótulo curto exibido ao usuário |
| city | text \| null | agregado no Perfil; indexado |
| state_province | text \| null | estado/província |
| country | text \| null | nome por extenso |
| country_code | char(2) \| null | ISO-3166-1 alpha-2; indexado |
| continent | text \| null | **derivado** de `country_code` |
| formatted_address | text \| null | endereço completo do provedor |
| timezone | text \| null | IANA (ex.: `America/Fortaleza`), resolvido offline pelas coordenadas |
| geohash | varchar(12) \| null | indexado, para vizinhança/clustering |
| geocoded_at | timestamptz \| null | `NULL` = fila do backfill |

> A API fala `latitude`/`longitude`; a conversão para/de `POINT` acontece no backend.
> Índice espacial GiST em `location`; índices parciais por usuário ativo e para a
> paginação keyset (migração `0008`). As apagadas têm o seu, também parcial
> (`ix_memories_user_deleted`, migração `0020`): é ele que serve "Apagados recentemente".

Memória é um **ponto geográfico com significado**. Existe sozinha ou conectada a uma jornada.

## memory_images
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| memory_id | UUID | FK → memories (CASCADE) |
| image_path | text | caminho no Supabase Storage |
| position | int | ordem da foto |
| created_at | timestamptz | |
| deleted_at | timestamptz \| null | soft delete |

> **Até 5 fotos por memória** (teto em `memory_service._MAX_IMAGES`). A API devolve
> `image_url` assinada e temporária para cada uma.

## memory_music
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| memory_id | UUID | FK → memories (CASCADE) |
| provider | varchar(20) | origem da faixa (`itunes`, `spotify`…) |
| external_id | varchar(64) | id da faixa **no provedor**, para reabrir depois |
| title / artist | varchar(200) | obrigatórios: sem eles a linha não lembra nada |
| album | varchar(200) \| null | |
| artwork_url / preview_url / external_url | text \| null | snapshot do provedor |
| duration_ms | int \| null | |
| position | int | ordem em que foram anexadas |
| created_at | timestamptz | |
| deleted_at | timestamptz \| null | soft delete |

> Guardamos o **snapshot** da faixa, não uma referência ao catálogo: catálogos
> mudam de política, tiram faixas do ar e reorganizam ids, e a lembrança de qual
> música tocava não pode depender de um terceiro continuar existindo.
>
> Índice único parcial em `(memory_id, provider, external_id)` — a mesma faixa
> não entra duas vezes na mesma memória. Parcial `WHERE deleted_at IS NULL`:
> remover e reanexar depois continua permitido. Teto de **5 faixas** no service.

## journeys
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| user_id | UUID | FK → users (CASCADE) |
| title | varchar(120) | |
| description | text \| null | |
| status | varchar(20) | `draft` / `active` / `paused` / `finished` |
| mood | text \| null | atmosfera da jornada |
| is_private | bool | privacidade da jornada |
| cover_image_path | text \| null | capa; definida por `POST /journeys/{id}/cover` |
| started_at / ended_at | timestamptz \| null | |
| created_at / updated_at | timestamptz | |
| deleted_at | timestamptz \| null | soft delete |

> Índice único parcial garante **uma jornada `active` por usuário**. As apagadas têm um
> índice parcial próprio (`ix_journeys_user_deleted`, migração `0020`).

Jornada é uma **trajetória** formada por pontos/memórias em sequência.

## journey_memories  (a tabela de vínculo — o conceito de "journey_points")
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| journey_id | UUID | FK → journeys (CASCADE) |
| memory_id | UUID | FK → memories (CASCADE) |
| position | int | ordem do ponto no rastro (= `order_index`) |
| created_at | timestamptz | quando foi vinculado (= `added_at`) |
| deleted_at | timestamptz \| null | desvincular = soft delete do vínculo |

> Esta tabela conecta memórias a jornadas e permite vincular uma memória solta depois.
> **MVP:** índice único parcial em `memory_id` (onde `deleted_at IS NULL`) garante que uma
> memória esteja em **no máximo uma jornada** por vez. A estrutura já está pronta para,
> no futuro, suportar uma memória em várias jornadas (basta trocar a constraint).

## journey_tracks  (percurso real por GPS)
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| user_id | UUID | FK → users (CASCADE) |
| journey_id | UUID | FK → journeys (CASCADE) |
| source | varchar(20) | origem da captura |
| started_at | timestamptz | |
| ended_at | timestamptz \| null | `NULL` = trecho ainda aberto |
| created_at / updated_at | timestamptz | |
| deleted_at | timestamptz \| null | soft delete |

> Um trecho aberto por jornada de cada vez. Pausar/retomar gera vários trechos;
> a visualização une todos.

## journey_track_points
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| track_id | UUID | FK → journey_tracks (CASCADE) |
| user_id / journey_id | UUID | desnormalizados para filtrar por dono sem join |
| location | `GEOGRAPHY(POINT, 4326)` | ponto GPS bruto |
| accuracy / altitude / speed / heading | double \| null | metadados do GPS |
| recorded_at | timestamptz | quando o ponto foi capturado |
| created_at | timestamptz | |

> Enviados em lote (até 1000 por requisição). **Nunca** expostos no mapa global —
> a visão macro mostra só a linha simbólica.

## life_phases  (os capítulos que a pessoa reconhece na própria vida)

| coluna | tipo | observação |
| --- | --- | --- |
| id | uuid | PK |
| user_id | uuid | FK users, ON DELETE CASCADE |
| name | varchar(60) | único campo obrigatório; **único por pessoa** entre as ativas, sem diferenciar maiúsculas (`uq_life_phases_user_name_active`) |
| description | text | opcional |
| color | varchar(20) | PAPEL da paleta: primary, secondary, accent, moss, highlight |
| started_at | timestamptz | **nulo** — nem toda pessoa sabe quando a fase começou |
| ended_at | timestamptz | **nulo** — a fase em curso não terminou |
| created_at / updated_at | timestamptz | |
| deleted_at | timestamptz | soft delete, como em journeys |

`memories.life_phase_id` e `journeys.life_phase_id` são FKs **opcionais** com
`ON DELETE SET NULL`.

**Três ausências deliberadas no schema**, e cada uma é uma decisão de produto:

- **Não há lista predefinida.** O banco nasce vazio de fases. Infância,
  adolescência e recomeços são exemplos no texto do produto, nunca linhas
  semeadas — a fase existe para a pessoa interpretar a própria história, não
  para encaixá-la numa taxonomia.
- **Não há restrição de sobreposição.** "Vida adulta" e "recomeços" convivem.
  Exigir períodos disjuntos transformaria memória em planilha.
- **A cor não é hexadecimal.** Cor livre quebraria o contraste em um dos dois
  modos do app: o que é legível no papel quente some no atlas noturno. São
  papéis semânticos que já existem e já têm contraste conferido.

Apagar uma fase **solta** as memórias e jornadas que apontavam para ela, e não
as leva junto: a etiqueta é descartável, a lembrança não.

O vínculo só aceita uma fase **ativa da mesma pessoa** — a FK sozinha aceitaria a fase de
outra, porque ela existe. A conferência mora em `life_phase_service.owned_phase_id`.

Ao **filtrar** (a lente), a fase da jornada desce para as memórias dela: uma memória sem
marca própria dentro da jornada "Intercâmbio" aparece na lente "Intercâmbio". A coluna
`memories.life_phase_id` continua guardando só a marca própria — a herança é calculada na
consulta (`memory_repository.in_phase`), nunca gravada, para que tirar a memória da jornada
a tire da fase sem nenhuma escrita a mais.

## password_reset_tokens
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| user_id | UUID | FK → users (CASCADE) |
| token_hash | varchar(64) | só o **hash** vai para o banco |
| expires_at | timestamptz | validade (`PASSWORD_RESET_TOKEN_TTL_MINUTES`) |
| used_at | timestamptz \| null | uso único |
| created_at | timestamptz | |

## refresh_tokens  (a sessão que dura mais que o JWT)
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| user_id | UUID | FK → users (CASCADE) |
| family_id | UUID | a sessão de um aparelho: todo sucessor herda a mesma |
| token_hash | varchar(64) | só o **hash** vai para o banco; único |
| expires_at | timestamptz | validade (`REFRESH_TOKEN_EXPIRE_DAYS`); o sucessor ganha uma nova |
| used_at | timestamptz \| null | marca a troca — cada token vale **uma** |
| revoked_at | timestamptz \| null | logout, troca/redefinição de senha ou reuso detectado |
| created_at | timestamptz | |

O token vigente de uma sessão é o único da família com `used_at` e `revoked_at` nulos.
Revogar é sempre por família (logout, reuso) ou por usuário (senha). Vencidos, e trocados
ou revogados há mais de um dia, são apagados a cada emissão para a mesma pessoa.

## auth_rate_limits  (o limite de tentativas)
| Campo | Tipo | Notas |
|---|---|---|
| key | varchar(160) | PK — `<escopo>:<sha256>` das partes (IP, e-mail); **não** guarda nenhum dos dois |
| window_started_at | timestamptz | início da janela corrente, pelo relógio do banco |
| attempts | int | tentativas na janela, incluindo as recusadas |

Uma linha por balde, contada com um único `INSERT ... ON CONFLICT DO UPDATE`
(`app/core/rate_limit.py`). Sem FK de propósito: o balde existe antes de se saber se a conta
existe. Janelas vencidas há mais de um dia saem numa faxina oportunista.

## pending_file_deletions  (a fila dos arquivos a apagar)
| Campo | Tipo | Notas |
|---|---|---|
| id | UUID | PK |
| path | text | caminho do objeto no bucket |
| attempts | int | quantas vezes o Storage recusou ou não respondeu |
| last_attempt_at | timestamptz \| null | |
| created_at | timestamptz | |

Banco e Storage não cabem numa transação só. O caminho de cada arquivo entra aqui na
**mesma** transação que apaga a linha (exclusão de conta, expurgo); o arquivo é removido em
seguida, e a linha da fila sai quando o Storage confirma. Se ele falhar, o caminho fica e a
próxima passada tenta de novo — do menos tentado para o mais tentado, para um arquivo que
nunca sai não segurar os outros. Sem `user_id` de propósito: depois de excluída a conta, o
que resta é apagar arquivos, não saber de quem eram.
