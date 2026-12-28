-- Agent recommendation next to the true SAML-D label, for each case the agents ran on.
.headers on
.mode column
SELECT c.case_id,
       CASE WHEN EXISTS (SELECT 1 FROM alerts a, json_each(a.txn_ids) j JOIN labels l ON l.txn_id = j.value
                         WHERE a.case_id = c.case_id AND l.is_laundering = 1)
            THEN 'laundering' ELSE 'normal' END AS truth,
       json_extract(c.recommendation, '$.recommendation') AS agent_says,
       c.score,
       CASE json_extract(c.check_result, '$.passed') WHEN 1 THEN 'passed' ELSE 'FLAGGED' END AS evidence
FROM cases c WHERE c.recommendation IS NOT NULL
ORDER BY truth, c.case_id;
