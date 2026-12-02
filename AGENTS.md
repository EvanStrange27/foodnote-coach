# Working with FoodNote Coach

Use Python 3.11 or newer. Work from this repository's root. Run `python -m unittest discover -s tests` for the desktop suite.

## Coaching and data

- Interpret report dates and HealthKit days in `Asia/Shanghai`. Read the owner's goals from `private/profile.json` when available. Use `coach.py briefing` and local snapshots for reports.
- Register the owner's exported Xunji guide through `use-guide`. Mask Bearer values before quoting the guide. Use each credential only with its documented Xunji endpoint.
- Show the exact proposed change and wait for the owner's confirmation before writing to Xunji. Preview body measurements with a server dry run. Match ordinary foods to the catalog. Check packaged foods against the label, units and portion. Reuse the reviewed draft when confirming or retrying.
- Compare records by source before counting meals, water or training. Keep native Xunji water entry and HealthKit read-only access. Use `meal-sync` to reconcile daily totals.
- For a coaching report, obtain a fresh briefing, write the editorial with the owner’s actual data, then publish against the current revision. Record feedback on the training date it refers to. Review working sets and muscle coverage when revising a plan. Use `plan-draft` and explicit confirmation before writing today's training template.
- Keep profiles, credentials, reports, exports, private messages, photos, signing files and SQLite databases in the owner's private storage. Use synthetic fixtures for tests and examples.
