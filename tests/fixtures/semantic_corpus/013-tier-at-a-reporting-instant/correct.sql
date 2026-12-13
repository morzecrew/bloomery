-- The tier read once, at the reporting instant, for every order: the
-- customers who were gold on 2025-07-01, and everything they spent.
SELECT SUM(o.amount) AS revenue
FROM bronze.corpus__orders AS o
JOIN silver.customer_tier AS t
  ON o.customer_id = t.customer_id
 AND TIMESTAMP '2025-07-01 00:00:00' >= t.valid_from
 AND TIMESTAMP '2025-07-01 00:00:00' <  t.valid_to
WHERE t.tier = 'gold';
