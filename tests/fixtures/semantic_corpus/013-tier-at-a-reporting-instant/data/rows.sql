-- `c1` was upgraded to gold on 2025-06-01 and ordered on each side of it;
-- `c2` has been bronze throughout.
INSERT INTO bronze.corpus__orders VALUES
    ('o1', 'c1', '2025-03-01T00:00:00', 100.00),
    ('o2', 'c1', '2025-09-01T00:00:00', 200.00),
    ('o3', 'c2', '2025-04-01T00:00:00',  50.00);

INSERT INTO silver.customer_tier VALUES
    ('c1', 'bronze', TIMESTAMP '2025-01-01 00:00:00', TIMESTAMP '2025-06-01 00:00:00'),
    ('c1', 'gold',   TIMESTAMP '2025-06-01 00:00:00', TIMESTAMP '9999-12-31 00:00:00'),
    ('c2', 'bronze', TIMESTAMP '2025-01-01 00:00:00', TIMESTAMP '9999-12-31 00:00:00');
