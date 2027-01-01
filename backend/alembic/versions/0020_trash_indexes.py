"""memories e journeys: índice parcial das linhas APAGADAS

`GET /trash` ("Apagados recentemente") lista as memórias e jornadas apagadas
de uma pessoa, da exclusão mais recente para a mais antiga. Todo índice dessas
duas tabelas é parcial em `deleted_at IS NULL` — certo para o resto do sistema,
que nunca lê linha apagada, e inútil para esta consulta, que varreria a tabela
inteira, de todo mundo, a cada abertura da tela.

Estes dois são o espelho: parciais em `deleted_at IS NOT NULL`. Guardam só o
que está apagado e ainda não foi expurgado (um punhado de linhas por pessoa,
que o expurgo esvazia ao fim do prazo), já na ordem em que a lista lê — o
btree é percorrido de trás para a frente para dar (deleted_at DESC, id DESC).

Sem migração de dados.

Revision ID: 0020_trash_indexes
Revises: 0019_pending_file_deletions
Create Date: 2027-01-01

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020_trash_indexes"
down_revision: str | Sequence[str] | None = "0019_pending_file_deletions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_memories_user_deleted",
        "memories",
        ["user_id", "deleted_at", "id"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_index(
        "ix_journeys_user_deleted",
        "journeys",
        ["user_id", "deleted_at", "id"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_journeys_user_deleted", table_name="journeys")
    op.drop_index("ix_memories_user_deleted", table_name="memories")
