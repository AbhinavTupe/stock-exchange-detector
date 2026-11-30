BEGIN;

SET LOCAL search_path = pg_catalog;

CREATE SCHEMA operational;
CREATE SCHEMA reference;
CREATE SCHEMA evaluation;

CREATE TABLE operational.telemetry_stream (
    stream_id text NOT NULL,
    stream_name text NOT NULL,
    source_label text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    enabled boolean NOT NULL DEFAULT true,
    CONSTRAINT telemetry_stream_pk PRIMARY KEY (stream_id),
    CONSTRAINT telemetry_stream_name_uq UNIQUE (stream_name),
    CONSTRAINT telemetry_stream_id_source_label_uq
        UNIQUE (stream_id, source_label),
    CONSTRAINT telemetry_stream_id_nonempty_ck
        CHECK (btrim(stream_id) <> ''),
    CONSTRAINT telemetry_stream_name_nonempty_ck
        CHECK (btrim(stream_name) <> ''),
    CONSTRAINT telemetry_stream_source_label_nonempty_ck
        CHECK (btrim(source_label) <> '')
);

CREATE TABLE operational.market_schedule_version (
    schedule_version_id text NOT NULL,
    timezone_name text NOT NULL,
    source_description text,
    lifecycle_state text NOT NULL DEFAULT 'DRAFT',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    approved_at timestamptz,
    retired_at timestamptz,
    CONSTRAINT market_schedule_version_pk
        PRIMARY KEY (schedule_version_id),
    CONSTRAINT market_schedule_version_id_nonempty_ck
        CHECK (btrim(schedule_version_id) <> ''),
    CONSTRAINT market_schedule_timezone_nonempty_ck
        CHECK (btrim(timezone_name) <> ''),
    CONSTRAINT market_schedule_lifecycle_ck CHECK (
        (lifecycle_state = 'DRAFT' AND approved_at IS NULL AND retired_at IS NULL)
        OR
        (lifecycle_state = 'APPROVED' AND approved_at IS NOT NULL AND retired_at IS NULL)
        OR
        (lifecycle_state = 'RETIRED' AND approved_at IS NOT NULL
            AND retired_at IS NOT NULL AND retired_at >= approved_at)
    )
);

