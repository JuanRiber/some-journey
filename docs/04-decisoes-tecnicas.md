# Decisões Técnicas

Registro curto das decisões já tomadas. Formato: **Decisão / Motivo / Consequência**.

## Stack principal
**Decisão.** Cliente: Flutter + Dart, um código para celular e web. (Até outubro
de 2026 a decisão era React Native + Expo + TypeScript; o app Expo foi removido
por não ter nenhuma tela que o Flutter já não tivesse.) Backend: Python + FastAPI + SQLAlchemy +
Pydantic. Banco: PostgreSQL + PostGIS. Storage de imagens: Supabase Storage. Auth: JWT no backend.
**Motivo.** Stack produtiva, tipada e adequada a dados geográficos.
**Consequência.** Camadas separadas no backend (models / schemas / repositories / services / routes).

## Banco geográfico (PostGIS)
**Decisão.** PostgreSQL com PostGIS; localização como `GEOGRAPHY(POINT, 4326)`.
**Motivo.** O sistema depende de pontos, mapas, recortes por área e rastros.
**Consequência.** Índice espacial GiST; consultas de mapa (ex.: bbox) feitas no banco.

## Migrations versionadas (Alembic)
**Decisão.** O schema é gerido por **Alembic**; o `create_all` no startup foi removido.
**Motivo.** `create_all` nunca altera tabelas existentes — mascarava drift de schema.
**Consequência.** Rodar `alembic upgrade head` antes de subir a API. Migrations em `backend/alembic/`.

## Imagens fora do banco
**Decisão.** Arquivo no Supabase Storage (bucket **privado**); banco guarda só `image_path`;
a API devolve `image_url` **assinada** e temporária (assinatura em lote na listagem).
**Motivo.** Banco leve, backup simples, separação de arquivos e dados; preparado p/ múltiplas fotos.
**Consequência.** O service key fica só no backend; sem credenciais o upload responde 503.

## Memória pode existir sem jornada
**Decisão.** Uma memória existe sozinha.
**Motivo.** O usuário pode marcar pontos aleatórios sem estar numa trajetória.
**Consequência.** Jornada é opcional; pontos soltos são cidadãos de primeira classe.

## Jornada é camada de organização
**Decisão.** Jornada conecta memórias via tabela de vínculo (`journey_memories`); não as substitui.
**Motivo.** Permite criar pontos soltos e conectá-los depois, e reordenar.
**Consequência.** Excluir/desvincular a jornada não apaga memórias.

## Uma memória por jornada (MVP)
**Decisão.** Uma memória pertence a no máximo uma jornada ativa (índice único parcial em `memory_id`).
**Motivo.** Simplifica o MVP.
**Consequência.** Trocar a constraint no futuro habilita memória em várias jornadas, sem migração de dados.

## Data do acontecimento separada
**Decisão.** `occurred_at` distinto de `created_at`.
**Motivo.** A memória pode ser registrada depois do fato.
**Consequência.** A timeline ordena por `occurred_at`.

## Soft delete
**Decisão.** Usar `deleted_at` em memórias, jornadas e vínculos.
**Motivo.** Memórias têm valor emocional; reduz perda acidental e permite recuperação futura.
**Consequência.** Toda consulta filtra `deleted_at IS NULL`.

## Apagado tem prazo; conta excluída não espera
**Decisão.** O soft delete vale por 30 dias (`PURGE_DELETED_AFTER_DAYS`); depois o expurgo
apaga de vez, linhas e arquivos. Excluir a **conta** não passa por soft delete: é hard delete
na hora, levado pelo `ON DELETE CASCADE` a partir de `users`.
**Motivo.** O soft delete protege do toque errado, e sozinho significava que nada jamais
saía: a memória apagada há um ano seguia no banco, com as fotos no Storage, e ninguém
conseguia ir embora levando os próprios dados da nossa mão. Já quem exclui a conta disse o
que quer com duas confirmações; segurar os dados dela "por via das dúvidas" seria guardar o
que nos pediram para apagar.
**Consequência.** O expurgo roda dentro da própria API, de 6 em 6 h em produção (o plano
grátis do Render não tem cron), e é idempotente. Fora de produção não roda sozinho. Os
arquivos passam por uma fila (`pending_file_deletions`), escrita na mesma transação das
linhas, porque banco e Storage não cabem numa transação só.

