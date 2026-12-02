---
task_id: "TASK-VALID"
title: "Valid fixture task"
tier: 2
base_commit: "0000000000000000000000000000000000000000"  # tests replace with the temp repo baseline SHA
allowed_files:
  - "src/allowed.py"
forbidden_actions:
  - "no_new_dependencies"
  - "no_public_signature_change"
  - "no_any_type_bypass"
gate_commands:
  - "test -f src/allowed.py"
  - "grep -q 'VALUE = 2' src/allowed.py"
max_mechanical_retries: 2
gate_timeout_seconds: 60
---

# TASK-SPEC: Valid fixture task