CREATE TABLE operational.market_calendar (
    local_date date NOT NULL,
    is_trading_day boolean NOT NULL,
    calendar_source text NOT NULL,
    schedule_version_id text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT market_calendar_pk PRIMARY KEY (local_date),
    CONSTRAINT market_calendar_date_schedule_uq
        UNIQUE (local_date, schedule_version_id),
    CONSTRAINT market_calendar_source_nonempty_ck
        CHECK (btrim(calendar_source) <> ''),
    CONSTRAINT market_calendar_schedule_fk
        FOREIGN KEY (schedule_version_id)
        REFERENCES operational.market_schedule_version (schedule_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

CREATE TABLE operational.market_session (
    schedule_version_id text NOT NULL,
    local_date date NOT NULL,
    session_phase text NOT NULL,
    interval_no integer NOT NULL,
    opens_at timestamptz NOT NULL,
    closes_at timestamptz NOT NULL,
    CONSTRAINT market_session_pk
        PRIMARY KEY (
            schedule_version_id, local_date, session_phase, interval_no
        ),
    CONSTRAINT market_session_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT market_session_interval_no_ck CHECK (interval_no > 0),
    CONSTRAINT market_session_interval_ck CHECK (closes_at > opens_at),
    CONSTRAINT market_session_schedule_fk
        FOREIGN KEY (schedule_version_id)
        REFERENCES operational.market_schedule_version (schedule_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT market_session_calendar_fk
        FOREIGN KEY (local_date, schedule_version_id)
        REFERENCES operational.market_calendar (local_date, schedule_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT
        DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE operational.telemetry_sample (
    stream_id text NOT NULL,
    sampled_at timestamptz NOT NULL,
    source_label text NOT NULL,
    cpu_pct double precision NOT NULL,
    ram_pct double precision NOT NULL,
    tps bigint NOT NULL,
    workload_context jsonb NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT telemetry_sample_pk PRIMARY KEY (stream_id, sampled_at),
    CONSTRAINT telemetry_sample_stream_label_fk
        FOREIGN KEY (stream_id, source_label)
        REFERENCES operational.telemetry_stream (stream_id, source_label)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT telemetry_sample_cpu_range_ck
        CHECK (cpu_pct >= 0 AND cpu_pct <= 100),
    CONSTRAINT telemetry_sample_ram_range_ck
        CHECK (ram_pct >= 0 AND ram_pct <= 100),
    CONSTRAINT telemetry_sample_tps_nonnegative_ck CHECK (tps >= 0),
    CONSTRAINT telemetry_sample_context_object_ck
        CHECK (jsonb_typeof(workload_context) = 'object')
);

CREATE TABLE operational.injection (
    injection_id uuid NOT NULL,
    stream_id text NOT NULL,
    injection_kind text NOT NULL,
    status text NOT NULL,
    requested_at timestamptz NOT NULL,
    scheduled_start_at timestamptz,
    expires_at timestamptz,
    started_at timestamptz,
    stopped_at timestamptz,
    duration_seconds integer NOT NULL,
    actual_duration_seconds double precision NOT NULL DEFAULT 0,
    samples_injected bigint NOT NULL DEFAULT 0,
    metric_sample_counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    first_sample_at timestamptz,
    last_sample_at timestamptz,
    legacy_cpu_deviation_pct double precision,
    execution_error text,
    CONSTRAINT injection_pk PRIMARY KEY (injection_id),
    CONSTRAINT injection_id_stream_uq UNIQUE (injection_id, stream_id),
    CONSTRAINT injection_stream_fk
        FOREIGN KEY (stream_id)
        REFERENCES operational.telemetry_stream (stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT injection_kind_nonempty_ck CHECK (btrim(injection_kind) <> ''),
    CONSTRAINT injection_status_ck CHECK (
        status IN ('pending', 'active', 'completed', 'stopped', 'expired', 'failed')
    ),
    CONSTRAINT injection_duration_ck CHECK (
        (legacy_cpu_deviation_pct IS NULL
            AND duration_seconds BETWEEN 1 AND 1800)
        OR
        (legacy_cpu_deviation_pct IS NOT NULL
            AND duration_seconds BETWEEN 5 AND 900
            AND legacy_cpu_deviation_pct BETWEEN 5 AND 30)
    ),
    CONSTRAINT injection_actual_duration_nonnegative_ck
        CHECK (
            actual_duration_seconds >= 0
            AND actual_duration_seconds < 'Infinity'::double precision
        ),
    CONSTRAINT injection_samples_nonnegative_ck CHECK (samples_injected >= 0),
    CONSTRAINT injection_metric_counts_object_ck
        CHECK (jsonb_typeof(metric_sample_counts) = 'object'),
    CONSTRAINT injection_sample_bounds_ck
        CHECK (
            (first_sample_at IS NULL AND last_sample_at IS NULL)
            OR
            (first_sample_at IS NOT NULL AND last_sample_at IS NOT NULL
                AND last_sample_at >= first_sample_at)
        )
);

CREATE TABLE operational.injection_target (
    injection_id uuid NOT NULL,
    metric text NOT NULL,
    direction text NOT NULL,
    target_value double precision NOT NULL,
    CONSTRAINT injection_target_pk PRIMARY KEY (injection_id, metric),
    CONSTRAINT injection_target_injection_fk
        FOREIGN KEY (injection_id)
        REFERENCES operational.injection (injection_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT injection_target_metric_ck
        CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT injection_target_direction_ck
        CHECK (direction IN ('HIGH', 'LOW')),
    CONSTRAINT injection_target_value_ck CHECK (
        (metric IN ('cpu', 'ram') AND target_value BETWEEN 0 AND 100)
        OR
        (metric = 'tps' AND target_value BETWEEN 0 AND 10000
            AND target_value = trunc(target_value))
    )
);

CREATE TABLE operational.injection_sample (
    injection_id uuid NOT NULL,
    stream_id text NOT NULL,
    sampled_at timestamptz NOT NULL,
    metric text NOT NULL,
    CONSTRAINT injection_sample_pk
        PRIMARY KEY (injection_id, stream_id, sampled_at, metric),
    CONSTRAINT injection_sample_injection_stream_fk
        FOREIGN KEY (injection_id, stream_id)
        REFERENCES operational.injection (injection_id, stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT injection_sample_target_fk
        FOREIGN KEY (injection_id, metric)
        REFERENCES operational.injection_target (injection_id, metric)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT injection_sample_telemetry_fk
        FOREIGN KEY (stream_id, sampled_at)
        REFERENCES operational.telemetry_sample (stream_id, sampled_at)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

CREATE TABLE reference.dataset_version (
    reference_version_id uuid NOT NULL,
    version_name text NOT NULL,
    status text NOT NULL DEFAULT 'DRAFT',
    source_kind text NOT NULL,
    generator_version text,
    parameters jsonb NOT NULL,
    timezone_name text NOT NULL,
    calendar_version text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    approved_at timestamptz,
    retired_at timestamptz,
    content_sha256 text,
    CONSTRAINT dataset_version_pk PRIMARY KEY (reference_version_id),
    CONSTRAINT dataset_version_name_uq UNIQUE (version_name),
    CONSTRAINT dataset_version_name_nonempty_ck
        CHECK (btrim(version_name) <> ''),
    CONSTRAINT dataset_version_source_kind_nonempty_ck
        CHECK (btrim(source_kind) <> ''),
    CONSTRAINT dataset_version_timezone_nonempty_ck
        CHECK (btrim(timezone_name) <> ''),
    CONSTRAINT dataset_version_parameters_object_ck
        CHECK (jsonb_typeof(parameters) = 'object'),
    CONSTRAINT dataset_version_status_ck CHECK (
        status IN ('DRAFT', 'APPROVED', 'RETIRED')
    ),
    CONSTRAINT dataset_version_lifecycle_ck CHECK (
        (status = 'DRAFT' AND approved_at IS NULL AND retired_at IS NULL)
        OR
        (status = 'APPROVED' AND approved_at IS NOT NULL AND retired_at IS NULL)
        OR
        (status = 'RETIRED' AND approved_at IS NOT NULL
            AND retired_at IS NOT NULL AND retired_at >= approved_at)
    )
);

CREATE TABLE reference.dataset_slot (
    reference_version_id uuid NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    CONSTRAINT dataset_slot_pk
        PRIMARY KEY (reference_version_id, session_phase, slot_start_local),
    CONSTRAINT dataset_slot_version_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT dataset_slot_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT dataset_slot_quarter_hour_ck
        CHECK (extract(second FROM slot_start_local) = 0
            AND extract(minute FROM slot_start_local)::integer % 15 = 0)
);

CREATE TABLE reference.telemetry_sample (
    reference_version_id uuid NOT NULL,
    sampled_at timestamptz NOT NULL,
    source_label text NOT NULL,
    cpu_pct double precision NOT NULL,
    ram_pct double precision NOT NULL,
    tps bigint NOT NULL,
    workload_context jsonb NOT NULL,
    CONSTRAINT reference_telemetry_sample_pk
        PRIMARY KEY (reference_version_id, sampled_at),
    CONSTRAINT reference_telemetry_sample_version_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT reference_telemetry_cpu_range_ck
        CHECK (cpu_pct >= 0 AND cpu_pct <= 100),
    CONSTRAINT reference_telemetry_ram_range_ck
        CHECK (ram_pct >= 0 AND ram_pct <= 100),
    CONSTRAINT reference_telemetry_tps_nonnegative_ck CHECK (tps >= 0),
    CONSTRAINT reference_telemetry_context_object_ck
        CHECK (jsonb_typeof(workload_context) = 'object')
);

CREATE TABLE reference.bucket_15m (
    reference_version_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    bucket_end timestamptz NOT NULL,
    trading_date date NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    data_origin text NOT NULL,
    sample_count integer NOT NULL,
    unique_second_count integer NOT NULL,
    expected_sample_count integer NOT NULL,
    coverage_pct double precision NOT NULL,
    invalid_count integer NOT NULL,
    duplicate_second_count integer NOT NULL,
    structural_invalid_count integer NOT NULL,
    injected_sample_count integer NOT NULL,
    is_complete boolean NOT NULL,
    is_contaminated boolean NOT NULL,
    is_trading_day boolean NOT NULL,
    confirmed_anomalous boolean NOT NULL,
    aggregated_at timestamptz NOT NULL,
    source_provenance jsonb NOT NULL,
    CONSTRAINT bucket_15m_pk
        PRIMARY KEY (reference_version_id, bucket_start),
    CONSTRAINT bucket_15m_version_start_phase_slot_uq
        UNIQUE (
            reference_version_id, bucket_start, session_phase, slot_start_local
        ),
    CONSTRAINT bucket_15m_version_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT bucket_15m_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT bucket_15m_data_origin_nonempty_ck
        CHECK (btrim(data_origin) <> ''),
    CONSTRAINT bucket_15m_duration_ck
        CHECK (bucket_end - bucket_start = interval '15 minutes'),
    CONSTRAINT bucket_15m_counts_nonnegative_ck CHECK (
        sample_count >= 0
        AND unique_second_count >= 0
        AND expected_sample_count >= 0
        AND invalid_count >= 0
        AND duplicate_second_count >= 0
        AND structural_invalid_count >= 0
        AND injected_sample_count >= 0
    ),
    CONSTRAINT bucket_15m_expected_count_ck CHECK (expected_sample_count = 900),
    CONSTRAINT bucket_15m_coverage_ck CHECK (coverage_pct BETWEEN 0 AND 100),
    CONSTRAINT bucket_15m_source_provenance_object_ck
        CHECK (jsonb_typeof(source_provenance) = 'object')
);

CREATE TABLE reference.bucket_sample (
    reference_version_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    sampled_at timestamptz NOT NULL,
    CONSTRAINT bucket_sample_pk
        PRIMARY KEY (reference_version_id, bucket_start, sampled_at),
    CONSTRAINT bucket_sample_version_sample_uq
        UNIQUE (reference_version_id, sampled_at),
    CONSTRAINT bucket_sample_bucket_fk
        FOREIGN KEY (reference_version_id, bucket_start)
        REFERENCES reference.bucket_15m (reference_version_id, bucket_start)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT bucket_sample_telemetry_fk
        FOREIGN KEY (reference_version_id, sampled_at)
        REFERENCES reference.telemetry_sample (reference_version_id, sampled_at)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

CREATE TABLE reference.selected_bucket (
    reference_version_id uuid NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    ordinal smallint NOT NULL,
    bucket_start timestamptz NOT NULL,
    CONSTRAINT selected_bucket_pk
        PRIMARY KEY (
            reference_version_id, session_phase, slot_start_local, ordinal
        ),
    CONSTRAINT selected_bucket_version_phase_slot_bucket_uq
        UNIQUE (
            reference_version_id, session_phase, slot_start_local, bucket_start
        ),
    CONSTRAINT selected_bucket_version_phase_slot_ordinal_bucket_uq
        UNIQUE (
            reference_version_id, session_phase, slot_start_local,
            ordinal, bucket_start
        ),
    CONSTRAINT selected_bucket_slot_fk
        FOREIGN KEY (reference_version_id, session_phase, slot_start_local)
        REFERENCES reference.dataset_slot (
            reference_version_id, session_phase, slot_start_local
        )
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT selected_bucket_bucket_fk
        FOREIGN KEY (
            reference_version_id, bucket_start, session_phase, slot_start_local
        )
        REFERENCES reference.bucket_15m (
            reference_version_id, bucket_start, session_phase, slot_start_local
        )
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT selected_bucket_ordinal_ck CHECK (ordinal BETWEEN 1 AND 7)
);

CREATE TABLE operational.detector_readiness (
    stream_id text NOT NULL,
    reference_version_id uuid NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    readiness_state text NOT NULL,
    eligible_bucket_count integer NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    explanation text NOT NULL,
    CONSTRAINT detector_readiness_pk
        PRIMARY KEY (
            stream_id, reference_version_id, session_phase, slot_start_local
        ),
    CONSTRAINT detector_readiness_stream_fk
        FOREIGN KEY (stream_id)
        REFERENCES operational.telemetry_stream (stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT detector_readiness_version_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT detector_readiness_state_ck CHECK (
        readiness_state IN ('BASELINE_READY', 'INSUFFICIENT_DATA')
    ),
    CONSTRAINT detector_readiness_count_nonnegative_ck
        CHECK (eligible_bucket_count >= 0),
    CONSTRAINT detector_readiness_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT detector_readiness_slot_quarter_hour_ck
        CHECK (extract(second FROM slot_start_local) = 0
            AND extract(minute FROM slot_start_local)::integer % 15 = 0)
);

CREATE TABLE operational.evaluator_checkpoint (
    stream_id text NOT NULL,
    scorer_version text NOT NULL,
    bootstrap_endpoint_at timestamptz NOT NULL,
    last_processed_endpoint_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT evaluator_checkpoint_pk PRIMARY KEY (stream_id, scorer_version),
    CONSTRAINT evaluator_checkpoint_stream_fk
        FOREIGN KEY (stream_id)
        REFERENCES operational.telemetry_stream (stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluator_checkpoint_bootstrap_sample_fk
        FOREIGN KEY (stream_id, bootstrap_endpoint_at)
        REFERENCES operational.telemetry_sample (stream_id, sampled_at)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluator_checkpoint_last_sample_fk
        FOREIGN KEY (stream_id, last_processed_endpoint_at)
        REFERENCES operational.telemetry_sample (stream_id, sampled_at)
        MATCH SIMPLE ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluator_checkpoint_scorer_nonempty_ck
        CHECK (btrim(scorer_version) <> ''),
    CONSTRAINT evaluator_checkpoint_monotonic_ck
        CHECK (
            last_processed_endpoint_at IS NULL
            OR last_processed_endpoint_at >= bootstrap_endpoint_at
        )
);

CREATE TABLE operational.evaluation_attempt (
    attempt_id uuid NOT NULL,
    stream_id text NOT NULL,
    evaluation_at timestamptz NOT NULL,
    scorer_version text NOT NULL,
    attempt_number integer NOT NULL,
    reference_version_id uuid,
    session_phase text,
    slot_start_local time without time zone,
    injection_id uuid,
    status text NOT NULL DEFAULT 'STARTED',
    attempt_limit integer NOT NULL,
    worker_id text NOT NULL,
    claim_token uuid NOT NULL,
    lease_expires_at timestamptz NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    outcome_reason text,
    skip_resolution_kind text,
    resolved_by text,
    resolved_at timestamptz,
    resolution_reason text,
    CONSTRAINT evaluation_attempt_pk PRIMARY KEY (attempt_id),
    CONSTRAINT evaluation_attempt_endpoint_number_uq
        UNIQUE (stream_id, evaluation_at, scorer_version, attempt_number),
    CONSTRAINT evaluation_attempt_decision_target_uq
        UNIQUE (
            attempt_id, reference_version_id, session_phase,
            slot_start_local, evaluation_at
        ),
    CONSTRAINT evaluation_attempt_stream_fk
        FOREIGN KEY (stream_id)
        REFERENCES operational.telemetry_stream (stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_attempt_checkpoint_fk
        FOREIGN KEY (stream_id, scorer_version)
        REFERENCES operational.evaluator_checkpoint (stream_id, scorer_version)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_attempt_endpoint_sample_fk
        FOREIGN KEY (stream_id, evaluation_at)
        REFERENCES operational.telemetry_sample (stream_id, sampled_at)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_attempt_reference_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_attempt_injection_stream_fk
        FOREIGN KEY (injection_id, stream_id)
        REFERENCES operational.injection (injection_id, stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_attempt_scorer_nonempty_ck
        CHECK (btrim(scorer_version) <> ''),
    CONSTRAINT evaluation_attempt_number_ck CHECK (attempt_number > 0),
    CONSTRAINT evaluation_attempt_limit_ck CHECK (attempt_limit > 0),
    CONSTRAINT evaluation_attempt_worker_nonempty_ck CHECK (btrim(worker_id) <> ''),
    CONSTRAINT evaluation_attempt_lease_ck
        CHECK (lease_expires_at > started_at),
    CONSTRAINT evaluation_attempt_completed_at_ck
        CHECK (completed_at IS NULL OR completed_at >= started_at),
    CONSTRAINT evaluation_attempt_cadence_ck
        CHECK (extract(second FROM evaluation_at)::integer % 15 = 0),
    CONSTRAINT evaluation_attempt_session_pair_ck
        CHECK ((session_phase IS NULL) = (slot_start_local IS NULL)),
    CONSTRAINT evaluation_attempt_session_phase_ck CHECK (
        session_phase IS NULL
        OR session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT evaluation_attempt_slot_quarter_hour_ck CHECK (
        slot_start_local IS NULL
        OR (
            extract(second FROM slot_start_local) = 0
            AND extract(minute FROM slot_start_local)::integer % 15 = 0
        )
    ),
    CONSTRAINT evaluation_attempt_status_ck CHECK (
        status IN ('STARTED', 'SCORED', 'SKIPPED', 'FAILED', 'INSUFFICIENT_DATA')
    ),
    CONSTRAINT evaluation_attempt_outcome_fields_ck CHECK (
        (
            status = 'STARTED'
            AND completed_at IS NULL
            AND outcome_reason IS NULL
            AND skip_resolution_kind IS NULL
            AND resolved_by IS NULL
            AND resolved_at IS NULL
            AND resolution_reason IS NULL
        )
        OR
        (
            status = 'SCORED'
            AND completed_at IS NOT NULL
            AND reference_version_id IS NOT NULL
            AND session_phase IS NOT NULL
            AND slot_start_local IS NOT NULL
            AND outcome_reason IS NULL
            AND skip_resolution_kind IS NULL
            AND resolved_by IS NULL
            AND resolved_at IS NULL
            AND resolution_reason IS NULL
        )
        OR
        (
            status IN ('FAILED', 'INSUFFICIENT_DATA')
            AND completed_at IS NOT NULL
            AND outcome_reason IS NOT NULL
            AND btrim(outcome_reason) <> ''
            AND skip_resolution_kind IS NULL
            AND resolved_by IS NULL
            AND resolved_at IS NULL
            AND resolution_reason IS NULL
        )
        OR
        (
            status = 'SKIPPED'
            AND completed_at IS NOT NULL
            AND outcome_reason IS NOT NULL
            AND btrim(outcome_reason) <> ''
            AND skip_resolution_kind IS NOT NULL
            AND skip_resolution_kind IN (
                'POLICY_TERMINAL_SKIP', 'OPERATOR_TERMINAL_SKIP'
            )
            AND (
                (
                    skip_resolution_kind = 'POLICY_TERMINAL_SKIP'
                    AND resolved_by IS NULL
                    AND resolved_at IS NULL
                    AND resolution_reason IS NULL
                )
                OR
                (
                    skip_resolution_kind = 'OPERATOR_TERMINAL_SKIP'
                    AND resolved_by IS NOT NULL
                    AND btrim(resolved_by) <> ''
                    AND resolved_at IS NOT NULL
                    AND resolution_reason IS NOT NULL
                    AND btrim(resolution_reason) <> ''
                )
            )
        )
    )
);

CREATE TABLE operational.phase11_18_decision (
    attempt_id uuid NOT NULL,
    metric text NOT NULL,
    reference_version_id uuid NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    window_start timestamptz NOT NULL,
    window_end timestamptz NOT NULL,
    sample_count integer NOT NULL,
    status text NOT NULL,
    direction text NOT NULL,
    target_mean double precision NOT NULL,
    expected_mean double precision NOT NULL,
    robust_scale double precision NOT NULL,
    score double precision NOT NULL,
    threshold double precision NOT NULL,
    longest_abnormal_run_seconds integer NOT NULL,
    persistence_required_seconds integer NOT NULL,
    detection_latency_seconds double precision,
    explanation text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT phase11_18_decision_pk PRIMARY KEY (attempt_id, metric),
    CONSTRAINT phase11_18_decision_provenance_target_uq
        UNIQUE (
            attempt_id, metric, reference_version_id,
            session_phase, slot_start_local
        ),
    CONSTRAINT phase11_18_decision_attempt_endpoint_fk
        FOREIGN KEY (
            attempt_id, reference_version_id, session_phase,
            slot_start_local, window_end
        )
        REFERENCES operational.evaluation_attempt (
            attempt_id, reference_version_id, session_phase,
            slot_start_local, evaluation_at
        )
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT phase11_18_decision_metric_ck
        CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT phase11_18_decision_status_ck
        CHECK (status IN ('NORMAL', 'HIGH_ANOMALY', 'LOW_ANOMALY')),
    CONSTRAINT phase11_18_decision_direction_ck CHECK (
        (status = 'NORMAL' AND direction IN ('HIGH', 'LOW'))
        OR (status = 'HIGH_ANOMALY' AND direction = 'HIGH')
        OR (status = 'LOW_ANOMALY' AND direction = 'LOW')
    ),
    CONSTRAINT phase11_18_decision_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT phase11_18_decision_slot_quarter_hour_ck
        CHECK (extract(second FROM slot_start_local) = 0
            AND extract(minute FROM slot_start_local)::integer % 15 = 0),
    CONSTRAINT phase11_18_decision_sample_count_ck CHECK (sample_count = 60),
    CONSTRAINT phase11_18_decision_window_order_ck
        CHECK (window_start <= window_end),
    CONSTRAINT phase11_18_decision_metric_means_ck CHECK (
        (metric IN ('cpu', 'ram')
            AND target_mean BETWEEN 0 AND 100
            AND expected_mean BETWEEN 0 AND 100)
        OR
        (metric = 'tps'
            AND target_mean >= 0 AND target_mean < 'Infinity'::double precision
            AND expected_mean >= 0 AND expected_mean < 'Infinity'::double precision)
    ),
    CONSTRAINT phase11_18_decision_scale_ck
        CHECK (
            robust_scale >= CASE WHEN metric = 'tps' THEN 150 ELSE 1 END
            AND robust_scale < 'Infinity'::double precision
        ),
    CONSTRAINT phase11_18_decision_score_ck
        CHECK (score >= 0 AND score < 'Infinity'::double precision),
    CONSTRAINT phase11_18_decision_score_formula_ck CHECK (
        abs(score - abs((target_mean - expected_mean) / robust_scale))
            <= 1e-12 * greatest(1.0, score)
    ),
    CONSTRAINT phase11_18_decision_direction_formula_ck CHECK (
        (target_mean >= expected_mean AND direction = 'HIGH')
        OR (target_mean < expected_mean AND direction = 'LOW')
    ),
    CONSTRAINT phase11_18_decision_threshold_ck
        CHECK (threshold = 4.0 AND threshold < 'Infinity'::double precision),
    CONSTRAINT phase11_18_decision_run_ck
        CHECK (longest_abnormal_run_seconds BETWEEN 0 AND 60),
    CONSTRAINT phase11_18_decision_persistence_ck
        CHECK (persistence_required_seconds = 10),
    CONSTRAINT phase11_18_decision_score_status_ck CHECK (
        (
            score >= threshold AND longest_abnormal_run_seconds >= 10
            AND status IN ('HIGH_ANOMALY', 'LOW_ANOMALY')
        )
        OR
        (
            (score < threshold OR longest_abnormal_run_seconds < 10)
            AND status = 'NORMAL'
        )
    ),
    CONSTRAINT phase11_18_decision_latency_ck CHECK (
        detection_latency_seconds IS NULL
        OR (
            detection_latency_seconds >= 0
            AND detection_latency_seconds < 'Infinity'::double precision
        )
    )
);

CREATE TABLE operational.decision_reference_bucket (
    attempt_id uuid NOT NULL,
    metric text NOT NULL,
    reference_version_id uuid NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    ordinal smallint NOT NULL,
    bucket_start timestamptz NOT NULL,
    CONSTRAINT decision_reference_bucket_pk
        PRIMARY KEY (attempt_id, metric, ordinal),
    CONSTRAINT decision_reference_bucket_decision_fk
        FOREIGN KEY (
            attempt_id, metric, reference_version_id,
            session_phase, slot_start_local
        )
        REFERENCES operational.phase11_18_decision (
            attempt_id, metric, reference_version_id,
            session_phase, slot_start_local
        )
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT decision_reference_bucket_member_fk
        FOREIGN KEY (
            reference_version_id, session_phase, slot_start_local,
            ordinal, bucket_start
        )
        REFERENCES reference.selected_bucket (
            reference_version_id, session_phase, slot_start_local,
            ordinal, bucket_start
        )
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT decision_reference_bucket_ordinal_ck
        CHECK (ordinal BETWEEN 1 AND 7)
);

CREATE TABLE operational.anomaly_event (
    event_id uuid NOT NULL,
    stream_id text NOT NULL,
    metric text NOT NULL,
    status text NOT NULL,
    started_at timestamptz NOT NULL,
    last_detected_at timestamptz NOT NULL,
    closed_at timestamptz,
    severity text,
    peak_score double precision NOT NULL,
    explanation text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT anomaly_event_pk PRIMARY KEY (event_id),
    CONSTRAINT anomaly_event_stream_fk
        FOREIGN KEY (stream_id)
        REFERENCES operational.telemetry_stream (stream_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT anomaly_event_metric_ck CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT anomaly_event_close_ck
        CHECK (closed_at IS NULL OR closed_at >= started_at),
    CONSTRAINT anomaly_event_last_detected_ck
        CHECK (last_detected_at >= started_at),
    CONSTRAINT anomaly_event_peak_score_ck
        CHECK (peak_score >= 0 AND peak_score < 'Infinity'::double precision)
);

CREATE TABLE evaluation.dataset (
    dataset_id uuid NOT NULL,
    name text NOT NULL,
    source_kind text NOT NULL,
    metadata jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    content_sha256 text,
    CONSTRAINT evaluation_dataset_pk PRIMARY KEY (dataset_id),
    CONSTRAINT evaluation_dataset_name_uq UNIQUE (name),
    CONSTRAINT evaluation_dataset_name_nonempty_ck CHECK (btrim(name) <> ''),
    CONSTRAINT evaluation_dataset_source_kind_nonempty_ck
        CHECK (btrim(source_kind) <> ''),
    CONSTRAINT evaluation_dataset_metadata_object_ck
        CHECK (jsonb_typeof(metadata) = 'object')
);

CREATE TABLE evaluation.bucket (
    dataset_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    bucket_end timestamptz NOT NULL,
    trading_date date NOT NULL,
    session_phase text NOT NULL,
    slot_start_local time without time zone NOT NULL,
    CONSTRAINT evaluation_bucket_pk PRIMARY KEY (dataset_id, bucket_start),
    CONSTRAINT evaluation_bucket_dataset_fk
        FOREIGN KEY (dataset_id)
        REFERENCES evaluation.dataset (dataset_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_bucket_interval_ck CHECK (bucket_end > bucket_start),
    CONSTRAINT evaluation_bucket_phase_ck CHECK (
        session_phase IN ('opening', 'active_trading', 'closing')
    ),
    CONSTRAINT evaluation_bucket_slot_quarter_hour_ck
        CHECK (extract(second FROM slot_start_local) = 0
            AND extract(minute FROM slot_start_local)::integer % 15 = 0)
);

CREATE TABLE evaluation.incident (
    dataset_id uuid NOT NULL,
    incident_id uuid NOT NULL,
    metric text NOT NULL,
    scenario text NOT NULL,
    severity text,
    direction text,
    started_at timestamptz NOT NULL,
    ended_at timestamptz NOT NULL,
    duration_seconds integer NOT NULL,
    magnitude double precision,
    metadata jsonb NOT NULL,
    CONSTRAINT evaluation_incident_pk PRIMARY KEY (dataset_id, incident_id),
    CONSTRAINT evaluation_incident_dataset_fk
        FOREIGN KEY (dataset_id)
        REFERENCES evaluation.dataset (dataset_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_incident_metric_ck
        CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT evaluation_incident_direction_ck
        CHECK (direction IS NULL OR direction IN ('HIGH', 'LOW')),
    CONSTRAINT evaluation_incident_interval_ck CHECK (ended_at >= started_at),
    CONSTRAINT evaluation_incident_duration_ck CHECK (duration_seconds >= 0),
    CONSTRAINT evaluation_incident_magnitude_ck CHECK (
        magnitude IS NULL OR
        (magnitude > '-Infinity'::double precision
            AND magnitude < 'Infinity'::double precision)
    ),
    CONSTRAINT evaluation_incident_metadata_object_ck
        CHECK (jsonb_typeof(metadata) = 'object')
);

CREATE TABLE evaluation.label (
    dataset_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    metric text NOT NULL,
    is_anomaly boolean NOT NULL,
    incident_id uuid,
    label_source text NOT NULL,
    CONSTRAINT evaluation_label_pk
        PRIMARY KEY (dataset_id, bucket_start, metric),
    CONSTRAINT evaluation_label_bucket_fk
        FOREIGN KEY (dataset_id, bucket_start)
        REFERENCES evaluation.bucket (dataset_id, bucket_start)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_label_incident_fk
        FOREIGN KEY (dataset_id, incident_id)
        REFERENCES evaluation.incident (dataset_id, incident_id)
        MATCH SIMPLE ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_label_metric_ck CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT evaluation_label_source_nonempty_ck
        CHECK (btrim(label_source) <> '')
);

CREATE TABLE evaluation.split_assignment (
    dataset_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    split_name text NOT NULL,
    CONSTRAINT evaluation_split_assignment_pk
        PRIMARY KEY (dataset_id, bucket_start),
    CONSTRAINT evaluation_split_assignment_bucket_fk
        FOREIGN KEY (dataset_id, bucket_start)
        REFERENCES evaluation.bucket (dataset_id, bucket_start)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_split_assignment_name_nonempty_ck
        CHECK (btrim(split_name) <> '')
);

CREATE TABLE evaluation.detector_run (
    run_id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    detector_name text NOT NULL,
    scorer_version text NOT NULL,
    reference_version_id uuid,
    configuration jsonb NOT NULL,
    code_hash text,
    started_at timestamptz NOT NULL,
    completed_at timestamptz,
    CONSTRAINT evaluation_detector_run_pk PRIMARY KEY (run_id),
    CONSTRAINT evaluation_detector_run_dataset_uq UNIQUE (run_id, dataset_id),
    CONSTRAINT evaluation_detector_run_dataset_fk
        FOREIGN KEY (dataset_id)
        REFERENCES evaluation.dataset (dataset_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_detector_run_reference_fk
        FOREIGN KEY (reference_version_id)
        REFERENCES reference.dataset_version (reference_version_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_detector_run_name_nonempty_ck
        CHECK (btrim(detector_name) <> ''),
    CONSTRAINT evaluation_detector_run_scorer_nonempty_ck
        CHECK (btrim(scorer_version) <> ''),
    CONSTRAINT evaluation_detector_run_configuration_object_ck
        CHECK (jsonb_typeof(configuration) = 'object'),
    CONSTRAINT evaluation_detector_run_interval_ck
        CHECK (completed_at IS NULL OR completed_at >= started_at)
);

CREATE TABLE evaluation.detector_result (
    run_id uuid NOT NULL,
    dataset_id uuid NOT NULL,
    bucket_start timestamptz NOT NULL,
    metric text NOT NULL,
    status text NOT NULL,
    score double precision,
    threshold double precision,
    latency_seconds double precision,
    reason text,
    trace jsonb,
    CONSTRAINT evaluation_detector_result_pk
        PRIMARY KEY (run_id, bucket_start, metric),
    CONSTRAINT evaluation_detector_result_run_dataset_fk
        FOREIGN KEY (run_id, dataset_id)
        REFERENCES evaluation.detector_run (run_id, dataset_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_detector_result_dataset_bucket_fk
        FOREIGN KEY (dataset_id, bucket_start)
        REFERENCES evaluation.bucket (dataset_id, bucket_start)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT evaluation_detector_result_metric_ck
        CHECK (metric IN ('cpu', 'ram', 'tps')),
    CONSTRAINT evaluation_detector_result_score_ck CHECK (
        score IS NULL OR (score >= 0 AND score < 'Infinity'::double precision)
    ),
    CONSTRAINT evaluation_detector_result_threshold_ck CHECK (
        threshold IS NULL OR
        (threshold > 0 AND threshold < 'Infinity'::double precision)
    ),
    CONSTRAINT evaluation_detector_result_latency_ck CHECK (
        latency_seconds IS NULL OR
        (latency_seconds >= 0 AND latency_seconds < 'Infinity'::double precision)
    ),
    CONSTRAINT evaluation_detector_result_trace_object_ck CHECK (
        trace IS NULL OR jsonb_typeof(trace) = 'object'
    )
);

CREATE INDEX market_calendar_trading_date_idx
    ON operational.market_calendar (is_trading_day, local_date);
CREATE INDEX market_session_phase_opens_idx
    ON operational.market_session (schedule_version_id, session_phase, opens_at);
CREATE INDEX telemetry_sample_stream_sampled_desc_idx
    ON operational.telemetry_sample (stream_id, sampled_at DESC);
CREATE INDEX detector_readiness_version_slot_idx
    ON operational.detector_readiness
        (reference_version_id, session_phase, slot_start_local);
CREATE INDEX evaluator_attempt_endpoint_status_idx
    ON operational.evaluation_attempt
        (stream_id, scorer_version, evaluation_at, status);
CREATE UNIQUE INDEX evaluator_attempt_one_started_endpoint_uq
    ON operational.evaluation_attempt
        (stream_id, evaluation_at, scorer_version)
    WHERE status = 'STARTED';
CREATE UNIQUE INDEX evaluator_attempt_one_terminal_endpoint_uq
    ON operational.evaluation_attempt
        (stream_id, evaluation_at, scorer_version)
    WHERE status IN ('SCORED', 'SKIPPED');
CREATE INDEX anomaly_event_stream_started_idx
    ON operational.anomaly_event (stream_id, started_at DESC);
CREATE INDEX anomaly_event_status_detected_idx
    ON operational.anomaly_event (status, last_detected_at DESC);
CREATE INDEX injection_stream_requested_idx
    ON operational.injection (stream_id, requested_at DESC);
CREATE INDEX injection_pending_active_idx
    ON operational.injection (status)
    WHERE status IN ('pending', 'active');
CREATE INDEX injection_sample_stream_time_idx
    ON operational.injection_sample (stream_id, sampled_at);

CREATE INDEX reference_telemetry_version_time_idx
    ON reference.telemetry_sample (reference_version_id, sampled_at);
CREATE INDEX reference_bucket_version_slot_date_idx
    ON reference.bucket_15m
        (reference_version_id, session_phase, slot_start_local, trading_date DESC);
CREATE INDEX reference_bucket_eligible_candidates_idx
    ON reference.bucket_15m
        (reference_version_id, session_phase, slot_start_local,
         trading_date DESC, bucket_start DESC)
    WHERE data_origin = 'historical_synthetic'
      AND is_complete
      AND NOT is_contaminated
      AND is_trading_day
      AND NOT confirmed_anomalous
      AND structural_invalid_count = 0
      AND duplicate_second_count = 0
      AND injected_sample_count = 0
      AND unique_second_count = 900
      AND coverage_pct = 100;

CREATE INDEX evaluation_bucket_dataset_date_idx
    ON evaluation.bucket (dataset_id, trading_date, bucket_start);
CREATE INDEX evaluation_split_name_bucket_idx
    ON evaluation.split_assignment (dataset_id, split_name, bucket_start);
CREATE INDEX evaluation_detector_result_run_metric_status_idx
    ON evaluation.detector_result (run_id, metric, status);

CREATE FUNCTION operational.guard_market_schedule_version()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.lifecycle_state <> 'DRAFT'
           OR NEW.approved_at IS NOT NULL
           OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'market schedules must be created as DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1
              FROM pg_catalog.pg_timezone_names
             WHERE name = NEW.timezone_name
        ) THEN
            RAISE EXCEPTION 'timezone_name must identify a PostgreSQL IANA timezone'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.lifecycle_state <> 'DRAFT' THEN
            RAISE EXCEPTION 'only DRAFT market schedules may be deleted'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;

    IF NEW.schedule_version_id IS DISTINCT FROM OLD.schedule_version_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'market schedule identity and creation time are immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF OLD.lifecycle_state = 'DRAFT'
       AND NEW.lifecycle_state = 'DRAFT' THEN
        IF NEW.approved_at IS NOT NULL OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'DRAFT schedules cannot have lifecycle timestamps'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1
              FROM pg_catalog.pg_timezone_names
             WHERE name = NEW.timezone_name
        ) THEN
            RAISE EXCEPTION 'timezone_name must identify a PostgreSQL IANA timezone'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.lifecycle_state = 'DRAFT'
       AND NEW.lifecycle_state = 'APPROVED' THEN
        IF NEW.timezone_name IS DISTINCT FROM OLD.timezone_name
           OR NEW.source_description IS DISTINCT FROM OLD.source_description
           OR NEW.approved_at IS NULL
           OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'invalid DRAFT to APPROVED schedule transition'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.lifecycle_state = 'APPROVED'
       AND NEW.lifecycle_state = 'RETIRED' THEN
        IF NEW.timezone_name IS DISTINCT FROM OLD.timezone_name
           OR NEW.source_description IS DISTINCT FROM OLD.source_description
           OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
           OR NEW.retired_at IS NULL THEN
            RAISE EXCEPTION 'invalid APPROVED to RETIRED schedule transition'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'invalid or immutable market schedule transition: % to %',
        OLD.lifecycle_state, NEW.lifecycle_state
        USING ERRCODE = 'check_violation';
END
$function$;

CREATE FUNCTION operational.guard_market_session_write()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_version_id text;
    v_state text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        v_version_id := NEW.schedule_version_id;
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = v_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'market session rows may change only in DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        v_version_id := OLD.schedule_version_id;
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = v_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'market session rows may change only in DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.schedule_version_id = NEW.schedule_version_id THEN
        v_version_id := OLD.schedule_version_id;
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = v_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'market session rows may change only in DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF OLD.schedule_version_id < NEW.schedule_version_id THEN
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = OLD.schedule_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'old market schedule must be DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = NEW.schedule_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'new market schedule must be DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = NEW.schedule_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'new market schedule must be DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT lifecycle_state
          INTO v_state
          FROM operational.market_schedule_version
         WHERE schedule_version_id = OLD.schedule_version_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'old market schedule must be DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$function$;

CREATE FUNCTION operational.guard_market_calendar_write()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_state text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'published market calendar history is immutable'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'published market calendar history is immutable'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT lifecycle_state
      INTO v_state
      FROM operational.market_schedule_version
     WHERE schedule_version_id = NEW.schedule_version_id
     FOR UPDATE;
    IF v_state IS DISTINCT FROM 'APPROVED' THEN
        RAISE EXCEPTION 'calendar dates may reference APPROVED schedules only'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$function$;

CREATE TRIGGER market_schedule_version_lifecycle_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.market_schedule_version
FOR EACH ROW EXECUTE FUNCTION operational.guard_market_schedule_version();

CREATE TRIGGER market_session_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.market_session
FOR EACH ROW EXECUTE FUNCTION operational.guard_market_session_write();

CREATE TRIGGER market_calendar_approved_schedule_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.market_calendar
FOR EACH ROW EXECUTE FUNCTION operational.guard_market_calendar_write();

CREATE FUNCTION operational.publish_market_schedule(
    p_schedule_version_id text,
    p_timezone_name text,
    p_source_description text,
    p_sessions jsonb,
    p_calendar_dates jsonb
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_date record;
BEGIN
    IF jsonb_typeof(p_sessions) IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_calendar_dates) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'sessions and calendar_dates must be JSON arrays'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    INSERT INTO operational.market_schedule_version (
        schedule_version_id, timezone_name, source_description
    )
    VALUES (p_schedule_version_id, p_timezone_name, p_source_description);

    INSERT INTO operational.market_session (
        schedule_version_id, local_date, session_phase, interval_no,
        opens_at, closes_at
    )
    SELECT p_schedule_version_id, s.local_date, s.session_phase,
           s.interval_no, s.opens_at, s.closes_at
      FROM jsonb_to_recordset(p_sessions) AS s(
          local_date date,
          session_phase text,
          interval_no integer,
          opens_at timestamptz,
          closes_at timestamptz
      );

    PERFORM 1
      FROM operational.market_schedule_version
     WHERE schedule_version_id = p_schedule_version_id
     FOR UPDATE;

    UPDATE operational.market_schedule_version
       SET lifecycle_state = 'APPROVED',
           approved_at = clock_timestamp()
     WHERE schedule_version_id = p_schedule_version_id
       AND lifecycle_state = 'DRAFT';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'schedule version is not in DRAFT'
            USING ERRCODE = 'check_violation';
    END IF;

    FOR v_date IN
        SELECT DISTINCT (d.value ->> 'local_date')::date AS local_date
          FROM jsonb_array_elements(p_calendar_dates) AS d(value)
         ORDER BY 1
    LOOP
        PERFORM pg_advisory_xact_lock(
            hashtextextended(v_date.local_date::text, 0)
        );
    END LOOP;

    INSERT INTO operational.market_calendar (
        local_date, is_trading_day, calendar_source, schedule_version_id
    )
    SELECT d.local_date, d.is_trading_day, d.calendar_source,
           p_schedule_version_id
      FROM jsonb_to_recordset(p_calendar_dates) AS d(
          local_date date,
          is_trading_day boolean,
          calendar_source text
      );
END
$function$;

CREATE FUNCTION operational.retire_market_schedule(p_schedule_version_id text)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
BEGIN
    PERFORM 1
      FROM operational.market_schedule_version
     WHERE schedule_version_id = p_schedule_version_id
     FOR UPDATE;
    UPDATE operational.market_schedule_version
       SET lifecycle_state = 'RETIRED',
           retired_at = clock_timestamp()
     WHERE schedule_version_id = p_schedule_version_id
       AND lifecycle_state = 'APPROVED';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'schedule version is not APPROVED'
            USING ERRCODE = 'check_violation';
    END IF;
END
$function$;

CREATE FUNCTION reference.guard_dataset_version()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, reference
AS $function$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'DRAFT'
           OR NEW.approved_at IS NOT NULL
           OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'reference versions must be created as DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1
              FROM pg_catalog.pg_timezone_names
             WHERE name = NEW.timezone_name
        ) THEN
            RAISE EXCEPTION 'timezone_name must identify a PostgreSQL IANA timezone'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
            RAISE EXCEPTION 'only DRAFT reference versions may be deleted'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;

    IF NEW.reference_version_id IS DISTINCT FROM OLD.reference_version_id
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reference version identity and creation time are immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF OLD.status = 'DRAFT' AND NEW.status = 'DRAFT' THEN
        IF NEW.approved_at IS NOT NULL OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'DRAFT reference versions cannot have lifecycle timestamps'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1
              FROM pg_catalog.pg_timezone_names
             WHERE name = NEW.timezone_name
        ) THEN
            RAISE EXCEPTION 'timezone_name must identify a PostgreSQL IANA timezone'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'DRAFT' AND NEW.status = 'APPROVED' THEN
        IF NEW.version_name IS DISTINCT FROM OLD.version_name
           OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
           OR NEW.generator_version IS DISTINCT FROM OLD.generator_version
           OR NEW.parameters IS DISTINCT FROM OLD.parameters
           OR NEW.timezone_name IS DISTINCT FROM OLD.timezone_name
           OR NEW.calendar_version IS DISTINCT FROM OLD.calendar_version
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.approved_at IS NULL
           OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'invalid DRAFT to APPROVED reference transition'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'APPROVED' AND NEW.status = 'RETIRED' THEN
        IF NEW.version_name IS DISTINCT FROM OLD.version_name
           OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
           OR NEW.generator_version IS DISTINCT FROM OLD.generator_version
           OR NEW.parameters IS DISTINCT FROM OLD.parameters
           OR NEW.timezone_name IS DISTINCT FROM OLD.timezone_name
           OR NEW.calendar_version IS DISTINCT FROM OLD.calendar_version
           OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
           OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
           OR NEW.retired_at IS NULL THEN
            RAISE EXCEPTION 'invalid APPROVED to RETIRED reference transition'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'invalid or immutable reference version transition: % to %',
        OLD.status, NEW.status
        USING ERRCODE = 'check_violation';
END
$function$;

CREATE FUNCTION reference.guard_draft_child_write()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, reference
AS $function$
DECLARE
    v_old uuid;
    v_new uuid;
    v_id uuid;
    v_state text;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        v_old := OLD.reference_version_id;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        v_new := NEW.reference_version_id;
    END IF;

    FOR v_id IN
        SELECT DISTINCT x.version_id
          FROM unnest(ARRAY[v_old, v_new]) AS x(version_id)
         WHERE x.version_id IS NOT NULL
         ORDER BY x.version_id
    LOOP
        SELECT status
          INTO v_state
          FROM reference.dataset_version
         WHERE reference_version_id = v_id
         FOR UPDATE;
        IF v_state IS DISTINCT FROM 'DRAFT' THEN
            RAISE EXCEPTION 'reference child rows may change only in DRAFT'
                USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END
$function$;

CREATE TRIGGER dataset_version_lifecycle_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.dataset_version
FOR EACH ROW EXECUTE FUNCTION reference.guard_dataset_version();

CREATE TRIGGER dataset_slot_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.dataset_slot
FOR EACH ROW EXECUTE FUNCTION reference.guard_draft_child_write();

CREATE TRIGGER reference_telemetry_sample_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.telemetry_sample
FOR EACH ROW EXECUTE FUNCTION reference.guard_draft_child_write();

CREATE TRIGGER bucket_15m_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.bucket_15m
FOR EACH ROW EXECUTE FUNCTION reference.guard_draft_child_write();

CREATE TRIGGER bucket_sample_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.bucket_sample
FOR EACH ROW EXECUTE FUNCTION reference.guard_draft_child_write();

CREATE TRIGGER selected_bucket_draft_only_trg
BEFORE INSERT OR UPDATE OR DELETE ON reference.selected_bucket
FOR EACH ROW EXECUTE FUNCTION reference.guard_draft_child_write();

CREATE FUNCTION reference.approve_dataset_version(p_reference_version_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, reference
AS $function$
DECLARE
    v_status text;
    v_slot record;
    v_selected_count bigint;
    v_invalid_count bigint;
BEGIN
    SELECT status
      INTO v_status
      FROM reference.dataset_version
     WHERE reference_version_id = p_reference_version_id
     FOR UPDATE;
    IF v_status IS DISTINCT FROM 'DRAFT' THEN
        RAISE EXCEPTION 'reference version must be DRAFT for approval'
            USING ERRCODE = 'check_violation';
    END IF;

    FOR v_slot IN
        SELECT session_phase, slot_start_local
          FROM reference.dataset_slot
         WHERE reference_version_id = p_reference_version_id
         ORDER BY session_phase, slot_start_local
    LOOP
        SELECT count(*)
          INTO v_selected_count
          FROM reference.selected_bucket
         WHERE reference_version_id = p_reference_version_id
           AND session_phase = v_slot.session_phase
           AND slot_start_local = v_slot.slot_start_local;
        IF v_selected_count <> 7 THEN
            RAISE EXCEPTION 'slot %/% requires exactly seven selected buckets',
                v_slot.session_phase, v_slot.slot_start_local
                USING ERRCODE = 'check_violation';
        END IF;

        IF (
            SELECT count(DISTINCT ordinal)
              FROM reference.selected_bucket
             WHERE reference_version_id = p_reference_version_id
               AND session_phase = v_slot.session_phase
               AND slot_start_local = v_slot.slot_start_local
               AND ordinal BETWEEN 1 AND 7
        ) <> 7 THEN
            RAISE EXCEPTION 'slot %/% must contain ordinals 1 through 7',
                v_slot.session_phase, v_slot.slot_start_local
                USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;

    SELECT count(*)
      INTO v_invalid_count
      FROM reference.selected_bucket AS selected
      JOIN reference.bucket_15m AS bucket
        ON bucket.reference_version_id = selected.reference_version_id
       AND bucket.bucket_start = selected.bucket_start
       AND bucket.session_phase = selected.session_phase
       AND bucket.slot_start_local = selected.slot_start_local
     WHERE selected.reference_version_id = p_reference_version_id
       AND (
           bucket.data_origin <> 'historical_synthetic'
           OR NOT bucket.is_complete
           OR bucket.is_contaminated
           OR NOT bucket.is_trading_day
           OR bucket.confirmed_anomalous
           OR bucket.structural_invalid_count <> 0
           OR bucket.duplicate_second_count <> 0
           OR bucket.injected_sample_count <> 0
           OR bucket.sample_count <> 900
           OR bucket.expected_sample_count <> 900
           OR bucket.unique_second_count <> 900
           OR bucket.coverage_pct <> 100
           OR (
               SELECT count(*)
                 FROM reference.bucket_sample AS membership
                WHERE membership.reference_version_id = bucket.reference_version_id
                  AND membership.bucket_start = bucket.bucket_start
           ) <> 900
           OR (
               SELECT count(DISTINCT date_trunc('second', membership.sampled_at))
                 FROM reference.bucket_sample AS membership
                WHERE membership.reference_version_id = bucket.reference_version_id
                  AND membership.bucket_start = bucket.bucket_start
           ) <> 900
           OR EXISTS (
               SELECT 1
                 FROM reference.bucket_sample AS membership
                WHERE membership.reference_version_id = bucket.reference_version_id
                  AND membership.bucket_start = bucket.bucket_start
                  AND (membership.sampled_at < bucket.bucket_start
                       OR membership.sampled_at >= bucket.bucket_end)
           )
       );
    IF v_invalid_count <> 0 THEN
        RAISE EXCEPTION '% selected buckets fail eligibility or provenance checks',
            v_invalid_count
            USING ERRCODE = 'check_violation';
    END IF;

    UPDATE reference.dataset_version
       SET status = 'APPROVED',
           approved_at = clock_timestamp()
     WHERE reference_version_id = p_reference_version_id
       AND status = 'DRAFT';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reference version changed during approval'
            USING ERRCODE = 'serialization_failure';
    END IF;
END
$function$;

CREATE FUNCTION reference.retire_dataset_version(p_reference_version_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, reference
AS $function$
BEGIN
    PERFORM 1
      FROM reference.dataset_version
     WHERE reference_version_id = p_reference_version_id
     FOR UPDATE;
    UPDATE reference.dataset_version
       SET status = 'RETIRED',
           retired_at = clock_timestamp()
     WHERE reference_version_id = p_reference_version_id
       AND status = 'APPROVED';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'reference version is not APPROVED'
            USING ERRCODE = 'check_violation';
    END IF;
END
$function$;

CREATE FUNCTION operational.guard_readiness_approved_reference()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational, reference
AS $function$
DECLARE
    v_status text;
BEGIN
    SELECT status
      INTO v_status
      FROM reference.dataset_version
     WHERE reference_version_id = NEW.reference_version_id
     FOR SHARE;
    IF v_status IS DISTINCT FROM 'APPROVED' THEN
        RAISE EXCEPTION 'readiness may reference APPROVED versions only'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$function$;

CREATE TRIGGER detector_readiness_approved_reference_trg
BEFORE INSERT OR UPDATE ON operational.detector_readiness
FOR EACH ROW EXECUTE FUNCTION operational.guard_readiness_approved_reference();

CREATE FUNCTION operational.insert_telemetry_sample(
    p_stream_id text,
    p_sampled_at timestamptz,
    p_source_label text,
    p_cpu_pct double precision,
    p_ram_pct double precision,
    p_tps bigint,
    p_workload_context jsonb
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_inserted integer;
    v_existing operational.telemetry_sample%ROWTYPE;
BEGIN
    INSERT INTO operational.telemetry_sample (
        stream_id, sampled_at, source_label, cpu_pct, ram_pct, tps,
        workload_context
    )
    VALUES (
        p_stream_id, p_sampled_at, p_source_label, p_cpu_pct, p_ram_pct,
        p_tps, p_workload_context
    )
    ON CONFLICT (stream_id, sampled_at) DO NOTHING;

    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    IF v_inserted = 1 THEN
        RETURN;
    END IF;

    SELECT *
      INTO v_existing
      FROM operational.telemetry_sample
     WHERE stream_id = p_stream_id
       AND sampled_at = p_sampled_at
     FOR KEY SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'conflicting telemetry insert is not visible; retry transaction'
            USING ERRCODE = 'serialization_failure';
    END IF;

    IF v_existing.source_label IS DISTINCT FROM p_source_label
       OR v_existing.cpu_pct IS DISTINCT FROM p_cpu_pct
       OR v_existing.ram_pct IS DISTINCT FROM p_ram_pct
       OR v_existing.tps IS DISTINCT FROM p_tps
       OR v_existing.workload_context IS DISTINCT FROM p_workload_context THEN
        RAISE EXCEPTION 'conflicting telemetry payload for stream % at %',
            p_stream_id, p_sampled_at
            USING ERRCODE = 'unique_violation';
    END IF;
END
$function$;

CREATE FUNCTION operational.guard_late_telemetry_sample()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'operational telemetry samples are append-only'
            USING ERRCODE = 'check_violation';
    END IF;

    PERFORM 1
      FROM operational.telemetry_stream
     WHERE stream_id = NEW.stream_id
     FOR KEY SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'telemetry stream % does not exist', NEW.stream_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    FOR v_checkpoint IN
        SELECT checkpoint.*
          FROM operational.evaluator_checkpoint AS checkpoint
         WHERE checkpoint.stream_id = NEW.stream_id
         ORDER BY checkpoint.scorer_version
         FOR UPDATE
    LOOP
        IF EXISTS (
            SELECT 1
              FROM operational.telemetry_sample AS existing
             WHERE existing.stream_id = NEW.stream_id
               AND existing.sampled_at = NEW.sampled_at
        ) THEN
            RETURN NEW;
        END IF;

        IF (
            v_checkpoint.last_processed_endpoint_at IS NOT NULL
            AND NEW.sampled_at <= v_checkpoint.last_processed_endpoint_at
        ) OR (
            v_checkpoint.last_processed_endpoint_at IS NULL
            AND NEW.sampled_at < v_checkpoint.bootstrap_endpoint_at
        ) THEN
            RAISE EXCEPTION
                'late telemetry at % precedes the frozen processing cursor for stream %',
                NEW.sampled_at, NEW.stream_id
                USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;

    RETURN NEW;
END
$function$;

CREATE TRIGGER telemetry_sample_late_arrival_guard_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.telemetry_sample
FOR EACH ROW EXECUTE FUNCTION operational.guard_late_telemetry_sample();

CREATE FUNCTION operational.guard_evaluation_attempt()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
    v_max_attempt_number integer;
    v_max_attempt_limit integer;
    v_next_endpoint timestamptz;
    v_reference_status text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'STARTED' THEN
            RAISE EXCEPTION 'attempt history rows must begin in STARTED'
                USING ERRCODE = 'check_violation';
        END IF;
        IF (NEW.session_phase IS NULL) <> (NEW.slot_start_local IS NULL) THEN
            RAISE EXCEPTION 'session phase and slot must both be null or both be set'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT *
          INTO v_checkpoint
          FROM operational.evaluator_checkpoint
         WHERE stream_id = NEW.stream_id
           AND scorer_version = NEW.scorer_version
         FOR UPDATE;
        IF NOT FOUND
           OR NEW.evaluation_at < v_checkpoint.bootstrap_endpoint_at
           OR (
               v_checkpoint.last_processed_endpoint_at IS NOT NULL
               AND NEW.evaluation_at <= v_checkpoint.last_processed_endpoint_at
           ) THEN
            RAISE EXCEPTION 'attempt requires an existing checkpoint and an unprocessed endpoint'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.reference_version_id IS NOT NULL THEN
            SELECT status
              INTO v_reference_status
              FROM reference.dataset_version
             WHERE reference_version_id = NEW.reference_version_id
             FOR SHARE;
            IF v_reference_status IS DISTINCT FROM 'APPROVED' THEN
                RAISE EXCEPTION 'attempts may reference APPROVED versions only'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.session_phase IS NOT NULL AND NOT EXISTS (
                SELECT 1
                  FROM reference.dataset_slot
                 WHERE reference_version_id = NEW.reference_version_id
                   AND session_phase = NEW.session_phase
                   AND slot_start_local = NEW.slot_start_local
            ) THEN
                RAISE EXCEPTION 'attempt reference version has no matching session slot'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
        END IF;
        IF NOT EXISTS (
            SELECT 1
              FROM operational.telemetry_sample
             WHERE stream_id = NEW.stream_id
               AND sampled_at = NEW.evaluation_at
        ) THEN
            RAISE EXCEPTION 'attempt endpoint must be a recorded stream sample'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT min(sample.sampled_at)
          INTO v_next_endpoint
          FROM operational.telemetry_sample AS sample
         WHERE sample.stream_id = NEW.stream_id
           AND extract(second FROM sample.sampled_at)::integer % 15 = 0
           AND (
               (v_checkpoint.last_processed_endpoint_at IS NULL
                   AND sample.sampled_at >= v_checkpoint.bootstrap_endpoint_at)
               OR sample.sampled_at > v_checkpoint.last_processed_endpoint_at
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM operational.evaluation_attempt AS terminal
                WHERE terminal.stream_id = NEW.stream_id
                  AND terminal.scorer_version = NEW.scorer_version
                  AND terminal.evaluation_at = sample.sampled_at
                  AND terminal.status IN ('SCORED', 'SKIPPED')
           );
        IF v_next_endpoint IS DISTINCT FROM NEW.evaluation_at THEN
            RAISE EXCEPTION 'attempt must target the earliest unresolved due endpoint'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT max(attempt_number), max(attempt_limit)
          INTO v_max_attempt_number, v_max_attempt_limit
          FROM operational.evaluation_attempt
         WHERE stream_id = NEW.stream_id
           AND scorer_version = NEW.scorer_version
           AND evaluation_at = NEW.evaluation_at;
        IF v_max_attempt_number IS NULL THEN
            IF NEW.attempt_number <> 1 THEN
                RAISE EXCEPTION 'first endpoint attempt must be numbered 1'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.attempt_number <> v_max_attempt_number + 1
           OR NEW.attempt_limit <> v_max_attempt_limit THEN
            RAISE EXCEPTION 'retry numbering and limit snapshot must be contiguous and stable'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (
            SELECT 1
              FROM operational.evaluation_attempt
             WHERE stream_id = NEW.stream_id
               AND scorer_version = NEW.scorer_version
               AND evaluation_at = NEW.evaluation_at
               AND status IN ('SCORED', 'SKIPPED')
        ) THEN
            RAISE EXCEPTION 'terminal endpoint cannot be attempted again'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'evaluation attempt history is immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF OLD.status <> 'STARTED'
       OR NEW.status NOT IN ('SCORED', 'SKIPPED', 'FAILED', 'INSUFFICIENT_DATA') THEN
        RAISE EXCEPTION 'only STARTED attempts may transition to a terminal outcome'
            USING ERRCODE = 'check_violation';
    END IF;

    IF ROW(
        NEW.attempt_id, NEW.stream_id, NEW.evaluation_at, NEW.scorer_version,
        NEW.attempt_number, NEW.reference_version_id, NEW.session_phase,
        NEW.slot_start_local, NEW.injection_id, NEW.attempt_limit, NEW.worker_id,
        NEW.claim_token, NEW.lease_expires_at, NEW.started_at
    ) IS DISTINCT FROM ROW(
        OLD.attempt_id, OLD.stream_id, OLD.evaluation_at, OLD.scorer_version,
        OLD.attempt_number, OLD.reference_version_id, OLD.session_phase,
        OLD.slot_start_local, OLD.injection_id, OLD.attempt_limit, OLD.worker_id,
        OLD.claim_token, OLD.lease_expires_at, OLD.started_at
    ) THEN
        RAISE EXCEPTION 'attempt identity and claim fields are immutable'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$function$;

CREATE FUNCTION operational.guard_attempt_decision_write()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational, reference
AS $function$
DECLARE
    v_attempt_id uuid;
    v_status text;
    v_reference_status text;
    v_reference_id uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_attempt_id := OLD.attempt_id;
        v_reference_id := OLD.reference_version_id;
    ELSE
        v_attempt_id := NEW.attempt_id;
        v_reference_id := NEW.reference_version_id;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'Phase 11.18 decisions and provenance are append-only'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Phase 11.18 decisions and provenance are append-only'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT status
      INTO v_status
      FROM operational.evaluation_attempt
     WHERE attempt_id = v_attempt_id
     FOR UPDATE;
    IF v_status IS DISTINCT FROM 'STARTED' THEN
        RAISE EXCEPTION 'decisions and provenance may be inserted only for STARTED attempts'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT status
      INTO v_reference_status
      FROM reference.dataset_version
     WHERE reference_version_id = v_reference_id
     FOR SHARE;
    IF v_reference_status IS DISTINCT FROM 'APPROVED' THEN
        RAISE EXCEPTION 'decisions and provenance require an APPROVED reference version'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$function$;

CREATE TRIGGER evaluation_attempt_state_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.evaluation_attempt
FOR EACH ROW EXECUTE FUNCTION operational.guard_evaluation_attempt();

CREATE TRIGGER phase11_18_decision_guard_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.phase11_18_decision
FOR EACH ROW EXECUTE FUNCTION operational.guard_attempt_decision_write();

CREATE TRIGGER decision_reference_bucket_guard_trg
BEFORE INSERT OR UPDATE OR DELETE ON operational.decision_reference_bucket
FOR EACH ROW EXECUTE FUNCTION operational.guard_attempt_decision_write();

CREATE FUNCTION operational.assert_attempt_complete(p_attempt_id uuid)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_status text;
    v_decision_count bigint;
    v_metric_count bigint;
    v_provenance_count bigint;
    v_bad_metric_count bigint;
BEGIN
    SELECT status
      INTO v_status
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT count(*), count(DISTINCT metric)
      INTO v_decision_count, v_metric_count
      FROM operational.phase11_18_decision
     WHERE attempt_id = p_attempt_id;
    SELECT count(*)
      INTO v_provenance_count
      FROM operational.decision_reference_bucket
     WHERE attempt_id = p_attempt_id;

    IF v_status = 'SCORED' THEN
        IF v_decision_count <> 3
           OR v_metric_count <> 3
           OR v_provenance_count <> 21 THEN
            RAISE EXCEPTION 'SCORED attempt % requires 3 decisions and 21 provenance rows',
                p_attempt_id
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT count(*)
          INTO v_bad_metric_count
          FROM (
              SELECT d.metric, count(p.ordinal) AS provenance_count,
                     count(DISTINCT p.ordinal) AS distinct_ordinals,
                     min(p.ordinal) AS min_ordinal,
                     max(p.ordinal) AS max_ordinal
                FROM operational.phase11_18_decision AS d
                LEFT JOIN operational.decision_reference_bucket AS p
                  ON p.attempt_id = d.attempt_id
                 AND p.metric = d.metric
               WHERE d.attempt_id = p_attempt_id
               GROUP BY d.metric
          ) AS per_metric
         WHERE per_metric.metric NOT IN ('cpu', 'ram', 'tps')
            OR per_metric.provenance_count <> 7
            OR per_metric.distinct_ordinals <> 7
            OR per_metric.min_ordinal <> 1
            OR per_metric.max_ordinal <> 7;
        IF v_bad_metric_count <> 0 THEN
            RAISE EXCEPTION 'SCORED attempt % requires seven references per metric',
                p_attempt_id
                USING ERRCODE = 'check_violation';
        END IF;

        IF (
            SELECT count(DISTINCT metric)
              FROM operational.phase11_18_decision
             WHERE attempt_id = p_attempt_id
               AND metric IN ('cpu', 'ram', 'tps')
        ) <> 3 THEN
            RAISE EXCEPTION 'SCORED attempt % must contain CPU, RAM, and TPS decisions',
                p_attempt_id
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF v_decision_count <> 0 OR v_provenance_count <> 0 THEN
        RAISE EXCEPTION 'non-SCORED attempt % cannot have decisions or provenance',
            p_attempt_id
            USING ERRCODE = 'check_violation';
    END IF;
END
$function$;

CREATE FUNCTION operational.assert_attempt_complete_trigger()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_attempt_id uuid;
BEGIN
    IF TG_TABLE_NAME = 'evaluation_attempt' THEN
        IF TG_OP = 'DELETE' THEN
            v_attempt_id := OLD.attempt_id;
        ELSE
            v_attempt_id := NEW.attempt_id;
        END IF;
    ELSIF TG_OP = 'DELETE' THEN
        v_attempt_id := OLD.attempt_id;
    ELSE
        v_attempt_id := NEW.attempt_id;
    END IF;
    PERFORM operational.assert_attempt_complete(v_attempt_id);
    RETURN NULL;
END
$function$;

CREATE CONSTRAINT TRIGGER evaluation_attempt_complete_ctrg
AFTER INSERT OR UPDATE ON operational.evaluation_attempt
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION operational.assert_attempt_complete_trigger();

CREATE CONSTRAINT TRIGGER phase11_18_decision_complete_ctrg
AFTER INSERT OR UPDATE OR DELETE ON operational.phase11_18_decision
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION operational.assert_attempt_complete_trigger();

CREATE CONSTRAINT TRIGGER decision_reference_complete_ctrg
AFTER INSERT OR UPDATE OR DELETE ON operational.decision_reference_bucket
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION operational.assert_attempt_complete_trigger();

CREATE FUNCTION operational.claim_next_attempt(
    p_stream_id text,
    p_scorer_version text,
    p_attempt_limit integer,
    p_worker_id text,
    p_lease interval,
    p_reference_version_id uuid,
    p_session_phase text,
    p_slot_start_local time without time zone,
    p_injection_id uuid
)
RETURNS TABLE (claimed_attempt_id uuid, claim_token uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational, reference
AS $function$
DECLARE
    v_bootstrap timestamptz;
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
    v_endpoint timestamptz;
    v_started operational.evaluation_attempt%ROWTYPE;
    v_attempt_number integer;
    v_attempt_limit integer;
    v_reference_status text;
    v_token uuid;
    v_now timestamptz;
BEGIN
    IF p_attempt_limit <= 0
       OR p_worker_id IS NULL
       OR btrim(p_worker_id) = ''
       OR p_lease IS NULL
       OR p_lease <= interval '0' THEN
        RAISE EXCEPTION 'attempt limit, worker, and positive lease are required'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF (p_session_phase IS NULL) <> (p_slot_start_local IS NULL) THEN
        RAISE EXCEPTION 'session phase and slot must both be null or both be set'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT *
      INTO v_checkpoint
      FROM operational.evaluator_checkpoint
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
     FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM 1
          FROM operational.telemetry_stream
         WHERE stream_id = p_stream_id
         FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'telemetry stream % does not exist', p_stream_id
                USING ERRCODE = 'foreign_key_violation';
        END IF;

        SELECT *
          INTO v_checkpoint
          FROM operational.evaluator_checkpoint
         WHERE stream_id = p_stream_id
           AND scorer_version = p_scorer_version
         FOR UPDATE;
        IF NOT FOUND THEN
            SELECT min(sampled_at)
              INTO v_bootstrap
              FROM operational.telemetry_sample
             WHERE stream_id = p_stream_id
               AND extract(second FROM sampled_at)::integer % 15 = 0;
            IF v_bootstrap IS NULL THEN
                RETURN;
            END IF;

            INSERT INTO operational.evaluator_checkpoint (
                stream_id, scorer_version, bootstrap_endpoint_at
            )
            VALUES (p_stream_id, p_scorer_version, v_bootstrap);

            SELECT *
              INTO v_checkpoint
              FROM operational.evaluator_checkpoint
             WHERE stream_id = p_stream_id
               AND scorer_version = p_scorer_version
             FOR UPDATE;
        END IF;
    END IF;

    SELECT min(sampled_at)
      INTO v_endpoint
      FROM operational.telemetry_sample AS sample
     WHERE sample.stream_id = p_stream_id
       AND extract(second FROM sample.sampled_at)::integer % 15 = 0
       AND (
           (v_checkpoint.last_processed_endpoint_at IS NULL
               AND sample.sampled_at >= v_checkpoint.bootstrap_endpoint_at)
           OR sample.sampled_at > v_checkpoint.last_processed_endpoint_at
       )
       AND NOT EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt AS terminal
            WHERE terminal.stream_id = p_stream_id
              AND terminal.scorer_version = p_scorer_version
              AND terminal.evaluation_at = sample.sampled_at
              AND terminal.status IN ('SCORED', 'SKIPPED')
       );
    IF v_endpoint IS NULL THEN
        RETURN;
    END IF;

    SELECT *
      INTO v_started
      FROM operational.evaluation_attempt
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
       AND evaluation_at = v_endpoint
       AND status = 'STARTED'
     FOR UPDATE;
    v_now := clock_timestamp();
    IF FOUND THEN
        IF v_started.lease_expires_at > v_now THEN
            RETURN;
        END IF;
        UPDATE operational.evaluation_attempt
           SET status = 'FAILED',
               completed_at = v_now,
               outcome_reason = 'claim lease expired'
         WHERE attempt_id = v_started.attempt_id;
    END IF;

    SELECT max(attempt_number), max(attempt_limit)
      INTO v_attempt_number, v_attempt_limit
      FROM operational.evaluation_attempt
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
       AND evaluation_at = v_endpoint;
    IF v_attempt_number IS NULL THEN
        v_attempt_number := 0;
        v_attempt_limit := p_attempt_limit;
    ELSIF v_attempt_limit <> p_attempt_limit THEN
        RAISE EXCEPTION 'retry limit for endpoint % is already snapshotted as %',
            v_endpoint, v_attempt_limit
            USING ERRCODE = 'check_violation';
    END IF;
    IF v_attempt_number >= v_attempt_limit THEN
        RAISE EXCEPTION 'automatic retry limit exhausted for endpoint %',
            v_endpoint
            USING ERRCODE = 'check_violation';
    END IF;

    IF p_reference_version_id IS NOT NULL THEN
        SELECT status
          INTO v_reference_status
          FROM reference.dataset_version
         WHERE reference_version_id = p_reference_version_id
         FOR SHARE;
        IF v_reference_status IS DISTINCT FROM 'APPROVED' THEN
            RAISE EXCEPTION 'attempts may use APPROVED reference versions only'
                USING ERRCODE = 'check_violation';
        END IF;
        IF p_session_phase IS NOT NULL AND NOT EXISTS (
            SELECT 1
              FROM reference.dataset_slot
             WHERE reference_version_id = p_reference_version_id
               AND session_phase = p_session_phase
               AND slot_start_local = p_slot_start_local
        ) THEN
            RAISE EXCEPTION 'reference version has no matching session slot'
                USING ERRCODE = 'foreign_key_violation';
        END IF;
    END IF;

    v_token := gen_random_uuid();
    RETURN QUERY
    INSERT INTO operational.evaluation_attempt (
        attempt_id, stream_id, evaluation_at, scorer_version, attempt_number,
        reference_version_id, session_phase, slot_start_local, injection_id,
        status, attempt_limit, worker_id, claim_token, lease_expires_at
    )
    VALUES (
        gen_random_uuid(), p_stream_id, v_endpoint, p_scorer_version,
        v_attempt_number + 1, p_reference_version_id, p_session_phase,
        p_slot_start_local, p_injection_id, 'STARTED', v_attempt_limit,
        p_worker_id, v_token, v_now + p_lease
    )
    RETURNING attempt_id, v_token;
END
$function$;

CREATE FUNCTION operational.phase11_18_source_phase(
    p_local_timestamp timestamp without time zone
)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
SET search_path = pg_catalog
AS $function$
    SELECT CASE
        WHEN extract(hour FROM p_local_timestamp)::integer * 60
             + extract(minute FROM p_local_timestamp)::integer
             BETWEEN 555 AND 599
            THEN 'opening'
        WHEN extract(hour FROM p_local_timestamp)::integer * 60
             + extract(minute FROM p_local_timestamp)::integer
             BETWEEN 600 AND 869
            THEN 'active_trading'
        WHEN extract(hour FROM p_local_timestamp)::integer * 60
             + extract(minute FROM p_local_timestamp)::integer
             BETWEEN 870 AND 929
            THEN 'closing'
        ELSE NULL
    END
$function$;

CREATE FUNCTION operational.phase11_18_source_slot(
    p_local_timestamp timestamp without time zone
)
RETURNS time without time zone
LANGUAGE sql
IMMUTABLE
STRICT
SET search_path = pg_catalog
AS $function$
    SELECT make_time(
        extract(hour FROM p_local_timestamp)::integer,
        (extract(minute FROM p_local_timestamp)::integer / 15) * 15,
        0
    )
$function$;

CREATE FUNCTION operational.phase11_18_load_window(p_attempt_id uuid)
RETURNS TABLE (
    sampled_at timestamptz,
    cpu_pct double precision,
    ram_pct double precision,
    tps bigint,
    workload_context jsonb
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_attempt operational.evaluation_attempt%ROWTYPE;
    v_local_endpoint timestamp without time zone;
    v_source_phase text;
    v_source_slot time without time zone;
    v_sample_count bigint;
    v_sample_times timestamptz[];
    v_cpu_values double precision[];
    v_ram_values double precision[];
    v_tps_values bigint[];
    v_workload_contexts jsonb[];
    v_window_start timestamptz;
    v_adjacent boolean;
    v_same_session_slot boolean;
    v_offset_seconds double precision;
BEGIN
    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'evaluation attempt % does not exist', p_attempt_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF v_attempt.status <> 'STARTED' THEN
        RAISE EXCEPTION 'rolling window may be loaded only for a STARTED attempt'
            USING ERRCODE = 'check_violation';
    END IF;

    v_local_endpoint := v_attempt.evaluation_at AT TIME ZONE 'Asia/Kolkata';
    v_source_phase := operational.phase11_18_source_phase(v_local_endpoint);
    v_source_slot := operational.phase11_18_source_slot(v_local_endpoint);
    IF v_source_phase IS NULL
       OR v_attempt.session_phase IS DISTINCT FROM v_source_phase
       OR v_attempt.slot_start_local IS DISTINCT FROM v_source_slot THEN
        RAISE EXCEPTION 'evaluation endpoint is outside or inconsistent with a Phase 11.18 session slot'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT array_agg(sample.sampled_at ORDER BY sample.sampled_at),
           array_agg(sample.cpu_pct ORDER BY sample.sampled_at),
           array_agg(sample.ram_pct ORDER BY sample.sampled_at),
           array_agg(sample.tps ORDER BY sample.sampled_at),
           array_agg(sample.workload_context ORDER BY sample.sampled_at)
      INTO v_sample_times, v_cpu_values, v_ram_values, v_tps_values,
           v_workload_contexts
      FROM (
        SELECT telemetry.sampled_at, telemetry.cpu_pct, telemetry.ram_pct,
               telemetry.tps, telemetry.workload_context
          FROM operational.telemetry_sample AS telemetry
         WHERE telemetry.stream_id = v_attempt.stream_id
           AND telemetry.sampled_at <= v_attempt.evaluation_at
         ORDER BY telemetry.sampled_at DESC
         LIMIT 60
      ) AS sample;

    WITH ordered AS (
        SELECT sample.sampled_at,
               lag(sample.sampled_at) OVER (ORDER BY sample.ordinality)
                   AS previous_sample_at
          FROM unnest(v_sample_times) WITH ORDINALITY
               AS sample(sampled_at, ordinality)
    )
    SELECT count(*),
           min(ordered.sampled_at),
           coalesce(bool_and(
               ordered.previous_sample_at IS NULL
               OR ordered.sampled_at - ordered.previous_sample_at = interval '1 second'
           ), false),
           coalesce(bool_and(
               operational.phase11_18_source_phase(
                   ordered.sampled_at AT TIME ZONE 'Asia/Kolkata'
               ) = v_source_phase
               AND operational.phase11_18_source_slot(
                   ordered.sampled_at AT TIME ZONE 'Asia/Kolkata'
               ) = v_source_slot
           ), false)
      INTO v_sample_count, v_window_start, v_adjacent, v_same_session_slot
      FROM ordered;

    IF v_sample_count <> 60 THEN
        RAISE EXCEPTION 'Phase 11.18 requires 60 telemetry samples; found %',
            v_sample_count
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT v_adjacent THEN
        RAISE EXCEPTION 'Phase 11.18 telemetry samples are not one-second adjacent'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT v_same_session_slot THEN
        RAISE EXCEPTION 'Phase 11.18 window crosses a session or 15-minute slot boundary'
            USING ERRCODE = 'check_violation';
    END IF;

    v_offset_seconds := floor(extract(epoch FROM (
        (v_window_start AT TIME ZONE 'Asia/Kolkata')::time
        - v_source_slot
    )));
    IF v_offset_seconds < 0 OR v_offset_seconds + 60 > 900 THEN
        RAISE EXCEPTION 'Phase 11.18 window exceeds the 15-minute slot boundary'
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN QUERY
    SELECT sample.sampled_at, sample.cpu_pct, sample.ram_pct, sample.tps,
           sample.workload_context
      FROM unnest(
          v_sample_times, v_cpu_values, v_ram_values, v_tps_values,
          v_workload_contexts
      ) AS sample(
          sampled_at, cpu_pct, ram_pct, tps, workload_context
      )
     ORDER BY sample.sampled_at;
END
$function$;

CREATE FUNCTION operational.finalize_scored_attempt(
    p_attempt_id uuid,
    p_claim_token uuid,
    p_decisions jsonb,
    p_provenance jsonb
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational, reference
AS $function$
DECLARE
    v_stream_id text;
    v_scorer_version text;
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
    v_attempt operational.evaluation_attempt%ROWTYPE;
    v_reference_status text;
    v_earliest timestamptz;
    v_window_start timestamptz;
    v_window_sample_count bigint;
    v_now timestamptz;
BEGIN
    SELECT stream_id, scorer_version
      INTO v_stream_id, v_scorer_version
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'evaluation attempt % does not exist', p_attempt_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    SELECT *
      INTO v_checkpoint
      FROM operational.evaluator_checkpoint
     WHERE stream_id = v_stream_id
       AND scorer_version = v_scorer_version
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'checkpoint is missing for attempt %', p_attempt_id
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id
     FOR UPDATE;
    v_now := clock_timestamp();
    IF v_attempt.status <> 'STARTED'
       OR v_attempt.claim_token <> p_claim_token
       OR v_attempt.lease_expires_at <= v_now THEN
        RAISE EXCEPTION 'attempt is not owned by a valid active claim'
            USING ERRCODE = 'check_violation';
    END IF;
    IF v_attempt.reference_version_id IS NULL
       OR v_attempt.session_phase IS NULL
       OR v_attempt.slot_start_local IS NULL THEN
        RAISE EXCEPTION 'SCORED attempt requires reference version, phase, and slot'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT status
      INTO v_reference_status
      FROM reference.dataset_version
     WHERE reference_version_id = v_attempt.reference_version_id
     FOR SHARE;
    IF v_reference_status IS DISTINCT FROM 'APPROVED' THEN
        RAISE EXCEPTION 'SCORED attempt requires an APPROVED reference version'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (
        SELECT 1
          FROM reference.dataset_slot
         WHERE reference_version_id = v_attempt.reference_version_id
           AND session_phase = v_attempt.session_phase
           AND slot_start_local = v_attempt.slot_start_local
    ) THEN
        RAISE EXCEPTION 'scoring attempt reference slot is not declared'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF jsonb_typeof(p_decisions) IS DISTINCT FROM 'array'
       OR jsonb_typeof(p_provenance) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'decisions and provenance must be JSON arrays'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF jsonb_array_length(p_decisions) <> 3
       OR jsonb_array_length(p_provenance) <> 21 THEN
        RAISE EXCEPTION 'scoring requires three decisions and 21 provenance rows'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*), min(window_sample.sampled_at)
      INTO v_window_sample_count, v_window_start
      FROM operational.phase11_18_load_window(p_attempt_id);
    IF v_window_sample_count <> 60 OR EXISTS (
        SELECT 1
          FROM jsonb_to_recordset(p_decisions) AS decision(
              window_start timestamptz,
              window_end timestamptz,
              sample_count integer
          )
         WHERE decision.window_start IS DISTINCT FROM v_window_start
            OR decision.window_end IS DISTINCT FROM v_attempt.evaluation_at
            OR decision.sample_count IS DISTINCT FROM 60
    ) THEN
        RAISE EXCEPTION 'decision window metadata does not match the selected source window'
            USING ERRCODE = 'check_violation';
    END IF;
    IF (
        SELECT count(DISTINCT decision.metric)
          FROM jsonb_to_recordset(p_decisions) AS decision(metric text)
         WHERE decision.metric IN ('cpu', 'ram', 'tps')
    ) <> 3 THEN
        RAISE EXCEPTION 'scoring requires one CPU, RAM, and TPS decision'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT 1
          FROM operational.phase11_18_decision
         WHERE attempt_id = p_attempt_id
    ) OR EXISTS (
        SELECT 1
          FROM operational.decision_reference_bucket
         WHERE attempt_id = p_attempt_id
    ) THEN
        RAISE EXCEPTION 'attempt already has decision or provenance rows'
            USING ERRCODE = 'unique_violation';
    END IF;

    SELECT min(sample.sampled_at)
      INTO v_earliest
      FROM operational.telemetry_sample AS sample
     WHERE sample.stream_id = v_stream_id
       AND extract(second FROM sample.sampled_at)::integer % 15 = 0
       AND (
           (v_checkpoint.last_processed_endpoint_at IS NULL
               AND sample.sampled_at >= v_checkpoint.bootstrap_endpoint_at)
           OR sample.sampled_at > v_checkpoint.last_processed_endpoint_at
       )
       AND NOT EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt AS terminal
            WHERE terminal.stream_id = v_stream_id
              AND terminal.scorer_version = v_scorer_version
              AND terminal.evaluation_at = sample.sampled_at
              AND terminal.status IN ('SCORED', 'SKIPPED')
       );
    IF v_earliest IS DISTINCT FROM v_attempt.evaluation_at THEN
        RAISE EXCEPTION 'attempt endpoint is not the earliest unresolved due endpoint'
            USING ERRCODE = 'check_violation';
    END IF;

    INSERT INTO operational.phase11_18_decision (
        attempt_id, metric, reference_version_id, session_phase,
        slot_start_local, window_start, window_end, sample_count, status,
        direction, target_mean, expected_mean, robust_scale, score, threshold,
        longest_abnormal_run_seconds, persistence_required_seconds,
        detection_latency_seconds, explanation
    )
    SELECT p_attempt_id, d.metric, v_attempt.reference_version_id,
           v_attempt.session_phase, v_attempt.slot_start_local,
           d.window_start, d.window_end, d.sample_count, d.status,
           d.direction, d.target_mean, d.expected_mean, d.robust_scale,
           d.score, d.threshold, d.longest_abnormal_run_seconds,
           d.persistence_required_seconds, d.detection_latency_seconds,
           d.explanation
      FROM jsonb_to_recordset(p_decisions) AS d(
          metric text,
          window_start timestamptz,
          window_end timestamptz,
          sample_count integer,
          status text,
          direction text,
          target_mean double precision,
          expected_mean double precision,
          robust_scale double precision,
          score double precision,
          threshold double precision,
          longest_abnormal_run_seconds integer,
          persistence_required_seconds integer,
          detection_latency_seconds double precision,
          explanation text
      );

    INSERT INTO operational.decision_reference_bucket (
        attempt_id, metric, reference_version_id, session_phase,
        slot_start_local, ordinal, bucket_start
    )
    SELECT p_attempt_id, provenance.metric, v_attempt.reference_version_id,
           v_attempt.session_phase, v_attempt.slot_start_local,
           provenance.ordinal, provenance.bucket_start
      FROM jsonb_to_recordset(p_provenance) AS provenance(
          metric text,
          ordinal smallint,
          bucket_start timestamptz
      );

    UPDATE operational.evaluation_attempt
       SET status = 'SCORED',
           completed_at = v_now
     WHERE attempt_id = p_attempt_id;

    UPDATE operational.evaluator_checkpoint
       SET last_processed_endpoint_at = v_attempt.evaluation_at,
           updated_at = v_now
     WHERE stream_id = v_stream_id
       AND scorer_version = v_scorer_version
       AND (
           last_processed_endpoint_at IS NULL
           OR last_processed_endpoint_at < v_attempt.evaluation_at
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'checkpoint did not advance monotonically'
            USING ERRCODE = 'check_violation';
    END IF;
END
$function$;

CREATE FUNCTION operational.finalize_attempt_without_score(
    p_attempt_id uuid,
    p_claim_token uuid,
    p_status text,
    p_reason text
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_attempt operational.evaluation_attempt%ROWTYPE;
BEGIN
    IF p_status NOT IN ('FAILED', 'INSUFFICIENT_DATA')
       OR p_reason IS NULL
       OR btrim(p_reason) = '' THEN
        RAISE EXCEPTION 'non-scored finalization requires FAILED or INSUFFICIENT_DATA and a reason'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;

    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'evaluation attempt % does not exist', p_attempt_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    PERFORM 1
      FROM operational.evaluator_checkpoint
     WHERE stream_id = v_attempt.stream_id
       AND scorer_version = v_attempt.scorer_version
     FOR UPDATE;
    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id
     FOR UPDATE;
    IF v_attempt.status <> 'STARTED'
       OR v_attempt.claim_token <> p_claim_token
       OR v_attempt.lease_expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'attempt is not owned by a valid active claim'
            USING ERRCODE = 'check_violation';
    END IF;

    UPDATE operational.evaluation_attempt
       SET status = p_status,
           completed_at = clock_timestamp(),
           outcome_reason = p_reason
     WHERE attempt_id = p_attempt_id;
END
$function$;

CREATE FUNCTION operational.record_policy_terminal_skip(
    p_attempt_id uuid,
    p_claim_token uuid,
    p_reason text
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_attempt operational.evaluation_attempt%ROWTYPE;
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
    v_earliest timestamptz;
    v_now timestamptz;
BEGIN
    IF p_reason IS NULL OR btrim(p_reason) = '' THEN
        RAISE EXCEPTION 'terminal skip requires a reason'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'evaluation attempt % does not exist', p_attempt_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    SELECT *
      INTO v_checkpoint
      FROM operational.evaluator_checkpoint
     WHERE stream_id = v_attempt.stream_id
       AND scorer_version = v_attempt.scorer_version
     FOR UPDATE;
    SELECT *
      INTO v_attempt
      FROM operational.evaluation_attempt
     WHERE attempt_id = p_attempt_id
     FOR UPDATE;
    v_now := clock_timestamp();
    IF v_attempt.status <> 'STARTED'
       OR v_attempt.claim_token <> p_claim_token
       OR v_attempt.lease_expires_at <= v_now THEN
        RAISE EXCEPTION 'attempt is not owned by a valid active claim'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT min(sample.sampled_at)
      INTO v_earliest
      FROM operational.telemetry_sample AS sample
     WHERE sample.stream_id = v_attempt.stream_id
       AND extract(second FROM sample.sampled_at)::integer % 15 = 0
       AND (
           (v_checkpoint.last_processed_endpoint_at IS NULL
               AND sample.sampled_at >= v_checkpoint.bootstrap_endpoint_at)
           OR sample.sampled_at > v_checkpoint.last_processed_endpoint_at
       )
       AND NOT EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt AS terminal
            WHERE terminal.stream_id = v_attempt.stream_id
              AND terminal.scorer_version = v_attempt.scorer_version
              AND terminal.evaluation_at = sample.sampled_at
              AND terminal.status IN ('SCORED', 'SKIPPED')
       );
    IF v_earliest IS DISTINCT FROM v_attempt.evaluation_at THEN
        RAISE EXCEPTION 'attempt endpoint is not the earliest unresolved due endpoint'
            USING ERRCODE = 'check_violation';
    END IF;

    UPDATE operational.evaluation_attempt
       SET status = 'SKIPPED',
           completed_at = v_now,
           outcome_reason = p_reason,
           skip_resolution_kind = 'POLICY_TERMINAL_SKIP'
     WHERE attempt_id = p_attempt_id;
    UPDATE operational.evaluator_checkpoint
       SET last_processed_endpoint_at = v_attempt.evaluation_at,
           updated_at = v_now
     WHERE stream_id = v_attempt.stream_id
       AND scorer_version = v_attempt.scorer_version
       AND (
           last_processed_endpoint_at IS NULL
           OR last_processed_endpoint_at < v_attempt.evaluation_at
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'checkpoint did not advance monotonically'
            USING ERRCODE = 'check_violation';
    END IF;
END
$function$;

CREATE FUNCTION operational.resolve_exhausted_endpoint_as_skipped(
    p_stream_id text,
    p_scorer_version text,
    p_evaluation_at timestamptz,
    p_operator text,
    p_resolution_reason text,
    p_lease interval
)
RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, operational
AS $function$
DECLARE
    v_checkpoint operational.evaluator_checkpoint%ROWTYPE;
    v_attempt_limit integer;
    v_last_attempt_number integer;
    v_earliest timestamptz;
    v_attempt_id uuid;
    v_now timestamptz;
    v_token uuid;
BEGIN
    IF p_operator IS NULL OR btrim(p_operator) = ''
       OR p_resolution_reason IS NULL OR btrim(p_resolution_reason) = ''
       OR p_lease IS NULL OR p_lease <= interval '0' THEN
        RAISE EXCEPTION 'operator, nonempty reason, and positive lease are required'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT *
      INTO v_checkpoint
      FROM operational.evaluator_checkpoint
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'checkpoint does not exist'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF EXISTS (
        SELECT 1
          FROM operational.evaluation_attempt
         WHERE stream_id = p_stream_id
           AND scorer_version = p_scorer_version
           AND evaluation_at = p_evaluation_at
           AND status = 'STARTED'
    ) THEN
        RAISE EXCEPTION 'endpoint has an active attempt'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT max(attempt_limit), max(attempt_number)
      INTO v_attempt_limit, v_last_attempt_number
      FROM operational.evaluation_attempt
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
       AND evaluation_at = p_evaluation_at
       AND status IN ('FAILED', 'INSUFFICIENT_DATA');
    IF v_attempt_limit IS NULL
       OR v_last_attempt_number < v_attempt_limit
       OR EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt
            WHERE stream_id = p_stream_id
              AND scorer_version = p_scorer_version
              AND evaluation_at = p_evaluation_at
              AND attempt_limit <> v_attempt_limit
       ) THEN
        RAISE EXCEPTION 'endpoint has not exhausted a consistent retry limit'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT min(sample.sampled_at)
      INTO v_earliest
      FROM operational.telemetry_sample AS sample
     WHERE sample.stream_id = p_stream_id
       AND extract(second FROM sample.sampled_at)::integer % 15 = 0
       AND (
           (v_checkpoint.last_processed_endpoint_at IS NULL
               AND sample.sampled_at >= v_checkpoint.bootstrap_endpoint_at)
           OR sample.sampled_at > v_checkpoint.last_processed_endpoint_at
       )
       AND NOT EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt AS terminal
            WHERE terminal.stream_id = p_stream_id
              AND terminal.scorer_version = p_scorer_version
              AND terminal.evaluation_at = sample.sampled_at
              AND terminal.status IN ('SCORED', 'SKIPPED')
       );
    IF v_earliest IS DISTINCT FROM p_evaluation_at THEN
        RAISE EXCEPTION 'operator resolution must target the earliest unresolved endpoint'
            USING ERRCODE = 'check_violation';
    END IF;

    v_now := clock_timestamp();
    v_token := gen_random_uuid();
    v_attempt_id := gen_random_uuid();
    INSERT INTO operational.evaluation_attempt (
        attempt_id, stream_id, evaluation_at, scorer_version, attempt_number,
        status, attempt_limit, worker_id, claim_token, lease_expires_at,
        started_at
    )
    VALUES (
        v_attempt_id, p_stream_id, p_evaluation_at, p_scorer_version,
        v_last_attempt_number + 1, 'STARTED', v_attempt_limit, p_operator,
        v_token, v_now + p_lease, v_now
    );
    UPDATE operational.evaluation_attempt
       SET status = 'SKIPPED',
           completed_at = v_now,
           outcome_reason = p_resolution_reason,
           skip_resolution_kind = 'OPERATOR_TERMINAL_SKIP',
           resolved_by = p_operator,
           resolved_at = v_now,
           resolution_reason = p_resolution_reason
     WHERE attempt_id = v_attempt_id;
    UPDATE operational.evaluator_checkpoint
       SET last_processed_endpoint_at = p_evaluation_at,
           updated_at = v_now
     WHERE stream_id = p_stream_id
       AND scorer_version = p_scorer_version
       AND (
           last_processed_endpoint_at IS NULL
           OR last_processed_endpoint_at < p_evaluation_at
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'checkpoint did not advance monotonically'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN v_attempt_id;
END
$function$;

CREATE FUNCTION operational.guard_evaluator_checkpoint()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, operational
AS $function$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF extract(second FROM NEW.bootstrap_endpoint_at)::integer % 15 <> 0
           OR NOT EXISTS (
               SELECT 1
                 FROM operational.telemetry_sample
                WHERE stream_id = NEW.stream_id
                  AND sampled_at = NEW.bootstrap_endpoint_at
           )
           OR NEW.last_processed_endpoint_at IS NOT NULL THEN
            RAISE EXCEPTION 'checkpoint bootstrap must be an unprocessed due telemetry endpoint'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.stream_id IS DISTINCT FROM OLD.stream_id
       OR NEW.scorer_version IS DISTINCT FROM OLD.scorer_version
       OR NEW.bootstrap_endpoint_at IS DISTINCT FROM OLD.bootstrap_endpoint_at THEN
        RAISE EXCEPTION 'checkpoint identity and bootstrap endpoint are immutable'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.last_processed_endpoint_at IS NOT NULL
       AND NEW.last_processed_endpoint_at IS NOT NULL
       AND NEW.last_processed_endpoint_at < OLD.last_processed_endpoint_at THEN
        RAISE EXCEPTION 'checkpoint advancement must be monotonic'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.last_processed_endpoint_at IS NOT DISTINCT FROM OLD.last_processed_endpoint_at THEN
        RETURN NEW;
    END IF;
    IF NEW.last_processed_endpoint_at IS NULL
       OR extract(second FROM NEW.last_processed_endpoint_at)::integer % 15 <> 0
       OR NOT EXISTS (
           SELECT 1
             FROM operational.evaluation_attempt
            WHERE stream_id = NEW.stream_id
              AND scorer_version = NEW.scorer_version
              AND evaluation_at = NEW.last_processed_endpoint_at
              AND status IN ('SCORED', 'SKIPPED')
       )
       OR NOT EXISTS (
           SELECT 1
             FROM operational.telemetry_sample
            WHERE stream_id = NEW.stream_id
              AND sampled_at = NEW.last_processed_endpoint_at
       ) THEN
        RAISE EXCEPTION 'checkpoint may advance only to a terminal due telemetry endpoint'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT 1
          FROM operational.telemetry_sample AS sample
         WHERE sample.stream_id = NEW.stream_id
           AND extract(second FROM sample.sampled_at)::integer % 15 = 0
           AND sample.sampled_at <= NEW.last_processed_endpoint_at
           AND (
               (OLD.last_processed_endpoint_at IS NULL
                   AND sample.sampled_at >= OLD.bootstrap_endpoint_at)
               OR sample.sampled_at > OLD.last_processed_endpoint_at
           )
           AND NOT EXISTS (
               SELECT 1
                 FROM operational.evaluation_attempt AS terminal
                WHERE terminal.stream_id = NEW.stream_id
                  AND terminal.scorer_version = NEW.scorer_version
                  AND terminal.evaluation_at = sample.sampled_at
                  AND terminal.status IN ('SCORED', 'SKIPPED')
           )
    ) THEN
        RAISE EXCEPTION 'checkpoint cannot advance past an unresolved due endpoint'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$function$;

CREATE TRIGGER evaluator_checkpoint_guard_trg
BEFORE INSERT OR UPDATE ON operational.evaluator_checkpoint
FOR EACH ROW EXECUTE FUNCTION operational.guard_evaluator_checkpoint();

CREATE VIEW reference.approved_selected_bucket_samples
WITH (security_barrier = true)
AS
SELECT selected.reference_version_id,
       selected.session_phase,
       selected.slot_start_local,
       selected.ordinal,
       selected.bucket_start,
       bucket.bucket_end,
       bucket.trading_date,
       sample.sampled_at,
       sample.source_label,
       sample.cpu_pct,
       sample.ram_pct,
       sample.tps,
       sample.workload_context
  FROM reference.selected_bucket AS selected
  JOIN reference.dataset_version AS version
    ON version.reference_version_id = selected.reference_version_id
   AND version.status = 'APPROVED'
  JOIN reference.bucket_15m AS bucket
    ON bucket.reference_version_id = selected.reference_version_id
   AND bucket.bucket_start = selected.bucket_start
   AND bucket.session_phase = selected.session_phase
   AND bucket.slot_start_local = selected.slot_start_local
  JOIN reference.bucket_sample AS membership
    ON membership.reference_version_id = bucket.reference_version_id
   AND membership.bucket_start = bucket.bucket_start
  JOIN reference.telemetry_sample AS sample
    ON sample.reference_version_id = membership.reference_version_id
   AND sample.sampled_at = membership.sampled_at;

COMMENT ON SCHEMA operational IS
    'Live stream telemetry, market schedules, Phase 11.18 attempts and decisions.';
COMMENT ON SCHEMA reference IS
    'Versioned historical reference data; approved versions are immutable.';
COMMENT ON SCHEMA evaluation IS
    'Offline datasets, labels, splits, detector runs and results.';
COMMENT ON TABLE operational.telemetry_sample IS
    'Identity is (stream_id, sampled_at); stream/source label is enforced by composite FK.';
COMMENT ON TABLE operational.evaluation_attempt IS
    'Durable retry history. Only SCORED and terminal SKIPPED advance its stream/scorer checkpoint.';
COMMENT ON TABLE operational.phase11_18_decision IS
    'Scored Phase 11.18 result only; attempt finalization requires CPU, RAM, TPS and 21 provenance rows.';
COMMENT ON TABLE operational.decision_reference_bucket IS
    'Exactly seven immutable selected reference members per metric for a SCORED attempt.';
COMMENT ON TABLE reference.dataset_version IS
    'Lifecycle DRAFT -> APPROVED -> RETIRED; publisher functions validate before approval.';
COMMENT ON TABLE operational.market_session IS
    'Schedule intervals are bound to the exact approved calendar schedule version by a deferred FK.';
COMMENT ON FUNCTION operational.insert_telemetry_sample(
    text, timestamptz, text, double precision, double precision, bigint, jsonb
) IS
    'Idempotently inserts identical telemetry payloads and rejects conflicting duplicates.';
COMMENT ON FUNCTION operational.claim_next_attempt(
    text, text, integer, text, interval, uuid, text, time without time zone, uuid
) IS
    'Claim one earliest due endpoint; caller preserves the source speed-60 and baseline-available worker gate.';
COMMENT ON FUNCTION operational.phase11_18_load_window(uuid) IS
    'Loads exactly the latest 60 same-stream samples at or before evaluation_at and enforces source adjacency/session/slot rules.';

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA operational FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA reference FROM PUBLIC;

COMMIT;
