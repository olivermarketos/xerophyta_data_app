"""add annotations.blast2go_description and unique keys on annotation tables

Revision ID: c3d4e5f6a7b8
Revises: b7e1c2d3f4a5
Create Date: 2026-12-23 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3d4e5f6a7b8'
down_revision: Union[str, None] = 'b7e1c2d3f4a5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Blast2GO best-hit description, shown alongside `description` (the Arabidopsis top BLAST hit)
    op.add_column('annotations', sa.Column('blast2go_description', sa.Text(), nullable=True))

    # One annotation per gene, one row per GO term / enzyme code / InterPro ID.
    # Unique indexes enforce this in SQLite without rebuilding the tables.
    op.create_index('uq_annotations_gene_id', 'annotations', ['gene_id'], unique=True)
    op.create_index('uq_go_go_id', 'GO', ['go_id'], unique=True)
    op.create_index('uq_enzyme_codes_enzyme_code', 'enzyme_codes', ['enzyme_code'], unique=True)
    op.create_index('uq_interpro_interpro_id', 'interpro', ['interpro_id'], unique=True)


def downgrade() -> None:
    op.drop_index('uq_interpro_interpro_id', table_name='interpro')
    op.drop_index('uq_enzyme_codes_enzyme_code', table_name='enzyme_codes')
    op.drop_index('uq_go_go_id', table_name='GO')
    op.drop_index('uq_annotations_gene_id', table_name='annotations')
    with op.batch_alter_table('annotations') as batch_op:
        batch_op.drop_column('blast2go_description')
