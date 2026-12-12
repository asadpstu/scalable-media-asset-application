"""Tenant worker slots held as PostgreSQL session advisory locks.

Revision ID: 0009_tenant_worker_slots
Revises: 0008_checksum_verification

``smas_try_tenant_slot(tenant, limit)`` takes the first free one of the tenant's
``limit`` slot locks for the calling session in a single round trip and returns
its key, or NULL when all are held. The lock lives exactly as long as the
worker's database session, so a crashed worker frees its slot at once and no
lease can expire under a running job. Only the holding session can release it.
"""
from alembic import op

revision = "0009_tenant_worker_slots"
down_revision = "0008_checksum_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE OR REPLACE FUNCTION smas_tenant_slot_key(p_tenant text, p_slot integer) RETURNS bigint
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT hashtextextended('smas-tenant-slot:' || p_tenant || ':' || p_slot, 0)
$$;
CREATE OR REPLACE FUNCTION smas_try_tenant_slot(p_tenant text, p_limit integer) RETURNS bigint
LANGUAGE plpgsql VOLATILE AS $$
DECLARE
  k bigint;
BEGIN
  FOR i IN 0 .. GREATEST(p_limit, 1) - 1 LOOP
    k := smas_tenant_slot_key(p_tenant, i);
    IF pg_try_advisory_lock(k) THEN
      RETURN k;
    END IF;
  END LOOP;
  RETURN NULL;
END
$$;
""")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS smas_try_tenant_slot(text, integer)")
    op.execute("DROP FUNCTION IF EXISTS smas_tenant_slot_key(text, integer)")
