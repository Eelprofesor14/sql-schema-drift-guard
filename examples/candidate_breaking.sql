CREATE TABLE accounts (
    id BIGINT PRIMARY KEY,
    email VARCHAR(64) NOT NULL,
    plan_code VARCHAR(32) NOT NULL DEFAULT 'free'
);

CREATE TABLE payments (
    id BIGINT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL,
    currency CHAR(3) NOT NULL
);
