import json
import sqlite3

c = sqlite3.connect(r"C:\Users\doryv\Downloads\Hackathons\AgentStack48\SpringRoute\backend\springroute.db")
c.row_factory = sqlite3.Row

print("MODELS")
for r in c.execute("SELECT id, openrouter_id, enabled, is_free FROM models"):
    print(dict(r))

print("PRICE SNAPSHOTS", c.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0])
print("SNAPSHOTS PER MODEL")
for r in c.execute(
    """
    SELECT m.openrouter_id, COUNT(*) n,
           MAX(ps.id) latest_id
    FROM price_snapshots ps
    JOIN models m ON m.id = ps.model_id
    GROUP BY m.openrouter_id
    ORDER BY m.openrouter_id
    """
):
    print(dict(r))

print("EVALUATIONS")
for r in c.execute(
    """
    SELECT er.id, m.openrouter_id, t.name task, er.status, er.cases_scored, er.cases_planned
    FROM evaluation_runs er
    JOIN models m ON m.id = er.model_id
    JOIN benchmarks b ON b.id = er.benchmark_id
    JOIN task_types t ON t.id = b.task_type_id
    ORDER BY er.id
    """
):
    print(dict(r))

print("EMPTY-ISH RESULTS")
for r in c.execute(
    """
    SELECT cr.id, m.openrouter_id, t.name task, cr.outcome, cr.attempt_number,
           cr.input_tokens, cr.output_tokens, cr.latency_ms, cr.served_host,
           cr.error_detail, length(cr.output) out_len, cr.output
    FROM case_results cr
    JOIN evaluation_runs er ON er.id = cr.evaluation_run_id
    JOIN models m ON m.id = er.model_id
    JOIN benchmarks b ON b.id = er.benchmark_id
    JOIN task_types t ON t.id = b.task_type_id
    WHERE cr.outcome != 'scored' OR cr.output IS NULL OR trim(cr.output) = ''
    ORDER BY cr.id
    """
):
    print(dict(r))

print("OUTCOME COUNTS")
for r in c.execute("SELECT outcome, COUNT(*) n FROM case_results GROUP BY outcome"):
    print(dict(r))
