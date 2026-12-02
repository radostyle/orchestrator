from pathlib import Path

from orch.policy import compliance, scan


def test_policy_rejects_a_private_key(tmp_path):
    (tmp_path / "key.pem").write_text("-----BEGIN PRIVATE KEY-----\nabc\n")
    assert any(item.startswith("private key") for item in scan(tmp_path, ""))
    assert compliance(tmp_path, "") == []


def test_compliance_rejects_personal_data_the_requirement_did_not_ask_for(tmp_path):
    (tmp_path / "User.java").write_text("String email;\nString destinationUrl;\n")
    violations = compliance(tmp_path, "Add link expiry")
    assert violations == ["personal data email in User.java"]
    assert compliance(tmp_path, "collect an email address") == []


def test_policy_allows_a_requirement_and_a_placeholder(tmp_path):
    (tmp_path / "App.java").write_text(
        'String destinationUrl;\nString password = "${app.password}";\nString token = "changeme";\n'
    )
    assert scan(tmp_path, "collect an email address") == []
    (tmp_path / "Contact.java").write_text("String email;\n")
    assert scan(tmp_path, "collect an email address") == []


def test_policy_skips_build_output(tmp_path):
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "secret.txt").write_text("sk-live\n")
    (tmp_path / "App.java").write_text("class App {}\n")
    assert scan(tmp_path, "") == []


def test_policy_accepts_the_spring_base():
    root = Path.home() / "src" / "brownfield"
    if not (root / "pom.xml").is_file():
        return
    allowed = "Add link expiry and reject expired redirects."
    assert scan(root, allowed) == []
    assert compliance(root, allowed) == []
