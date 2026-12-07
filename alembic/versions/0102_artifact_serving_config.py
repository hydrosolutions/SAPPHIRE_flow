"""Bind a model artifact to its serving configuration."""

from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
ALTER TABLE model_artifacts ADD COLUMN serving_config_sha256 text;
ALTER TABLE model_artifacts ADD CONSTRAINT ck_model_artifacts_serving_config_sha256
 CHECK (serving_config_sha256 ~ '^[0-9a-f]{64}$');
ALTER TABLE protected_backup_health
 ADD COLUMN model_config_archives jsonb NOT NULL DEFAULT '[]'::jsonb;
CREATE FUNCTION refuse_artifact_serving_config_change() RETURNS trigger
 LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'model artifact serving configuration is immutable';
END $$;
CREATE TRIGGER protect_artifact_serving_config
 BEFORE UPDATE OF serving_config_sha256 ON model_artifacts
 FOR EACH ROW WHEN (
  OLD.serving_config_sha256 IS NOT NULL
  AND OLD.serving_config_sha256 IS DISTINCT FROM NEW.serving_config_sha256
 )
 EXECUTE FUNCTION refuse_artifact_serving_config_change();
""")


def downgrade() -> None:
    op.execute("""
DO $$
BEGIN
 IF EXISTS (
     SELECT 1 FROM model_artifacts WHERE serving_config_sha256 IS NOT NULL
 ) THEN
  RAISE EXCEPTION 'cannot downgrade with model configuration bindings';
 END IF;
END $$;
DROP TRIGGER protect_artifact_serving_config ON model_artifacts;
DROP FUNCTION refuse_artifact_serving_config_change();
ALTER TABLE model_artifacts DROP COLUMN serving_config_sha256;
ALTER TABLE protected_backup_health DROP COLUMN model_config_archives;
""")
