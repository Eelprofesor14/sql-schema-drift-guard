CREATE TABLE accounts (
    id BIGINT PRIMARY KEY,
    email VARCHAR(254) NOT NULL,
    plan_code VARCHAR(32) NOT NULL DEFAULT 'free'
);

CREATE TABLE payments (
    id BIGINT PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES accounts(id),
    amount_cents BIGINT NOT NULL,
    memo TEXT,
    currency VARCHAR(3) NOT NULL DEFAULT 'USD'
);

CREATE INDEX idx_payments_account ON payments (account_id);
