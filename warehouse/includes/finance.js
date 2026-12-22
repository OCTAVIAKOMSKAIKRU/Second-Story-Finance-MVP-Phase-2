// The app's event list, mirrored for SQL. tests/test_warehouse_events.py fails if this drifts from
// 2sc_finance_mvp/logic/analytics.py EVENTS (names and property keys).
// event_name -> funnel stage and the only property keys it may carry.
// EVENTS-JSON-START
const EVENTS = {
  "account_created": { "stage": "activation", "keys": [] },
  "statement_saved": { "stage": "activation", "keys": ["lines_saved", "duplicates_skipped", "months"] },
  "line_relabelled": { "stage": "engagement", "keys": [] },
  "rule_remembered": { "stage": "engagement", "keys": ["source", "lines_relabelled"] },
  "receipt_matched": { "stage": "engagement", "keys": [] },
  "income_answered": { "stage": "intent", "keys": ["answer"] }
};
// EVENTS-JSON-END

// SQL for a CTE body (SELECT * FROM <this>): one row per event with its stage and allowed keys.
function eventsSql() {
  const rows = Object.entries(EVENTS).map(([name, e]) =>
    `STRUCT('${name}' AS event_name, '${e.stage}' AS stage, CAST([${e.keys.map((k) => `'${k}'`).join(", ")}] AS ARRAY<STRING>) AS allowed_keys)`);
  return `UNNEST([\n    ${rows.join(",\n    ")}\n  ])`;
}

module.exports = { EVENTS, eventsSql };
