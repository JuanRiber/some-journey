# Glossário

Termos do domínio, para evitar ambiguidade.

- **Memória** — Registro pessoal associado a um lugar, uma data e um texto. Pode ter foto opcional.
- **Ponto** — A representação geográfica de uma memória no mapa.
- **Pin** — O elemento visual exibido no mapa para representar uma memória.
- **Jornada** — Conjunto **ordenado** de pontos/memórias que forma uma trajetória.
- **Rastro** — A linha no mapa formada pela conexão dos pontos de uma jornada, na ordem.
- **Ponto solto** — Memória que ainda não pertence a nenhuma jornada.
- **Jornada ativa** — Jornada em andamento (`status = active`), pronta para receber novos pontos. Só uma por usuário por vez.
- **Status da jornada** — `draft` (criada, não iniciada) → `active` → `paused` → `finished` (terminal).
- **`occurred_at`** — Data em que o acontecimento ocorreu.
- **`created_at`** — Data em que o registro foi criado no sistema.
- **`image_path`** — Referência (caminho) da imagem no Supabase Storage, em `memory_images` (a coluna antiga em `memories` saiu na migration 0014). A API expõe uma `image_url` assinada e temporária.
- **Ownership** — Regra de que um usuário só acessa e altera os próprios dados.
- **Soft delete** — Exclusão lógica via `deleted_at`, sem apagar imediatamente o registro.
- **Apagados recentemente** — O que foi apagado (soft delete) e ainda pode voltar: memórias e jornadas, até o expurgo levar de vez (`PURGE_DELETED_AFTER_DAYS`, 30 dias). No app, o aviso com *Desfazer* e a lista em Configurações.
- **Fase da vida** — Capítulo que a pessoa reconhece na própria história (a faculdade, um recomeço). Opcional, sem lista predefinida; memórias e jornadas podem ser marcadas nela.
- **Lente** — Reler a timeline, as jornadas ou o atlas por uma fase. Inclui o que foi marcado na fase e as memórias de jornadas marcadas nela.
- **bbox** — Caixa geográfica (`min_lng,min_lat,max_lng,max_lat`) usada para recortar o mapa pela área visível.
