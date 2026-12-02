---
task_id: "TASK-INVALID-SCOPE"
title: "Scope violation fixture task"
tier: 2
base_commit: "0000000000000000000000000000000000000000"  # tests replace with the temp repo baseline SHA
allowed_files:
  - "src/allowed.py"
forbidden_actions:
  - "no_new_dependencies"
gate_commands:
  - "test -f src/allowed.py"
max_mechanical_retries: 2
gate_timeout_seconds: 60
---

# TASK-SPEC: Scope violation fixture task
