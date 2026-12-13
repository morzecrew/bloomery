CREATE TABLE bronze.corpus__orders (
    order_id    VARCHAR,
    customer_id VARCHAR,
    created_at  VARCHAR,
    amount      DECIMAL(12, 4)
);

-- One row per version per key, in `silver` and seeded rather than derived:
-- type-2 versions come from the operator's snapshotting, not from anything
-- bloomery builds out of bronze.
CREATE SCHEMA IF NOT EXISTS silver;

CREATE TABLE silver.customer_tier (
    customer_id VARCHAR,
    tier        VARCHAR,
    valid_from  TIMESTAMP,
    valid_to    TIMESTAMP
);

-- The bronze relation the mapping names. Empty, because the versions above
-- are supplied: a case creating a `silver.` relation tells the harness so.
CREATE TABLE bronze.corpus__customer_tier (
    customer_id VARCHAR,
    tier        VARCHAR
);
