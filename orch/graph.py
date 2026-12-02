NODES = (
    ("requirement", 3, 0, "safe_stop"),
    ("design", 3, 0, "safe_stop"),
    ("tasks", 3, 0, "safe_stop"),
    ("implement", 3, 0, "safe_stop"),
    ("fix", 5, 0, "safe_stop"),
    ("lint", 5, 0, "safe_stop"),
    ("test", 5, 0, "safe_stop"),
    ("docs", 3, 0, "safe_stop"),
    ("release", 2, 1, "rollback"),
)

DEPS = (
    ("design", "requirement"),
    ("tasks", "design"),
    ("implement", "tasks"),
    ("implement", "design"),
    ("docs", "design"),
    ("fix", "implement"),
    ("lint", "fix"),
    ("test", "lint"),
    ("release", "test"),
    ("release", "docs"),
)

GATES = (
    ("requirement", "exit", "spec_schema"),
    ("design", "exit", "design_contract"),
    ("tasks", "exit", "tasks_present"),
    ("implement", "exit", "diff_present"),
    ("fix", "exit", "diff_present"),
    ("lint", "exit", "lint_clean"),
    ("lint", "exit", "policy_clean"),
    ("lint", "exit", "compliance_clean"),
    ("test", "exit", "tests_pass"),
    ("docs", "exit", "docs_present"),
    ("release", "entry", "human_approval"),
    ("release", "exit", "summary_present"),
)

KINDS = {
    "requirement": "spec",
    "design": "design",
    "tasks": "design",
    "implement": "diff",
    "fix": "diff",
    "lint": "test_report",
    "test": "test_report",
    "docs": "docs",
    "release": "release_summary",
}

APPROVAL_PURPOSE = {
    "release": "release",
}
