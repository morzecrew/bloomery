# 013 — A tier read at each order's date, asked at one instant

- **Origin:** `industry-pattern`. A year-end account review segments customers by the
  tier they held at the mid-year cut-off, and asks what each segment spent over the year.
- **Tier:** execution (DuckDB). The PostgreSQL and Trino differential for the same lookup is
  `tests/engines/test_planner_valid_at_engines.py`.

## The business question

> How much did the customers who were gold on 2025-07-01 spend in 2025?

## Declared semantic facts

- `customer_tier` is `scd: type2`: one row per version per customer, with `valid_from`
  and `valid_to`.
- The mart reads the tier `as_of: ordered_at`, so each order carries the tier its customer
  had when it was placed (case 003, `anchored`).
- `tier_of_customer` is `many_to_one` from `order` onto `customer_tier`.

`c1` was bronze until 2025-06-01 and gold from then on, with one order on each side of the
change. `c2` has been bronze throughout.

## The tempting naive query

```sql
SELECT SUM(o.amount) AS revenue
FROM bronze.corpus__orders AS o
JOIN silver.customer_tier AS t
  ON o.customer_id = t.customer_id
 AND CAST(o.created_at AS TIMESTAMP) >= t.valid_from
 AND CAST(o.created_at AS TIMESTAMP) <  t.valid_to
WHERE t.tier = 'gold';
```

**Why that SQL is valid.** It is case 003's correct query with a filter added. The join is
the one the mart builds, one version per order, so nothing is duplicated, and every row it
keeps is a real order by a customer who really was gold when the order was placed. Filtering
the mart's `tier_tier` column gives the same answer.

But it answers a different question: "revenue booked while the customer was gold". `o1`
was placed while `c1` was bronze, so it drops out, even though `c1` is one of the gold
accounts on 2025-07-01. The number is **200.00**.

## The correct answer

Read the tier once, at the reporting instant, for every order, then filter. `c1` is gold
at 2025-07-01, so both of its orders count and `c2`'s does not. The number is **300.00**.

## Which rule owns it

`at_instant` is **accepted** under **R022**, through `MetricRequest(valid_at=...)` (Spec
0100). The planner aggregates the orders to `customer_id`, reads `customer_tier` at the
instant, joins the two on the key, and applies the filter to the tier read there. R022's proof states that the left join keeps
the branch's rows: the branch is unique at the key because its own aggregate grouped by it,
and the history holds one version per key at an instant (R004). The request is in
`request.json`; without `valid_at`, the same filter plans to the naive 200.00.

**Why it belongs here.** Every value is valid, the join is the declared one, nothing fans
out, and the naive number is right for a question nobody asked.
