"""Initial schema: positions, cell stats, events, alerting, ground truth.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    op.execute(
        """
        CREATE TABLE positions (
            time          timestamptz      NOT NULL,
            hex           text             NOT NULL,
            lat           double precision NOT NULL,
            lon           double precision NOT NULL,
            alt_baro      integer,
            on_ground     boolean          NOT NULL DEFAULT false,
            nic           smallint,
            nac_p         smallint,
            gps_ok_before timestamptz,
            pos_type      text             NOT NULL,
            source        text             NOT NULL,
            flight        text,
            gs            real,
            vote          smallint         NOT NULL DEFAULT 0
        );
        SELECT create_hypertable('positions', by_range('time', INTERVAL '1 hour'));
        CREATE INDEX positions_hex_time_idx ON positions (hex, time DESC);
        ALTER TABLE positions SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'hex',
            timescaledb.compress_orderby = 'time DESC'
        );
        SELECT add_compression_policy('positions', INTERVAL '6 hours');
        SELECT add_retention_policy('positions', INTERVAL '30 days');
        """
    )

    op.execute(
        """
        CREATE TABLE cell_stats (
            time    timestamptz NOT NULL,
            cell    text        NOT NULL,
            total   integer     NOT NULL,
            bad     integer     NOT NULL,
            pct_bad real        NOT NULL,
            spoofed integer     NOT NULL DEFAULT 0
        );
        SELECT create_hypertable('cell_stats', by_range('time', INTERVAL '1 day'));
        CREATE INDEX cell_stats_cell_time_idx ON cell_stats (cell, time DESC);
        ALTER TABLE cell_stats SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'cell',
            timescaledb.compress_orderby = 'time DESC'
        );
        SELECT add_compression_policy('cell_stats', INTERVAL '2 days');
        SELECT add_retention_policy('cell_stats', INTERVAL '180 days');

        CREATE MATERIALIZED VIEW cell_stats_daily
        WITH (timescaledb.continuous) AS
        SELECT time_bucket(INTERVAL '1 day', time) AS day,
               cell,
               avg(pct_bad)  AS avg_pct_bad,
               max(pct_bad)  AS max_pct_bad,
               avg(total)    AS avg_total,
               count(*)      AS samples
        FROM cell_stats
        GROUP BY 1, 2
        WITH NO DATA;
        SELECT add_continuous_aggregate_policy('cell_stats_daily',
            start_offset => INTERVAL '3 days',
            end_offset => INTERVAL '1 hour',
            schedule_interval => INTERVAL '1 hour');
        """
    )

    op.execute(
        """
        CREATE TABLE spoof_reports (
            time             timestamptz NOT NULL,
            hex              text        NOT NULL,
            from_lat         double precision NOT NULL,
            from_lon         double precision NOT NULL,
            to_lat           double precision NOT NULL,
            to_lon           double precision NOT NULL,
            implied_speed_kt real NOT NULL,
            jump_nm          real NOT NULL
        );
        SELECT create_hypertable('spoof_reports', by_range('time', INTERVAL '1 day'));
        """
    )

    op.execute(
        """
        CREATE TABLE events (
            id                text PRIMARY KEY,
            kind              text        NOT NULL,
            status            text        NOT NULL,
            region            text,
            opened_at         timestamptz NOT NULL,
            confirmed_at      timestamptz,
            updated_at        timestamptz NOT NULL,
            closed_at         timestamptz,
            peak_pct_bad      real        NOT NULL DEFAULT 0,
            current_pct_bad   real        NOT NULL DEFAULT 0,
            max_affected      integer     NOT NULL DEFAULT 0,
            affected_aircraft integer     NOT NULL DEFAULT 0,
            severity          text        NOT NULL,
            cells             text[]      NOT NULL DEFAULT '{}',
            footprint         geometry(MultiPolygon, 4326),
            centroid          geometry(Point, 4326),
            merged_into       text
        );
        CREATE INDEX events_footprint_gix ON events USING gist (footprint);
        CREATE INDEX events_status_idx ON events (status, updated_at DESC);
        CREATE INDEX events_confirmed_idx ON events (confirmed_at DESC);

        CREATE TABLE event_snapshots (
            event_id  text        NOT NULL REFERENCES events (id) ON DELETE CASCADE,
            time      timestamptz NOT NULL,
            cells     integer     NOT NULL,
            affected  integer     NOT NULL,
            pct_bad   real        NOT NULL,
            footprint geometry(MultiPolygon, 4326),
            PRIMARY KEY (event_id, time)
        );
        """
    )

    op.execute(
        """
        CREATE TABLE users (
            id           bigserial PRIMARY KEY,
            email        text UNIQUE NOT NULL,
            api_key_hash text UNIQUE NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE areas (
            id         bigserial PRIMARY KEY,
            user_id    bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            name       text   NOT NULL,
            geom       geometry(Geometry, 4326) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX areas_geom_gix ON areas USING gist (geom);

        CREATE TABLE alert_rules (
            id           bigserial PRIMARY KEY,
            user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            area_id      bigint NOT NULL REFERENCES areas (id) ON DELETE CASCADE,
            kinds        text[] NOT NULL DEFAULT '{jamming,spoofing}',
            min_severity text   NOT NULL DEFAULT 'medium',
            channel      text   NOT NULL,
            target       text   NOT NULL,
            enabled      boolean NOT NULL DEFAULT true,
            created_at   timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE outbox (
            id           bigserial PRIMARY KEY,
            topic        text        NOT NULL,
            payload      jsonb       NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now(),
            processed_at timestamptz
        );
        CREATE INDEX outbox_pending_idx ON outbox (id) WHERE processed_at IS NULL;

        CREATE TABLE notifications (
            id              bigserial PRIMARY KEY,
            rule_id         bigint NOT NULL REFERENCES alert_rules (id) ON DELETE CASCADE,
            event_id        text   NOT NULL,
            change          text   NOT NULL,
            payload         jsonb  NOT NULL,
            status          text   NOT NULL DEFAULT 'pending',
            attempts        integer NOT NULL DEFAULT 0,
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            last_error      text,
            idempotency_key text UNIQUE NOT NULL,
            event_time      timestamptz NOT NULL,
            created_at      timestamptz NOT NULL DEFAULT now(),
            sent_at         timestamptz
        );
        CREATE INDEX notifications_due_idx ON notifications (next_attempt_at) WHERE status = 'pending';

        CREATE TABLE ground_truth_events (
            id         bigserial PRIMARY KEY,
            kind       text NOT NULL,
            label      text NOT NULL,
            source_url text,
            lat        double precision NOT NULL,
            lon        double precision NOT NULL,
            radius_nm  real NOT NULL,
            starts_at  timestamptz NOT NULL,
            ends_at    timestamptz NOT NULL
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS ground_truth_events, notifications, outbox, alert_rules, areas, users,
            event_snapshots, events, spoof_reports CASCADE;
        DROP MATERIALIZED VIEW IF EXISTS cell_stats_daily CASCADE;
        DROP TABLE IF EXISTS cell_stats, positions CASCADE;
        """
    )
