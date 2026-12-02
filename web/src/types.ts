export interface GateResult {
  command: string;
  exit_code: number | null;
  timed_out: boolean;
  duration_seconds: number;
  stdout_excerpt: string;
  stderr_excerpt: string;
  error_signature: string;
  passed: boolean;
}

export interface Attempt {
  number: number;
  status: string;
  changed_files: string[];
  scope_violations: string[];
  scope_error: string | null;
  failure_signature: string | null;
  gates: GateResult[];
}

export interface Run {
  task_id: string;
  domain_tag: string;
  scenario_title: string;
  tier: number;
  final_state: string;
  last_attempt_passed: boolean;
  base_commit: string;
  allowed_files: string[];
  forbidden_actions: string[];
  fuse_reason: string | null;
  attempts: Attempt[];
  spec_raw: string;
  review_pack_md: string | null;
  escalation_packet_md: string | null;
}

export interface RunBundle {
  schema_version: string;
  generated_at: string;
  runs: Run[];
}
