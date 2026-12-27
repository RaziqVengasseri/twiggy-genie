"""rules of the current order kept with the cart, and one message at a time per conversation

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-27 07:10:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Only new columns that may be empty, so the version of the app that runs now keeps working.
    op.add_column('carts', sa.Column('order_rules', sa.JSON(), nullable=True))
    op.add_column('conversations', sa.Column('turn_id', sa.String(length=32), nullable=True))
    op.add_column('conversations', sa.Column('turn_until', sa.DateTime(), nullable=True))
    op.add_column('chat_messages', sa.Column('client_key', sa.String(length=110), nullable=True))
    op.create_index(op.f('ix_chat_messages_client_key'), 'chat_messages', ['client_key'], unique=True)


def downgrade() -> None:
    op.drop_index(op.f('ix_chat_messages_client_key'), table_name='chat_messages')
    with op.batch_alter_table('chat_messages') as messages:
        messages.drop_column('client_key')
    with op.batch_alter_table('conversations') as conversations:
        conversations.drop_column('turn_until')
        conversations.drop_column('turn_id')
    with op.batch_alter_table('carts') as carts:
        carts.drop_column('order_rules')
