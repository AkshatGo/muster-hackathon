-- 0001_schema.sql
--
-- Generated from the SQLAlchemy metadata in muster.journal.models by
-- `python -m scripts.gen_schema`, so the models and this file cannot drift; a CI test
-- regenerates it and fails if the two disagree.
--
-- Row-level security, the append-only journal role and the monthly partitions are in
-- the migrations that follow this one.
--
-- Every statement uses IF NOT EXISTS, so this file is safe to re-run.

CREATE TABLE IF NOT EXISTS workspaces (
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	settings JSONB NOT NULL, 
	data_region VARCHAR(32) NOT NULL, 
	deployment VARCHAR(16) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_workspaces PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_workspaces_created_at ON workspaces (created_at);

CREATE TABLE IF NOT EXISTS tasks (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	work_order_id VARCHAR(64), 
	status VARCHAR(24) NOT NULL, 
	seq INTEGER NOT NULL, 
	head_hash VARCHAR(64) NOT NULL, 
	budget_usd NUMERIC(18, 6), 
	spend_usd NUMERIC(18, 6) NOT NULL, 
	spend_since_line_usd NUMERIC(18, 6) NOT NULL, 
	cycles_since_line INTEGER NOT NULL, 
	tripped_reason TEXT, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_tasks PRIMARY KEY (id, workspace_id)
);

CREATE INDEX IF NOT EXISTS ix_tasks_created_at ON tasks (created_at);

CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks (status);

CREATE INDEX IF NOT EXISTS ix_tasks_work_order_id ON tasks (work_order_id);

CREATE INDEX IF NOT EXISTS ix_tasks_workspace_id ON tasks (workspace_id);

CREATE TABLE IF NOT EXISTS journal (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	task_id VARCHAR(64) NOT NULL, 
	seq INTEGER NOT NULL, 
	type VARCHAR(40) NOT NULL, 
	line_id VARCHAR(64), 
	idempotency_key VARCHAR(64), 
	intent_id VARCHAR(64), 
	work_order_id VARCHAR(64), 
	drill_id VARCHAR(64), 
	actor_id VARCHAR(64), 
	tool VARCHAR(100), 
	target VARCHAR(300), 
	payload JSONB NOT NULL, 
	payload_hash VARCHAR(64) NOT NULL, 
	prev_hash VARCHAR(64) NOT NULL, 
	entry_hash VARCHAR(64) NOT NULL, 
	cost_usd NUMERIC(18, 6) NOT NULL, 
	amount_usd NUMERIC(18, 6), 
	is_drill BOOLEAN NOT NULL, 
	redacted_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_journal PRIMARY KEY (id), 
	CONSTRAINT uq_journal_workspace_id_task_id_seq UNIQUE (workspace_id, task_id, seq)
);

CREATE INDEX IF NOT EXISTS ix_journal_drill ON journal (workspace_id, is_drill);

CREATE INDEX IF NOT EXISTS ix_journal_idempotency ON journal (workspace_id, idempotency_key);

CREATE INDEX IF NOT EXISTS ix_journal_task ON journal (workspace_id, task_id, seq);

CREATE INDEX IF NOT EXISTS ix_journal_type_created ON journal (workspace_id, type, created_at);

CREATE TABLE IF NOT EXISTS amendments (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	task_id VARCHAR(64) NOT NULL, 
	intent_id VARCHAR(64) NOT NULL, 
	intent_seq INTEGER, 
	work_order_id VARCHAR(64), 
	diff JSONB NOT NULL, 
	approval_hash VARCHAR(64) NOT NULL, 
	requested_by VARCHAR(64) NOT NULL, 
	approvers JSONB NOT NULL, 
	required_approvals INTEGER NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	amount_usd NUMERIC(18, 6), 
	assigned_to VARCHAR(64), 
	expires_at TIMESTAMP WITH TIME ZONE, 
	decided_at TIMESTAMP WITH TIME ZONE, 
	is_drill BOOLEAN NOT NULL, 
	drill_id VARCHAR(64), 
	source_key VARCHAR(200), 
	burst_of JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_amendments PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_amendments_created_at ON amendments (created_at);

CREATE INDEX IF NOT EXISTS ix_amendments_intent_id ON amendments (intent_id);

CREATE INDEX IF NOT EXISTS ix_amendments_pending ON amendments (workspace_id, status, expires_at);

CREATE INDEX IF NOT EXISTS ix_amendments_source_key ON amendments (source_key);

CREATE INDEX IF NOT EXISTS ix_amendments_status ON amendments (status);

CREATE INDEX IF NOT EXISTS ix_amendments_task ON amendments (workspace_id, task_id);

CREATE INDEX IF NOT EXISTS ix_amendments_workspace_id ON amendments (workspace_id);

CREATE TABLE IF NOT EXISTS drills (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	target_check VARCHAR(32) NOT NULL, 
	task_id VARCHAR(64), 
	amendment_id VARCHAR(64), 
	intent_id VARCHAR(64), 
	planted_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	outcome VARCHAR(16) NOT NULL, 
	caught_by VARCHAR(32), 
	reviewer_id VARCHAR(64), 
	team VARCHAR(100), 
	decided_at TIMESTAMP WITH TIME ZONE, 
	payload JSONB NOT NULL, 
	note TEXT NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_drills PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_drills_created_at ON drills (created_at);

CREATE INDEX IF NOT EXISTS ix_drills_kind ON drills (kind);

CREATE INDEX IF NOT EXISTS ix_drills_outcome ON drills (outcome);

CREATE INDEX IF NOT EXISTS ix_drills_scoreboard ON drills (workspace_id, target_check, outcome);

CREATE INDEX IF NOT EXISTS ix_drills_target_check ON drills (target_check);

CREATE INDEX IF NOT EXISTS ix_drills_workspace_id ON drills (workspace_id);

CREATE TABLE IF NOT EXISTS check_scores (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	subject VARCHAR(120) NOT NULL, 
	scope VARCHAR(32) NOT NULL, 
	catches INTEGER NOT NULL, 
	drills INTEGER NOT NULL, 
	clean_streak INTEGER NOT NULL, 
	last_missed_at TIMESTAMP WITH TIME ZONE, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	CONSTRAINT pk_check_scores PRIMARY KEY (id), 
	CONSTRAINT uq_check_scores_workspace_id_subject_scope UNIQUE (workspace_id, subject, scope)
);

CREATE INDEX IF NOT EXISTS ix_check_scores_workspace_id ON check_scores (workspace_id);

CREATE TABLE IF NOT EXISTS steering_state (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	subject VARCHAR(120) NOT NULL, 
	action VARCHAR(48) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	reason TEXT NOT NULL, 
	evidence JSONB NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	CONSTRAINT pk_steering_state PRIMARY KEY (id), 
	CONSTRAINT uq_steering_state_workspace_id_subject_action UNIQUE (workspace_id, subject, action)
);

CREATE INDEX IF NOT EXISTS ix_steering_state_workspace_id ON steering_state (workspace_id);

CREATE TABLE IF NOT EXISTS reviewer_time (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	reviewer_id VARCHAR(64) NOT NULL, 
	card_id VARCHAR(64) NOT NULL, 
	seconds NUMERIC(10, 3) NOT NULL, 
	recorded_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	CONSTRAINT pk_reviewer_time PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_reviewer_time_card ON reviewer_time (workspace_id, card_id);

CREATE INDEX IF NOT EXISTS ix_reviewer_time_workspace_id ON reviewer_time (workspace_id);

CREATE TABLE IF NOT EXISTS downstream_receipts (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	idempotency_key VARCHAR(64) NOT NULL, 
	tool VARCHAR(100) NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	external_ref VARCHAR(200), 
	response JSONB NOT NULL, 
	verified_effect BOOLEAN, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	CONSTRAINT pk_downstream_receipts PRIMARY KEY (id), 
	CONSTRAINT uq_downstream_receipts_workspace_id_idempotency_key UNIQUE (workspace_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_downstream_receipts_workspace_id ON downstream_receipts (workspace_id);

CREATE TABLE IF NOT EXISTS replay_cache (
	id BIGSERIAL NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	cache_key VARCHAR(64) NOT NULL, 
	task_id VARCHAR(64), 
	model VARCHAR(120) NOT NULL, 
	response JSONB NOT NULL, 
	cost_usd NUMERIC(18, 6) NOT NULL, 
	hits INTEGER NOT NULL, 
	saved_usd NUMERIC(18, 6) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_replay_cache PRIMARY KEY (id), 
	CONSTRAINT uq_replay_cache_workspace_id_cache_key UNIQUE (workspace_id, cache_key)
);

CREATE INDEX IF NOT EXISTS ix_replay_cache_workspace_id ON replay_cache (workspace_id);

CREATE TABLE IF NOT EXISTS webhook_endpoints (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	url VARCHAR(600) NOT NULL, 
	events JSONB NOT NULL, 
	secret VARCHAR(128) NOT NULL, 
	disabled_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_webhook_endpoints PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_webhook_endpoints_created_at ON webhook_endpoints (created_at);

CREATE INDEX IF NOT EXISTS ix_webhook_endpoints_workspace_id ON webhook_endpoints (workspace_id);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	endpoint_id VARCHAR(64) NOT NULL, 
	event VARCHAR(48) NOT NULL, 
	payload JSONB NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	attempts INTEGER NOT NULL, 
	last_error TEXT, 
	next_try TIMESTAMP WITH TIME ZONE NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	delivered_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_webhook_deliveries PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_event ON webhook_deliveries (event);

CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_pending ON webhook_deliveries (workspace_id, status, next_try);

CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_workspace_id ON webhook_deliveries (workspace_id);

CREATE TABLE IF NOT EXISTS actors (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	email VARCHAR(320) NOT NULL, 
	display_name VARCHAR(200) NOT NULL, 
	roles JSONB NOT NULL, 
	team VARCHAR(100) NOT NULL, 
	external_id VARCHAR(200), 
	disabled_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_actors PRIMARY KEY (id), 
	CONSTRAINT uq_actors_workspace_id_email UNIQUE (workspace_id, email), 
	CONSTRAINT fk_actors_workspace_id FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
);

CREATE INDEX IF NOT EXISTS ix_actors_created_at ON actors (created_at);

CREATE INDEX IF NOT EXISTS ix_actors_workspace_id ON actors (workspace_id);

CREATE TABLE IF NOT EXISTS api_keys (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	key_hash VARCHAR(128) NOT NULL, 
	role VARCHAR(32) NOT NULL, 
	actor_id VARCHAR(64), 
	last_used_at TIMESTAMP WITH TIME ZONE, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_api_keys PRIMARY KEY (id), 
	CONSTRAINT fk_api_keys_workspace_id FOREIGN KEY(workspace_id) REFERENCES workspaces (id), 
	CONSTRAINT uq_api_keys_key_hash UNIQUE (key_hash)
);

CREATE INDEX IF NOT EXISTS ix_api_keys_created_at ON api_keys (created_at);

CREATE INDEX IF NOT EXISTS ix_api_keys_workspace_id ON api_keys (workspace_id);

CREATE TABLE IF NOT EXISTS record_sources (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	system VARCHAR(100) NOT NULL, 
	task_type VARCHAR(100) NOT NULL, 
	config JSONB NOT NULL, 
	sample_records JSONB NOT NULL, 
	shadow_mode BOOLEAN NOT NULL, 
	flagged_at TIMESTAMP WITH TIME ZONE, 
	flag_reason TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_record_sources PRIMARY KEY (id, workspace_id), 
	CONSTRAINT fk_record_sources_workspace_id FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
);

CREATE INDEX IF NOT EXISTS ix_record_sources_created_at ON record_sources (created_at);

CREATE INDEX IF NOT EXISTS ix_record_sources_task_type ON record_sources (task_type);

CREATE INDEX IF NOT EXISTS ix_record_sources_workspace_id ON record_sources (workspace_id);

CREATE TABLE IF NOT EXISTS work_orders (
	id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	task_type VARCHAR(100) NOT NULL, 
	source_query TEXT NOT NULL, 
	source_id VARCHAR(64), 
	status VARCHAR(16) NOT NULL, 
	instructions TEXT NOT NULL, 
	backstop JSONB NOT NULL, 
	rejected_records JSONB NOT NULL, 
	signed_by VARCHAR(64), 
	signed_at TIMESTAMP WITH TIME ZONE, 
	approval_hash VARCHAR(64), 
	expires_at TIMESTAMP WITH TIME ZONE, 
	created_by VARCHAR(64), 
	closed_at TIMESTAMP WITH TIME ZONE, 
	is_drill BOOLEAN NOT NULL, 
	auto_signed BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_work_orders PRIMARY KEY (id), 
	CONSTRAINT ck_work_orders_status_known CHECK (status in ('DRAFT','SIGNED','CLOSED','REVOKED')), 
	CONSTRAINT fk_work_orders_workspace_id FOREIGN KEY(workspace_id) REFERENCES workspaces (id)
);

CREATE INDEX IF NOT EXISTS ix_work_orders_created_at ON work_orders (created_at);

CREATE INDEX IF NOT EXISTS ix_work_orders_task_type ON work_orders (task_type);

CREATE INDEX IF NOT EXISTS ix_work_orders_workspace_id ON work_orders (workspace_id);

CREATE INDEX IF NOT EXISTS ix_work_orders_workspace_status ON work_orders (workspace_id, status);

CREATE TABLE IF NOT EXISTS lines (
	line_id VARCHAR(64) NOT NULL, 
	workspace_id VARCHAR(64) NOT NULL, 
	work_order_id VARCHAR(64) NOT NULL, 
	tool VARCHAR(100) NOT NULL, 
	target VARCHAR(300) NOT NULL, 
	limits JSONB NOT NULL, 
	provenance JSONB NOT NULL, 
	uses INTEGER NOT NULL, 
	uses_left INTEGER NOT NULL, 
	consumed_by_intent VARCHAR(64), 
	consumed_at TIMESTAMP WITH TIME ZONE, 
	note TEXT, 
	is_drill BOOLEAN NOT NULL, 
	CONSTRAINT pk_lines PRIMARY KEY (line_id), 
	CONSTRAINT ck_lines_uses_left_non_negative CHECK (uses_left >= 0), 
	CONSTRAINT ck_lines_uses_left_within_uses CHECK (uses_left <= uses), 
	CONSTRAINT fk_lines_work_order_id FOREIGN KEY(work_order_id) REFERENCES work_orders (id)
);

CREATE INDEX IF NOT EXISTS ix_lines_tool_target ON lines (workspace_id, tool, target);

CREATE INDEX IF NOT EXISTS ix_lines_work_order ON lines (workspace_id, work_order_id);

CREATE INDEX IF NOT EXISTS ix_lines_work_order_id ON lines (work_order_id);

CREATE INDEX IF NOT EXISTS ix_lines_workspace_id ON lines (workspace_id);