## Restaurar reconhece pelo carimbo o que saiu junto
**Decisão.** Apagar uma memória ou uma jornada carimba a linha e os vínculos ativos dela (na
jornada, também os trechos de GPS) na **mesma transação**, com o mesmo `deleted_at`.
Restaurar traz de volta a linha e o que tem **exatamente** aquele carimbo. Um vínculo só
vive com os dois lados vivos: quando um lado volta e o outro continua apagado, o vínculo
recebe o carimbo do lado que falta e volta com ele. Não há coluna nova.
**Motivo.** O que a pessoa desfez à mão antes de apagar — desvinculou a memória, apagou um
trecho — tem outro carimbo, e não pode voltar de carona. Uma coluna "apagado por" faria o
mesmo só para o que fosse apagado depois dela; o carimbo já estava em tudo o que está no
banco. E recarimbar o vínculo é o que faz não importar quem volta primeiro, a memória ou
a jornada dela. Entre **duas jornadas** que esperam pela mesma memória a ordem importa, e
não há como não importar: a memória mora em uma só, e fica com a que voltar primeiro.
**Consequência.** `trash_repository` é onde se lê linha com `deleted_at` preenchido para
listar e para trazer de volta (o expurgo é a outra leitura: a que leva de vez). Apagar e
restaurar, da mesma pessoa, passam um de cada vez (trava consultiva por usuário, presa à
transação): a sessão não faz autoflush, e sem a fila uma exclusão poderia carimbar os
vínculos que uma volta simultânea acabou de reviver. **Quem esperou a fila relê depois
dela** antes de gravar: duas exclusões iguais, uma por cima da outra, trocavam o carimbo da
linha e deixavam para trás os vínculos com o carimbo antigo — a jornada voltava vazia. A
releitura depende de cada comando ver o que já foi gravado (READ COMMITTED, o padrão do
Postgres); um teste confere o nível de isolamento da app. O expurgo trava as linhas
vencidas antes de ler os caminhos das fotos — sem isso, uma volta no último instante do
prazo devolveria a memória com as fotos já na fila de remoção. Dois índices parciais
(`ix_memories_user_deleted`, `ix_journeys_user_deleted`) servem a lista.

## Metadados da foto saem no servidor, sem recodificar
**Decisão.** Toda imagem passa por `images.prepare` antes de ir para o Storage: o tipo é
detectado pelos bytes e os metadados são retirados percorrendo a estrutura do arquivo
(segmentos do JPEG, blocos do PNG e do WebP) e copiando só o que desenha a imagem. O servidor
não decodifica nem recodifica nada, e não tem biblioteca de imagem.
**Motivo.** O servidor é a única ponta que vê todos os clientes — o app redimensiona antes de
enviar e isso às vezes tira o EXIF, às vezes o copia de volta, e na web depende do tamanho
da foto. Recodificar resolveria, ao custo de perder qualidade a cada envio, gastar memória de
um plano grátis decodificando 12 megapixels, e abrir o decodificador a arquivos hostis.
Copiar os compartimentos de imagem byte a byte não muda nenhum pixel.
**Consequência.** O EXIF sai inteiro e volta um EXIF mínimo só com a orientação, quando ela
não é a normal. Arquivo que não tem a estrutura do formato é recusado. As fotos antigas são
limpas por `scripts/strip_photo_metadata.py`, que grava por cima — por isso só conta, a
menos que receba `--apply`.

## Ownership + 404 uniforme
**Decisão.** Tudo é filtrado por `user_id`; recurso de outro usuário responde 404 igual a inexistente.
**Motivo.** Privacidade e anti-enumeração.
**Consequência.** Nenhuma rota confia em `user_id` vindo do cliente — sempre do token.

## Mapa: `flutter_map`/OSM agora, Mapbox planejado
**Decisão.** O mapa usa **`flutter_map`** com tiles OpenStreetMap/CartoDB (sem API key), o mesmo
no celular e na web; o seletor de local não pede lat/long manual: busca pelo nome ou toque no mapa.
(Até outubro de 2026 o mapa web era Leaflet, no app Expo, e o nativo caía em busca/lista.)
**Motivo.** Tirar o mapa do papel sem depender de chave/conta, com um código só.
**Consequência.** **Mapbox** (ou provedor nativo) fica planejado;
o backend (`GET /map`) já entrega pins + rastros independente do provedor visual.
