from django.db import migrations


def setup_timescaledb(apps, schema_editor):
    """Enable TimescaleDB hypertable on PostgreSQL when extension is available."""
    if schema_editor.connection.vendor != 'postgresql':
        return

    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb';"
        )
        has_timescale = cursor.fetchone() is not None

        if not has_timescale:
            cursor.execute(
                'CREATE INDEX IF NOT EXISTS idx_obs_observed_at_brin '
                'ON airquality_airqualityobservation USING brin (observed_at);'
            )
            return

        cursor.execute('CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;')

        # TimescaleDB requires the partition column (observed_at) in the primary key.
        cursor.execute(
            """
            SELECT conname
            FROM pg_constraint
            WHERE conrelid = 'airquality_airqualityobservation'::regclass
              AND contype = 'p';
            """
        )
        pk_row = cursor.fetchone()
        if pk_row:
            pk_name = pk_row[0]
            cursor.execute(
                f'ALTER TABLE airquality_airqualityobservation DROP CONSTRAINT "{pk_name}";'
            )
            cursor.execute(
                'ALTER TABLE airquality_airqualityobservation '
                'ADD PRIMARY KEY (id, observed_at);'
            )

        cursor.execute(
            """
            SELECT create_hypertable(
                'airquality_airqualityobservation',
                'observed_at',
                chunk_time_interval => INTERVAL '7 days',
                if_not_exists => TRUE,
                migrate_data => TRUE
            );
            """
        )
        cursor.execute(
            """
            ALTER TABLE airquality_airqualityobservation SET (
                timescaledb.compress = true,
                timescaledb.compress_segmentby = 'location_id, source',
                timescaledb.compress_orderby = 'observed_at DESC'
            );
            """
        )
        cursor.execute(
            """
            SELECT add_compression_policy(
                'airquality_airqualityobservation',
                INTERVAL '30 days',
                if_not_exists => TRUE
            );
            """
        )


def noop_reverse(apps, schema_editor):
    """Reverse migration leaves hypertable intact."""


class Migration(migrations.Migration):

    dependencies = [
        ('airquality', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(setup_timescaledb, noop_reverse),
    ]
