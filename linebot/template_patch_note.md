Template change: show a visible badge/explanation when category_classification_summary exists and is not useful.
- Added a conditional section note to template.html that displays when classification_summary(...)["useful"] == False.
- This informs users the report automatically switched to occupation-level visuals and suppressed category charts.

Related: build_data.py now returns category_classification_summary in the build() output.
Test: test_classification_switch.py simulates both normal and forced-not-useful flows.
