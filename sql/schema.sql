-- MySQL 8.4 schema for Amazon RDS (generated from app/models.py).
-- The app also creates these tables automatically on first start (db.create_all).
CREATE DATABASE IF NOT EXISTS logistics CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE logistics;

CREATE TABLE app_settings (
	`key` VARCHAR(50) NOT NULL, 
	value VARCHAR(255) NOT NULL, 
	PRIMARY KEY (`key`)
) ENGINE=InnoDB;


CREATE TABLE audit_log (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	at DATETIME NOT NULL, 
	who VARCHAR(60) NOT NULL, 
	action VARCHAR(30) NOT NULL, 
	entity VARCHAR(60) NOT NULL, 
	before_data JSON, 
	after_data JSON, 
	PRIMARY KEY (id)
) ENGINE=InnoDB;

CREATE INDEX ix_audit_log_at ON audit_log (at);
CREATE INDEX ix_audit_log_entity ON audit_log (entity);

CREATE TABLE users (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	username VARCHAR(60) NOT NULL, 
	password_hash VARCHAR(255) NOT NULL, 
	`role` VARCHAR(10) NOT NULL, 
	created_at DATETIME NOT NULL, 
	switched_off_at DATETIME, 
	wrong_tries INTEGER NOT NULL DEFAULT '0', 
	locked_until DATETIME, 
	code_secret VARCHAR(32), 
	code_step INTEGER, 
	PRIMARY KEY (id), 
	UNIQUE (username)
) ENGINE=InnoDB;


CREATE TABLE import_batches (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	filename VARCHAR(255) NOT NULL, 
	depot VARCHAR(20) NOT NULL, 
	uploaded_at DATETIME NOT NULL, 
	total_rows INTEGER NOT NULL, 
	accepted INTEGER NOT NULL, 
	rejected INTEGER NOT NULL, 
	PRIMARY KEY (id)
) ENGINE=InnoDB;

CREATE INDEX ix_import_batches_depot_uploaded_at ON import_batches (depot, uploaded_at);

CREATE TABLE retry_queue (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	payload JSON NOT NULL, 
	attempts INTEGER NOT NULL, 
	state VARCHAR(10) NOT NULL, 
	last_error VARCHAR(255), 
	next_attempt_at DATETIME NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
) ENGINE=InnoDB;

CREATE INDEX ix_retry_queue_state ON retry_queue (state);

CREATE TABLE shipments (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	shipment_ref VARCHAR(20) NOT NULL, 
	customer_name VARCHAR(120) NOT NULL, 
	customer_phone VARCHAR(30), 
	origin_depot VARCHAR(20) NOT NULL, 
	destination VARCHAR(120) NOT NULL, 
	category VARCHAR(30) NOT NULL, 
	weight_kg NUMERIC(10, 2) NOT NULL, 
	current_status VARCHAR(20) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
) ENGINE=InnoDB;

CREATE UNIQUE INDEX ix_shipments_shipment_ref ON shipments (shipment_ref);
CREATE INDEX ix_shipments_current_status ON shipments (current_status);

CREATE TABLE milestones (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	shipment_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	depot VARCHAR(20) NOT NULL, 
	note VARCHAR(255), 
	event_time DATETIME NOT NULL, 
	source VARCHAR(20) NOT NULL, 
	idempotency_key VARCHAR(120) NOT NULL, 
	recorded_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(shipment_id) REFERENCES shipments (id), 
	UNIQUE (idempotency_key)
) ENGINE=InnoDB;

CREATE INDEX ix_milestones_shipment_event_time ON milestones (shipment_id, event_time);
CREATE INDEX ix_milestones_event_time ON milestones (event_time);

CREATE TABLE rejected_rows (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	batch_id INTEGER NOT NULL, 
	`row_number` INTEGER NOT NULL, 
	raw TEXT NOT NULL, 
	reason VARCHAR(255) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(batch_id) REFERENCES import_batches (id)
) ENGINE=InnoDB;

CREATE INDEX ix_rejected_rows_batch_id ON rejected_rows (batch_id);
