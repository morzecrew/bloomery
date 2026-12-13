-- The mart's own reading: each order carries the tier its customer had on the
-- order's date, so filtering it asks "revenue booked while the customer was
-- gold". `o1` was booked while `c1` was bronze and drops out.
SELECT SUM(o.amount) AS revenue
FROM bronze.corpus__orders AS o
JOIN silver.customer_tier AS t
  ON o.customer_id = t.customer_id
 AND CAST(o.created_at AS TIMESTAMP) >= t.valid_from
 AND CAST(o.created_at AS TIMESTAMP) <  t.valid_to
WHERE t.tier = 'gold';
