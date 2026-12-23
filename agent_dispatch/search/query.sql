-- The sole parameter is a JSON object. Each token sees at most 64 postings.
WITH hits AS (
 SELECT p.value AS id, sum(q.value) AS score
 FROM json_each(?1,'$.terms') AS q
 CROSS JOIN json_each((
   SELECT json_group_array(id) FROM (
     SELECT id FROM kb_term WHERE term=q.key ORDER BY seq DESC LIMIT 64
   )
 )) AS p GROUP BY p.value
),
pool AS (
 SELECT id FROM hits ORDER BY score DESC, id LIMIT 96
),
wanted AS (
 SELECT id FROM pool
 UNION SELECT id FROM kb_item WHERE scope='*'
 UNION SELECT id FROM kb_item WHERE task IN (SELECT value FROM json_each(?1,'$.tasks'))
 UNION SELECT id FROM kb_edge WHERE rel='depends' AND target IN (SELECT value FROM json_each(?1,'$.tasks'))
 UNION SELECT id FROM kb_item WHERE scope IN (SELECT value FROM json_each(?1,'$.parents'))
   AND kind IN ('decision','reject','rule','contract','intent')
 UNION SELECT id FROM (SELECT id FROM kb_item WHERE json_extract(?1,'$.recent') ORDER BY seq DESC LIMIT 48)
)
SELECT id FROM wanted ORDER BY id
