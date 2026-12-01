from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_docker_context_excludes_secrets_and_runtime_data():
    patterns = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert {
        ".env*",
        "models.json",
        "models.json.bak*",
        "data/**",
        "workspace/",
        "artifacts/",
        "*.db*",
        "*.pem",
        "*.key",
    } <= patterns
